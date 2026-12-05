//! POSIX Shared-Memory Wormhole IPC (`#[cfg(unix)]`) matching `chimera_tp/native.py`.
//! Zero external crate dependencies: binds directly to POSIX libc/librt (`shm_open`, `mmap`).

#![allow(clippy::missing_safety_doc)]

use std::ffi::{c_char, c_int, c_void, CStr, CString};
use std::ptr;
use std::sync::atomic::{AtomicU32, AtomicU64, Ordering};
use std::time::{Duration, Instant};

const WORMHOLE_MAGIC: [u8; 8] = *b"CHWORM01";
const WORMHOLE_HEADER_SIZE: usize = 4096;

const O_RDWR: c_int = 2;
const O_CREAT: c_int = 0o100;
const PROT_READ: c_int = 1;
const PROT_WRITE: c_int = 2;
const MAP_SHARED: c_int = 1;

#[link(name = "rt")]
extern "C" {
    fn shm_open(name: *const c_char, oflag: c_int, mode: u32) -> c_int;
    fn shm_unlink(name: *const c_char) -> c_int;
}

extern "C" {
    fn ftruncate(fd: c_int, length: i64) -> c_int;
    fn mmap(
        addr: *mut c_void,
        length: usize,
        prot: c_int,
        flags: c_int,
        fd: c_int,
        offset: i64,
    ) -> *mut c_void;
    fn munmap(addr: *mut c_void, length: usize) -> c_int;
    fn close(fd: c_int) -> c_int;
}

#[repr(C)]
struct WormholeHeader {
    magic: [u8; 8],
    capacity: u64,
    closed: AtomicU32,
    _pad0: [u8; 44],
    write_pos: AtomicU64,
    _pad1: [u8; 56],
    read_pos: AtomicU64,
    _pad2: [u8; 56],
}

struct UnixWormholeHandle {
    fd: c_int,
    view_ptr: *mut u8,
    capacity: usize,
    total_size: usize,
    name: Option<CString>,
}

#[no_mangle]
pub unsafe extern "C" fn chimera_wormhole_create(
    name_utf8: *const c_char,
    capacity: usize,
) -> *mut c_void {
    if name_utf8.is_null() {
        return ptr::null_mut();
    }
    let cap = capacity.max(4096).next_power_of_two();
    let total_size = WORMHOLE_HEADER_SIZE + cap;
    let fd = shm_open(name_utf8, O_CREAT | O_RDWR, 0o600);
    if fd < 0 {
        return ptr::null_mut();
    }
    if ftruncate(fd, total_size as i64) != 0 {
        close(fd);
        shm_unlink(name_utf8);
        return ptr::null_mut();
    }
    let view = mmap(
        ptr::null_mut(),
        total_size,
        PROT_READ | PROT_WRITE,
        MAP_SHARED,
        fd,
        0,
    );
    if view == (-1isize) as *mut c_void || view.is_null() {
        close(fd);
        shm_unlink(name_utf8);
        return ptr::null_mut();
    }
    ptr::write_bytes(view as *mut u8, 0, total_size);
    let hdr = &mut *(view as *mut WormholeHeader);
    hdr.magic = WORMHOLE_MAGIC;
    hdr.capacity = cap as u64;
    hdr.closed.store(0, Ordering::Release);
    hdr.write_pos.store(0, Ordering::Release);
    hdr.read_pos.store(0, Ordering::Release);

    let cname = CStr::from_ptr(name_utf8).to_owned();
    let boxed = Box::new(UnixWormholeHandle {
        fd,
        view_ptr: view as *mut u8,
        capacity: cap,
        total_size,
        name: Some(cname),
    });
    Box::into_raw(boxed) as *mut c_void
}

#[no_mangle]
pub unsafe extern "C" fn chimera_wormhole_open(name_utf8: *const c_char) -> *mut c_void {
    if name_utf8.is_null() {
        return ptr::null_mut();
    }
    let fd = shm_open(name_utf8, O_RDWR, 0o600);
    if fd < 0 {
        return ptr::null_mut();
    }
    let hdr_view = mmap(
        ptr::null_mut(),
        WORMHOLE_HEADER_SIZE,
        PROT_READ | PROT_WRITE,
        MAP_SHARED,
        fd,
        0,
    );
    if hdr_view == (-1isize) as *mut c_void || hdr_view.is_null() {
        close(fd);
        return ptr::null_mut();
    }
    let hdr = &*(hdr_view as *const WormholeHeader);
    if hdr.magic != WORMHOLE_MAGIC || !hdr.capacity.is_power_of_two() || hdr.capacity < 4096 {
        munmap(hdr_view, WORMHOLE_HEADER_SIZE);
        close(fd);
        return ptr::null_mut();
    }
    let cap = hdr.capacity as usize;
    munmap(hdr_view, WORMHOLE_HEADER_SIZE);

    let total_size = WORMHOLE_HEADER_SIZE + cap;
    let full_view = mmap(
        ptr::null_mut(),
        total_size,
        PROT_READ | PROT_WRITE,
        MAP_SHARED,
        fd,
        0,
    );
    if full_view == (-1isize) as *mut c_void || full_view.is_null() {
        close(fd);
        return ptr::null_mut();
    }
    let boxed = Box::new(UnixWormholeHandle {
        fd,
        view_ptr: full_view as *mut u8,
        capacity: cap,
        total_size,
        name: None,
    });
    Box::into_raw(boxed) as *mut c_void
}

#[no_mangle]
pub unsafe extern "C" fn chimera_wormhole_write(
    h: *mut c_void,
    data: *const u8,
    len: usize,
    timeout_ms: u32,
) -> isize {
    if h.is_null() || data.is_null() {
        return -1;
    }
    if len == 0 {
        return 0;
    }
    let wh = &*(h as *const UnixWormholeHandle);
    let hdr = &*(wh.view_ptr as *const WormholeHeader);
    let data_ptr = wh.view_ptr.add(WORMHOLE_HEADER_SIZE);
    let cap = wh.capacity;
    let mask = cap - 1;

    let mut written = 0usize;
    let start = Instant::now();
    let timeout = Duration::from_millis(timeout_ms as u64);
    let mut spins = 0u32;

    while written < len {
        if hdr.closed.load(Ordering::Acquire) >= 2 {
            return if written > 0 { written as isize } else { -1 };
        }
        let w = hdr.write_pos.load(Ordering::Relaxed);
        let r = hdr.read_pos.load(Ordering::Acquire);
        let used = w.wrapping_sub(r) as usize;
        let free = cap.saturating_sub(used);

        if free > 0 {
            let chunk = free.min(len - written);
            let idx = (w as usize) & mask;
            let first = chunk.min(cap - idx);
            ptr::copy_nonoverlapping(data.add(written), data_ptr.add(idx), first);
            if chunk > first {
                ptr::copy_nonoverlapping(data.add(written + first), data_ptr, chunk - first);
            }
            hdr.write_pos
                .store(w.wrapping_add(chunk as u64), Ordering::Release);
            written += chunk;
            spins = 0;
        } else {
            if timeout_ms == 0 || start.elapsed() >= timeout {
                return if written > 0 { written as isize } else { -2 };
            }
            if spins < 4096 {
                spins += 1;
                std::hint::spin_loop();
            } else if spins < 32768 {
                spins += 1;
                std::thread::yield_now();
            } else {
                std::thread::sleep(Duration::from_millis(1));
            }
        }
    }
    written as isize
}

#[no_mangle]
pub unsafe extern "C" fn chimera_wormhole_read(
    h: *mut c_void,
    out: *mut u8,
    max_len: usize,
    timeout_ms: u32,
) -> isize {
    if h.is_null() || out.is_null() {
        return -1;
    }
    if max_len == 0 {
        return 0;
    }
    let wh = &*(h as *const UnixWormholeHandle);
    let hdr = &*(wh.view_ptr as *const WormholeHeader);
    let data_ptr = wh.view_ptr.add(WORMHOLE_HEADER_SIZE);
    let cap = wh.capacity;
    let mask = cap - 1;

    let start = Instant::now();
    let timeout = Duration::from_millis(timeout_ms as u64);
    let mut spins = 0u32;

    loop {
        let r = hdr.read_pos.load(Ordering::Relaxed);
        let w = hdr.write_pos.load(Ordering::Acquire);
        let avail = w.wrapping_sub(r) as usize;

        if avail > 0 {
            let chunk = avail.min(max_len);
            let idx = (r as usize) & mask;
            let first = chunk.min(cap - idx);
            ptr::copy_nonoverlapping(data_ptr.add(idx), out, first);
            if chunk > first {
                ptr::copy_nonoverlapping(data_ptr, out.add(first), chunk - first);
            }
            hdr.read_pos
                .store(r.wrapping_add(chunk as u64), Ordering::Release);
            return chunk as isize;
        }
        if hdr.closed.load(Ordering::Acquire) != 0 {
            let w2 = hdr.write_pos.load(Ordering::Acquire);
            if w2.wrapping_sub(r) == 0 {
                return 0;
            }
            continue;
        }
        if timeout_ms == 0 || start.elapsed() >= timeout {
            return -2;
        }
        if spins < 4096 {
            spins += 1;
            std::hint::spin_loop();
        } else if spins < 32768 {
            spins += 1;
            std::thread::yield_now();
        } else {
            std::thread::sleep(Duration::from_millis(1));
        }
    }
}

#[no_mangle]
pub unsafe extern "C" fn chimera_wormhole_mark_eof(h: *mut c_void) {
    if h.is_null() {
        return;
    }
    let wh = &*(h as *const UnixWormholeHandle);
    let hdr = &*(wh.view_ptr as *const WormholeHeader);
    hdr.closed.store(1, Ordering::Release);
}

#[no_mangle]
pub unsafe extern "C" fn chimera_wormhole_close(h: *mut c_void) {
    if h.is_null() {
        return;
    }
    let wh = Box::from_raw(h as *mut UnixWormholeHandle);
    if !wh.view_ptr.is_null() {
        munmap(wh.view_ptr as *mut c_void, wh.total_size);
    }
    if wh.fd >= 0 {
        close(wh.fd);
    }
    if let Some(ref cname) = wh.name {
        shm_unlink(cname.as_ptr());
    }
}
