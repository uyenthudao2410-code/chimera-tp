//! CHIMERA Native X-Ray Core (Zero-Dependency Rust cdylib Module)
//!
//! Accelerates CHIMERA Omega-Spine's hottest pure-Python codebase paths with
//! byte-for-byte parity and instant kill-switch fallback (`CHIMERA_NATIVE_XRAY_DISABLE=1`):
//!   1. RFC 7693 BLAKE2s & RFC 6234 SHA-256 (bytes, single file, parallel multi-file batch)
//!   2. Fast code-outline primitives (`newline_offsets`, `mask_js_ts`, `mask_csharp`)
//!   3. Parallel sorted directory search + literal/word/anchor matcher & complex-regex prefilter
//!   4. Wild Idea: Bounded (<1 MiB) Mtime-Validated 1024-bit Trigram Bloom File Index

use std::collections::{HashMap, VecDeque};
use std::fs::{self, File};
use std::io::{self, Read, Seek};
#[cfg(unix)]
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::ptr;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{OnceLock, RwLock};

// ===========================================================================
// 1. RFC 7693 BLAKE2s (100% Exact Parity with Python hashlib.blake2s)
// ===========================================================================

const BLAKE2S_IV: [u32; 8] = [
    0x6A09_E667,
    0xBB67_AE85,
    0x3C6E_F372,
    0xA54F_F53A,
    0x510E_527F,
    0x9B05_688C,
    0x1F83_D9AB,
    0x5BE0_CD19,
];

const BLAKE2S_SIGMA: [[usize; 16]; 10] = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15],
    [14, 10, 4, 8, 9, 15, 13, 6, 1, 12, 0, 2, 11, 7, 5, 3],
    [11, 8, 12, 0, 5, 2, 15, 13, 10, 14, 3, 6, 7, 1, 9, 4],
    [7, 9, 3, 1, 13, 12, 11, 14, 2, 6, 5, 10, 4, 0, 15, 8],
    [9, 0, 5, 7, 2, 4, 10, 15, 14, 1, 11, 12, 6, 8, 3, 13],
    [2, 12, 6, 10, 0, 11, 8, 3, 4, 13, 7, 5, 15, 14, 1, 9],
    [12, 5, 1, 15, 14, 13, 4, 10, 0, 7, 6, 3, 9, 2, 8, 11],
    [13, 11, 7, 14, 12, 1, 3, 9, 5, 0, 15, 4, 8, 6, 2, 10],
    [6, 15, 14, 9, 11, 3, 0, 8, 12, 2, 13, 7, 1, 4, 10, 5],
    [10, 2, 8, 4, 7, 6, 1, 5, 15, 11, 9, 14, 3, 12, 13, 0],
];

struct Blake2s {
    h: [u32; 8],
    t: u64,
    buf: [u8; 64],
    buflen: usize,
    outlen: usize,
}

impl Blake2s {
    #[inline]
    fn new(outlen: usize) -> Self {
        let mut h = BLAKE2S_IV;
        h[0] ^= 0x0101_0000u32 ^ (outlen as u32);
        Self {
            h,
            t: 0,
            buf: [0u8; 64],
            buflen: 0,
            outlen,
        }
    }

    #[inline(always)]
    fn g(v: &mut [u32; 16], a: usize, b: usize, c: usize, d: usize, x: u32, y: u32) {
        v[a] = v[a].wrapping_add(v[b]).wrapping_add(x);
        v[d] = (v[d] ^ v[a]).rotate_right(16);
        v[c] = v[c].wrapping_add(v[d]);
        v[b] = (v[b] ^ v[c]).rotate_right(12);
        v[a] = v[a].wrapping_add(v[b]).wrapping_add(y);
        v[d] = (v[d] ^ v[a]).rotate_right(8);
        v[c] = v[c].wrapping_add(v[d]);
        v[b] = (v[b] ^ v[c]).rotate_right(7);
    }

    #[inline(always)]
    fn compress_block(&mut self, blk: &[u8; 64], last: bool) {
        let mut m = [0u32; 16];
        for i in 0..16 {
            let j = i * 4;
            m[i] = u32::from_le_bytes([blk[j], blk[j + 1], blk[j + 2], blk[j + 3]]);
        }
        let mut v = [
            self.h[0], self.h[1], self.h[2], self.h[3],
            self.h[4], self.h[5], self.h[6], self.h[7],
            BLAKE2S_IV[0], BLAKE2S_IV[1], BLAKE2S_IV[2], BLAKE2S_IV[3],
            BLAKE2S_IV[4] ^ (self.t as u32),
            BLAKE2S_IV[5] ^ ((self.t >> 32) as u32),
            if last { !BLAKE2S_IV[6] } else { BLAKE2S_IV[6] },
            BLAKE2S_IV[7],
        ];
        macro_rules! round {
            ($r:expr) => {{
                let s = &BLAKE2S_SIGMA[$r];
                Self::g(&mut v, 0, 4, 8, 12, m[s[0]], m[s[1]]);
                Self::g(&mut v, 1, 5, 9, 13, m[s[2]], m[s[3]]);
                Self::g(&mut v, 2, 6, 10, 14, m[s[4]], m[s[5]]);
                Self::g(&mut v, 3, 7, 11, 15, m[s[6]], m[s[7]]);
                Self::g(&mut v, 0, 5, 10, 15, m[s[8]], m[s[9]]);
                Self::g(&mut v, 1, 6, 11, 12, m[s[10]], m[s[11]]);
                Self::g(&mut v, 2, 7, 8, 13, m[s[12]], m[s[13]]);
                Self::g(&mut v, 3, 4, 9, 14, m[s[14]], m[s[15]]);
            }};
        }
        round!(0); round!(1); round!(2); round!(3); round!(4);
        round!(5); round!(6); round!(7); round!(8); round!(9);
        for i in 0..8 {
            self.h[i] ^= v[i] ^ v[i + 8];
        }
    }

    fn update(&mut self, mut input: &[u8]) {
        if input.is_empty() {
            return;
        }
        if self.buflen > 0 {
            if self.buflen == 64 {
                self.t = self.t.wrapping_add(64);
                let blk = self.buf;
                self.compress_block(&blk, false);
                self.buflen = 0;
            } else {
                let take = (64 - self.buflen).min(input.len());
                self.buf[self.buflen..self.buflen + take].copy_from_slice(&input[..take]);
                self.buflen += take;
                input = &input[take..];
                if input.is_empty() {
                    return;
                }
                if self.buflen == 64 {
                    self.t = self.t.wrapping_add(64);
                    let blk = self.buf;
                    self.compress_block(&blk, false);
                    self.buflen = 0;
                }
            }
        }
        // Zero-copy direct block compression for all full blocks EXCEPT the final block!
        while input.len() > 64 {
            self.t = self.t.wrapping_add(64);
            let blk: &[u8; 64] = input[..64].try_into().unwrap();
            self.compress_block(blk, false);
            input = &input[64..];
        }
        if !input.is_empty() {
            self.buf[..input.len()].copy_from_slice(input);
            self.buflen = input.len();
        }
    }

    fn finalize(mut self, out: &mut [u8]) {
        self.t = self.t.wrapping_add(self.buflen as u64);
        for b in &mut self.buf[self.buflen..64] {
            *b = 0;
        }
        let blk = self.buf;
        self.compress_block(&blk, true);
        let mut full = [0u8; 32];
        for i in 0..8 {
            full[i * 4..i * 4 + 4].copy_from_slice(&self.h[i].to_le_bytes());
        }
        out[..self.outlen].copy_from_slice(&full[..self.outlen]);
    }
}

fn blake2s_file_impl(path: &Path, digest_size: usize, out: &mut [u8]) -> Result<i64, ()> {
    let mut f = File::open(path).map_err(|_| ())?;
    let mut st = Blake2s::new(digest_size);
    let mut buf = [0u8; 65536];
    let mut total: i64 = 0;
    loop {
        let n = f.read(&mut buf).map_err(|_| ())?;
        if n == 0 {
            break;
        }
        st.update(&buf[..n]);
        total += n as i64;
    }
    st.finalize(out);
    Ok(total)
}

#[no_mangle]
pub unsafe extern "C" fn chimera_blake2s_bytes(
    data: *const u8,
    len: usize,
    digest_size: usize,
    out: *mut u8,
) -> i32 {
    if out.is_null() || digest_size == 0 || digest_size > 32 {
        return -1;
    }
    let slice = if data.is_null() || len == 0 {
        &[]
    } else {
        std::slice::from_raw_parts(data, len)
    };
    let out_slice = std::slice::from_raw_parts_mut(out, digest_size);
    let mut st = Blake2s::new(digest_size);
    st.update(slice);
    st.finalize(out_slice);
    0
}

#[no_mangle]
pub unsafe extern "C" fn chimera_blake2s_file(
    path_ptr: *const u8,
    path_len: usize,
    digest_size: usize,
    out: *mut u8,
) -> i32 {
    if path_ptr.is_null() || path_len == 0 || out.is_null() || digest_size == 0 || digest_size > 32 {
        return -1;
    }
    let pbytes = std::slice::from_raw_parts(path_ptr, path_len);
    let pstr = match std::str::from_utf8(pbytes) {
        Ok(s) => s,
        Err(_) => return -1,
    };
    let out_slice = std::slice::from_raw_parts_mut(out, digest_size);
    match blake2s_file_impl(Path::new(pstr), digest_size, out_slice) {
        Ok(_) => 0,
        Err(_) => -2,
    }
}

#[no_mangle]
pub unsafe extern "C" fn chimera_blake2s_batch(
    paths_nul_ptr: *const u8,
    paths_nul_len: usize,
    digest_size: usize,
    out_digests: *mut u8,
    out_sizes: *mut i64,
    max_files: usize,
) -> isize {
    if paths_nul_ptr.is_null()
        || out_digests.is_null()
        || out_sizes.is_null()
        || digest_size == 0
        || digest_size > 32
        || max_files == 0
    {
        return -1;
    }
    let raw = std::slice::from_raw_parts(paths_nul_ptr, paths_nul_len);
    let paths: Vec<&str> = raw
        .split(|&b| b == 0)
        .filter(|s| !s.is_empty())
        .take(max_files)
        .filter_map(|s| std::str::from_utf8(s).ok())
        .collect();
    let count = paths.len();
    if count == 0 {
        return 0;
    }
    let digests_out = std::slice::from_raw_parts_mut(out_digests, count * digest_size);
    let sizes_out = std::slice::from_raw_parts_mut(out_sizes, count);

    if count < 8 {
        for (i, p) in paths.iter().enumerate() {
            let slot = &mut digests_out[i * digest_size..(i + 1) * digest_size];
            match blake2s_file_impl(Path::new(p), digest_size, slot) {
                Ok(sz) => sizes_out[i] = sz,
                Err(_) => {
                    slot.fill(0);
                    sizes_out[i] = -1;
                }
            }
        }
    } else {
        let threads = std::thread::available_parallelism()
            .map(|n| n.get())
            .unwrap_or(2)
            .min(4)
            .min(count);
        let chunk_sz = (count + threads - 1) / threads;
        let mut results: Vec<([u8; 32], i64)> = vec![([0u8; 32], -1); count];
        std::thread::scope(|s| {
            let mut p_iter = paths.chunks(chunk_sz);
            let mut r_iter = results.chunks_mut(chunk_sz);
            while let (Some(pc), Some(rc)) = (p_iter.next(), r_iter.next()) {
                s.spawn(move || {
                    for (p, (dig, sz)) in pc.iter().zip(rc.iter_mut()) {
                        match blake2s_file_impl(Path::new(p), digest_size, &mut dig[..digest_size]) {
                            Ok(n) => *sz = n,
                            Err(_) => {
                                dig.fill(0);
                                *sz = -1;
                            }
                        }
                    }
                });
            }
        });
        for (i, (dig, sz)) in results.into_iter().enumerate() {
            digests_out[i * digest_size..(i + 1) * digest_size].copy_from_slice(&dig[..digest_size]);
            sizes_out[i] = sz;
        }
    }
    count as isize
}

// ===========================================================================
// 2. RFC 6234 SHA-256 (for fast `_sha256_file` & `file_hash`)
// ===========================================================================

const SHA256_K: [u32; 64] = [
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
];

struct Sha256 {
    h: [u32; 8],
    len_bytes: u64,
    buf: [u8; 64],
    buflen: usize,
}

impl Sha256 {
    fn new() -> Self {
        Self {
            h: [
                0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
                0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
            ],
            len_bytes: 0,
            buf: [0u8; 64],
            buflen: 0,
        }
    }

    fn compress(&mut self, block: &[u8; 64]) {
        let mut w = [0u32; 64];
        for i in 0..16 {
            let j = i * 4;
            w[i] = u32::from_be_bytes([block[j], block[j + 1], block[j + 2], block[j + 3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = self.h;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = h.wrapping_add(s1).wrapping_add(ch).wrapping_add(SHA256_K[i]).wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(t1);
            d = c;
            c = b;
            b = a;
            a = t1.wrapping_add(t2);
        }
        self.h[0] = self.h[0].wrapping_add(a);
        self.h[1] = self.h[1].wrapping_add(b);
        self.h[2] = self.h[2].wrapping_add(c);
        self.h[3] = self.h[3].wrapping_add(d);
        self.h[4] = self.h[4].wrapping_add(e);
        self.h[5] = self.h[5].wrapping_add(f);
        self.h[6] = self.h[6].wrapping_add(g);
        self.h[7] = self.h[7].wrapping_add(h);
    }

    fn update(&mut self, mut input: &[u8]) {
        self.len_bytes = self.len_bytes.wrapping_add(input.len() as u64);
        if self.buflen > 0 {
            let take = (64 - self.buflen).min(input.len());
            self.buf[self.buflen..self.buflen + take].copy_from_slice(&input[..take]);
            self.buflen += take;
            input = &input[take..];
            if self.buflen == 64 {
                let blk = self.buf;
                self.compress(&blk);
                self.buflen = 0;
            }
        }
        while input.len() >= 64 {
            let blk: [u8; 64] = input[..64].try_into().unwrap();
            self.compress(&blk);
            input = &input[64..];
        }
        if !input.is_empty() {
            self.buf[..input.len()].copy_from_slice(input);
            self.buflen = input.len();
        }
    }

    fn finalize(mut self) -> [u8; 32] {
        let bit_len = self.len_bytes.wrapping_mul(8);
        self.buf[self.buflen] = 0x80;
        self.buflen += 1;
        if self.buflen > 56 {
            for b in &mut self.buf[self.buflen..64] {
                *b = 0;
            }
            let blk = self.buf;
            self.compress(&blk);
            self.buflen = 0;
        }
        for b in &mut self.buf[self.buflen..56] {
            *b = 0;
        }
        self.buf[56..64].copy_from_slice(&bit_len.to_be_bytes());
        let blk = self.buf;
        self.compress(&blk);
        let mut out = [0u8; 32];
        for i in 0..8 {
            out[i * 4..i * 4 + 4].copy_from_slice(&self.h[i].to_be_bytes());
        }
        out
    }
}

fn sha256_file_impl(path: &Path) -> Result<([u8; 32], i64), ()> {
    let mut f = File::open(path).map_err(|_| ())?;
    let mut st = Sha256::new();
    let mut buf = [0u8; 65536];
    let mut total: i64 = 0;
    loop {
        let n = f.read(&mut buf).map_err(|_| ())?;
        if n == 0 {
            break;
        }
        st.update(&buf[..n]);
        total += n as i64;
    }
    Ok((st.finalize(), total))
}

#[no_mangle]
pub unsafe extern "C" fn chimera_sha256_file(
    path_ptr: *const u8,
    path_len: usize,
    out32: *mut u8,
) -> i32 {
    if path_ptr.is_null() || path_len == 0 || out32.is_null() {
        return -1;
    }
    let pstr = match std::str::from_utf8(std::slice::from_raw_parts(path_ptr, path_len)) {
        Ok(s) => s,
        Err(_) => return -1,
    };
    match sha256_file_impl(Path::new(pstr)) {
        Ok((dig, _)) => {
            ptr::copy_nonoverlapping(dig.as_ptr(), out32, 32);
            0
        }
        Err(_) => -2,
    }
}

#[no_mangle]
pub unsafe extern "C" fn chimera_sha256_batch(
    paths_nul_ptr: *const u8,
    paths_nul_len: usize,
    out_digests: *mut u8,
    out_sizes: *mut i64,
    max_files: usize,
) -> isize {
    if paths_nul_ptr.is_null() || out_digests.is_null() || out_sizes.is_null() || max_files == 0 {
        return -1;
    }
    let raw = std::slice::from_raw_parts(paths_nul_ptr, paths_nul_len);
    let paths: Vec<&str> = raw
        .split(|&b| b == 0)
        .filter(|s| !s.is_empty())
        .take(max_files)
        .filter_map(|s| std::str::from_utf8(s).ok())
        .collect();
    let count = paths.len();
    if count == 0 {
        return 0;
    }
    let digests_out = std::slice::from_raw_parts_mut(out_digests, count * 32);
    let sizes_out = std::slice::from_raw_parts_mut(out_sizes, count);
    if count < 8 {
        for (i, p) in paths.iter().enumerate() {
            match sha256_file_impl(Path::new(p)) {
                Ok((dig, sz)) => {
                    digests_out[i * 32..(i + 1) * 32].copy_from_slice(&dig);
                    sizes_out[i] = sz;
                }
                Err(_) => {
                    digests_out[i * 32..(i + 1) * 32].fill(0);
                    sizes_out[i] = -1;
                }
            }
        }
    } else {
        let threads = std::thread::available_parallelism()
            .map(|n| n.get())
            .unwrap_or(2)
            .min(4)
            .min(count);
        let chunk_sz = (count + threads - 1) / threads;
        let mut results: Vec<([u8; 32], i64)> = vec![([0u8; 32], -1); count];
        std::thread::scope(|s| {
            let mut p_iter = paths.chunks(chunk_sz);
            let mut r_iter = results.chunks_mut(chunk_sz);
            while let (Some(pc), Some(rc)) = (p_iter.next(), r_iter.next()) {
                s.spawn(move || {
                    for (p, (dig, sz)) in pc.iter().zip(rc.iter_mut()) {
                        match sha256_file_impl(Path::new(p)) {
                            Ok((d, n)) => {
                                *dig = d;
                                *sz = n;
                            }
                            Err(_) => {
                                dig.fill(0);
                                *sz = -1;
                            }
                        }
                    }
                });
            }
        });
        for (i, (dig, sz)) in results.into_iter().enumerate() {
            digests_out[i * 32..(i + 1) * 32].copy_from_slice(&dig);
            sizes_out[i] = sz;
        }
    }
    count as isize
}

// ===========================================================================
// 3. Fast Native Code Outline Primitives (Char-Exact Parity with csharp_xray)
// ===========================================================================

#[inline]
fn is_pure_ascii(bytes: &[u8]) -> bool {
    let mut i = 0usize;
    while i + 8 <= bytes.len() {
        let w = u64::from_ne_bytes(bytes[i..i + 8].try_into().unwrap());
        if (w & 0x8080_8080_8080_8080) != 0 {
            return false;
        }
        i += 8;
    }
    while i < bytes.len() {
        if bytes[i] >= 0x80 {
            return false;
        }
        i += 1;
    }
    true
}

#[no_mangle]
pub unsafe extern "C" fn chimera_newline_offsets(
    utf8_ptr: *const u8,
    utf8_len: usize,
    out_offsets: *mut u64,
    max_out: usize,
) -> isize {
    if utf8_len == 0 || utf8_ptr.is_null() {
        return 0;
    }
    let bytes = std::slice::from_raw_parts(utf8_ptr, utf8_len);
    let mut count = 0usize;
    if is_pure_ascii(bytes) {
        for (i, &b) in bytes.iter().enumerate() {
            if b == b'\n' {
                if !out_offsets.is_null() && count < max_out {
                    *out_offsets.add(count) = i as u64;
                }
                count += 1;
            }
        }
    } else {
        let mut char_idx = 0u64;
        for &b in bytes {
            if (b & 0xC0) != 0x80 {
                if b == b'\n' {
                    if !out_offsets.is_null() && count < max_out {
                        *out_offsets.add(count) = char_idx;
                    }
                    count += 1;
                }
                char_idx += 1;
            }
        }
    }
    if !out_offsets.is_null() && count > max_out {
        return -(count as isize);
    }
    count as isize
}

#[inline]
fn push_blank_preserving_nl_bytes(src: &[u8], out: &mut Vec<u8>) {
    for &b in src {
        if b == b'\n' {
            out.push(b'\n');
        } else if (b & 0xC0) != 0x80 {
            out.push(b' ');
        }
    }
}

#[inline]
fn next_utf8_char_end(bytes: &[u8], pos: usize) -> usize {
    if pos >= bytes.len() {
        return bytes.len();
    }
    let b = bytes[pos];
    let step = if b < 0x80 {
        1
    } else if (b & 0xE0) == 0xC0 {
        2
    } else if (b & 0xF0) == 0xE0 {
        3
    } else {
        4
    };
    (pos + step).min(bytes.len())
}

#[inline]
fn find_subslice(hay: &[u8], needle: &[u8], start: usize) -> Option<usize> {
    if needle.is_empty() {
        return Some(start);
    }
    if start + needle.len() > hay.len() {
        return None;
    }
    let first = needle[0];
    let nlen = needle.len();
    let end = hay.len() - nlen;
    let mut i = start;
    while i <= end {
        if hay[i] == first && &hay[i..i + nlen] == needle {
            return Some(i);
        }
        i += 1;
    }
    None
}

#[no_mangle]
pub unsafe extern "C" fn chimera_mask_js_ts(
    utf8_ptr: *const u8,
    utf8_len: usize,
    out_buf: *mut u8,
    out_cap: usize,
) -> isize {
    if utf8_len == 0 {
        return 0;
    }
    if utf8_ptr.is_null() || out_buf.is_null() || out_cap < utf8_len {
        return -1;
    }
    let b = std::slice::from_raw_parts(utf8_ptr, utf8_len);
    let n = b.len();
    let mut out = Vec::with_capacity(n);
    let mut i = 0usize;

    while i < n {
        let ch = b[i];
        if ch == b'/' && i + 1 < n {
            if b[i + 1] == b'/' {
                let start = i;
                i += 2;
                while i < n && b[i] != b'\n' {
                    i += 1;
                }
                push_blank_preserving_nl_bytes(&b[start..i], &mut out);
                continue;
            }
            if b[i + 1] == b'*' {
                let start = i;
                let stop = match find_subslice(b, b"*/", i + 2) {
                    Some(idx) => idx + 2,
                    None => n,
                };
                push_blank_preserving_nl_bytes(&b[start..stop], &mut out);
                i = stop;
                continue;
            }
        }
        if ch == b'"' || ch == b'\'' || ch == b'`' {
            let start = i;
            let q = ch;
            i += 1;
            while i < n {
                let c = b[i];
                if c == b'\\' {
                    i = next_utf8_char_end(b, i + 1);
                    continue;
                }
                if c == q {
                    i += 1;
                    break;
                }
                if q != b'`' && (c == b'\n' || c == b'\r') {
                    break;
                }
                i += 1;
            }
            push_blank_preserving_nl_bytes(&b[start..i], &mut out);
            continue;
        }
        out.push(ch);
        i += 1;
    }

    if out.len() > out_cap {
        return -1;
    }
    ptr::copy_nonoverlapping(out.as_ptr(), out_buf, out.len());
    out.len() as isize
}

fn scan_cs_raw_string(b: &[u8], start: usize, dollar_count: usize, quote_count: usize) -> (usize, bool) {
    let n = b.len();
    let pos = start + dollar_count + quote_count;
    let closing = vec![b'"'; quote_count];
    while pos < n {
        let Some(idx) = find_subslice(b, &closing, pos) else {
            return (n, false);
        };
        let end = idx + quote_count;
        if end < n && b[end] == b'"' {
            let mut run_end = end;
            while run_end < n && b[run_end] == b'"' {
                run_end += 1;
            }
            return (run_end, true);
        }
        return (end, true);
    }
    (n, false)
}

fn scan_cs_interpolated_string(
    b: &[u8],
    start: usize,
    is_verbatim: bool,
    dollar_count: usize,
) -> (usize, bool) {
    let n = b.len();
    let mut pos = start;
    while pos < n && (b[pos] == b'$' || b[pos] == b'@') {
        pos += 1;
    }
    if pos >= n || b[pos] != b'"' {
        return (pos, false);
    }
    pos += 1;

    while pos < n {
        let ch = b[pos];
        if ch == b'"' {
            if is_verbatim && pos + 1 < n && b[pos + 1] == b'"' {
                pos += 2;
                continue;
            }
            return (pos + 1, true);
        }
        if !is_verbatim {
            if ch == b'\\' {
                if pos + 1 < n {
                    pos = next_utf8_char_end(b, pos + 1);
                    continue;
                }
                return (n, false);
            }
            if ch == b'\n' || ch == b'\r' {
                return (pos, false);
            }
        }
        if ch == b'{' {
            let mut run = 1usize;
            while pos + run < n && b[pos + run] == b'{' {
                run += 1;
            }
            if run >= 2 && dollar_count == 1 {
                pos += (run / 2) * 2;
                if run % 2 == 0 {
                    continue;
                }
            } else if run < dollar_count {
                pos += run;
                continue;
            } else {
                pos += dollar_count - 1;
            }
            pos += 1;
            let mut brace_d = 1usize;
            let mut paren_d = 0usize;
            let mut bracket_d = 0usize;
            let mut ternary_d = 0usize;
            let mut in_format = false;
            while pos < n && brace_d > 0 {
                let c = b[pos];
                if in_format {
                    if c == b'}' {
                        brace_d -= 1;
                        pos += 1;
                        break;
                    }
                    if !is_verbatim && (c == b'\n' || c == b'\r') {
                        return (pos, false);
                    }
                    pos += 1;
                    continue;
                }
                if c == b'"' {
                    if pos + 2 < n && &b[pos..pos + 3] == b"\"\"\"" {
                        let mut qlen = 3usize;
                        while pos + qlen < n && b[pos + qlen] == b'"' {
                            qlen += 1;
                        }
                        let (np, ok_raw) = scan_cs_raw_string(b, pos, 0, qlen);
                        pos = np;
                        if !ok_raw {
                            return (pos, false);
                        }
                        continue;
                    }
                    pos += 1;
                    while pos < n {
                        let sc = b[pos];
                        if sc == b'\\' {
                            pos = next_utf8_char_end(b, pos + 1);
                            continue;
                        }
                        if sc == b'"' {
                            pos += 1;
                            break;
                        }
                        if sc == b'\n' || sc == b'\r' {
                            return (pos, false);
                        }
                        pos += 1;
                    }
                    continue;
                }
                if c == b'@' && pos + 1 < n && b[pos + 1] == b'"' {
                    pos += 2;
                    while pos < n {
                        if b[pos] == b'"' {
                            if pos + 1 < n && b[pos + 1] == b'"' {
                                pos += 2;
                                continue;
                            }
                            pos += 1;
                            break;
                        }
                        pos += 1;
                    }
                    continue;
                }
                if c == b'$'
                    && pos + 1 < n
                    && (b[pos + 1] == b'"'
                        || (b[pos + 1] == b'@' && pos + 2 < n && b[pos + 2] == b'"'))
                {
                    let sub_verb = b[pos + 1] == b'@';
                    let (np, ok_sub) = scan_cs_interpolated_string(b, pos, sub_verb, 1);
                    pos = np;
                    if !ok_sub {
                        return (pos, false);
                    }
                    continue;
                }
                if c == b'\'' {
                    pos += 1;
                    if pos < n && b[pos] == b'\\' {
                        pos = next_utf8_char_end(b, pos + 1);
                    } else if pos < n {
                        pos = next_utf8_char_end(b, pos);
                    }
                    while pos < n && b[pos] != b'\'' && b[pos] != b'\n' && b[pos] != b'\r' {
                        pos += 1;
                    }
                    if pos < n && b[pos] == b'\'' {
                        pos += 1;
                    }
                    continue;
                }
                if c == b'/' && pos + 1 < n && b[pos + 1] == b'/' {
                    match find_subslice(b, b"\n", pos + 2) {
                        Some(nl) => pos = nl + 1,
                        None => pos = n,
                    }
                    continue;
                }
                if c == b'/' && pos + 1 < n && b[pos + 1] == b'*' {
                    match find_subslice(b, b"*/", pos + 2) {
                        Some(end_c) => pos = end_c + 2,
                        None => return (n, false),
                    }
                    continue;
                }
                match c {
                    b'(' => paren_d += 1,
                    b')' => paren_d = paren_d.saturating_sub(1),
                    b'[' => bracket_d += 1,
                    b']' => bracket_d = bracket_d.saturating_sub(1),
                    b'{' => brace_d += 1,
                    b'}' => {
                        brace_d -= 1;
                        pos += 1;
                        continue;
                    }
                    b'?' if brace_d == 1 && paren_d == 0 && bracket_d == 0 => {
                        let nxt = if pos + 1 < n { b[pos + 1] } else { 0 };
                        if nxt != b'.' && nxt != b'[' && nxt != b'?' {
                            ternary_d += 1;
                        }
                    }
                    b':' if brace_d == 1 && paren_d == 0 && bracket_d == 0 => {
                        if ternary_d > 0 {
                            ternary_d -= 1;
                        } else {
                            in_format = true;
                        }
                    }
                    _ => {}
                }
                pos += 1;
            }
            if brace_d > 0 {
                return (pos, false);
            }
            continue;
        }
        if ch == b'}' && pos + 1 < n && b[pos + 1] == b'}' {
            pos += 2;
            continue;
        }
        pos += 1;
    }
    (n, false)
}

fn is_only_ws_utf8(slice: &[u8]) -> bool {
    if is_pure_ascii(slice) {
        return slice.iter().all(|&b| matches!(b, b' ' | b'\t' | b'\r' | b'\n' | 0x0b | 0x0c | 0x1c..=0x1f));
    }
    match std::str::from_utf8(slice) {
        Ok(s) => s.trim_matches(|c: char| c.is_whitespace() || matches!(c, '\x1c'..='\x1f')).is_empty(),
        Err(_) => false,
    }
}

#[no_mangle]
pub unsafe extern "C" fn chimera_mask_csharp(
    utf8_ptr: *const u8,
    utf8_len: usize,
    out_buf: *mut u8,
    out_cap: usize,
) -> isize {
    if utf8_len == 0 {
        return 0;
    }
    if utf8_ptr.is_null() || out_buf.is_null() || out_cap < utf8_len {
        return -1;
    }
    let b = std::slice::from_raw_parts(utf8_ptr, utf8_len);
    let n = b.len();
    let mut out = Vec::with_capacity(n);
    let mut i = 0usize;

    while i < n {
        let ch = b[i];
        if ch == b'/' && i + 1 < n {
            if b[i + 1] == b'/' {
                let start = i;
                i += 2;
                while i < n && b[i] != b'\n' {
                    i += 1;
                }
                push_blank_preserving_nl_bytes(&b[start..i], &mut out);
                continue;
            }
            if b[i + 1] == b'*' {
                let start = i;
                let stop = match find_subslice(b, b"*/", i + 2) {
                    Some(idx) => idx + 2,
                    None => n,
                };
                push_blank_preserving_nl_bytes(&b[start..stop], &mut out);
                i = stop;
                continue;
            }
        }
        if ch == b'#' {
            let line_start = match b[..i].iter().rposition(|&x| x == b'\n') {
                Some(nl) => nl + 1,
                None => 0,
            };
            if is_only_ws_utf8(&b[line_start..i]) {
                let start = i;
                i += 1;
                while i < n && b[i] != b'\n' {
                    i += 1;
                }
                push_blank_preserving_nl_bytes(&b[start..i], &mut out);
            } else {
                out.push(b'#');
                i += 1;
            }
            continue;
        }
        if ch == b'$' {
            let start = i;
            let mut d_cnt = 0usize;
            while start + d_cnt < n && b[start + d_cnt] == b'$' {
                d_cnt += 1;
            }
            let after_d = start + d_cnt;
            if after_d + 1 < n && b[after_d] == b'@' && b[after_d + 1] == b'"' {
                let (stop, _) = scan_cs_interpolated_string(b, start, true, d_cnt);
                push_blank_preserving_nl_bytes(&b[start..stop], &mut out);
                i = stop;
                continue;
            }
            if after_d < n && b[after_d] == b'"' {
                let mut q_cnt = 0usize;
                while after_d + q_cnt < n && b[after_d + q_cnt] == b'"' {
                    q_cnt += 1;
                }
                if q_cnt >= 3 {
                    let (stop, _) = scan_cs_raw_string(b, start, d_cnt, q_cnt);
                    push_blank_preserving_nl_bytes(&b[start..stop], &mut out);
                    i = stop;
                    continue;
                }
                if d_cnt == 1 {
                    let (stop, _) = scan_cs_interpolated_string(b, start, false, 1);
                    push_blank_preserving_nl_bytes(&b[start..stop], &mut out);
                    i = stop;
                    continue;
                }
            }
            out.push(b'$');
            i += 1;
            continue;
        }
        if ch == b'@' {
            let start = i;
            if start + 1 < n && b[start + 1] == b'$' {
                let mut d_cnt = 0usize;
                while start + 1 + d_cnt < n && b[start + 1 + d_cnt] == b'$' {
                    d_cnt += 1;
                }
                if start + 1 + d_cnt < n && b[start + 1 + d_cnt] == b'"' {
                    let (stop, _) = scan_cs_interpolated_string(b, start, true, d_cnt);
                    push_blank_preserving_nl_bytes(&b[start..stop], &mut out);
                    i = stop;
                    continue;
                }
            }
            if start + 1 < n && b[start + 1] == b'"' {
                let mut p = start + 2;
                while p < n {
                    match b[p..].iter().position(|&x| x == b'"') {
                        None => {
                            p = n;
                            break;
                        }
                        Some(rel_q) => {
                            let q = p + rel_q;
                            if q + 1 < n && b[q + 1] == b'"' {
                                p = q + 2;
                                continue;
                            }
                            p = q + 1;
                            break;
                        }
                    }
                }
                push_blank_preserving_nl_bytes(&b[start..p], &mut out);
                i = p;
                continue;
            }
            out.push(b'@');
            i += 1;
            continue;
        }
        if ch == b'"' {
            let start = i;
            let mut q_cnt = 0usize;
            while start + q_cnt < n && b[start + q_cnt] == b'"' {
                q_cnt += 1;
            }
            if q_cnt >= 3 {
                let (stop, _) = scan_cs_raw_string(b, start, 0, q_cnt);
                push_blank_preserving_nl_bytes(&b[start..stop], &mut out);
                i = stop;
                continue;
            }
            let mut p = start + 1;
            while p < n {
                let c = b[p];
                if c == b'\\' {
                    p = next_utf8_char_end(b, p + 1);
                    continue;
                }
                if c == b'"' {
                    p += 1;
                    break;
                }
                if c == b'\n' || c == b'\r' {
                    break;
                }
                p += 1;
            }
            push_blank_preserving_nl_bytes(&b[start..p], &mut out);
            i = p;
            continue;
        }
        if ch == b'\'' {
            let start = i;
            let mut p = start + 1;
            while p < n {
                let c = b[p];
                if c == b'\\' {
                    p = next_utf8_char_end(b, p + 1);
                    continue;
                }
                if c == b'\'' {
                    p += 1;
                    break;
                }
                if c == b'\n' || c == b'\r' {
                    break;
                }
                p += 1;
            }
            push_blank_preserving_nl_bytes(&b[start..p], &mut out);
            i = p;
            continue;
        }
        out.push(ch);
        i += 1;
    }

    if out.len() > out_cap {
        return -1;
    }
    ptr::copy_nonoverlapping(out.as_ptr(), out_buf, out.len());
    out.len() as isize
}

// ===========================================================================
// 4. Wild Idea: Bounded (<1 MiB) Mtime-Validated 1024-bit Trigram Bloom Index
// ===========================================================================

const MAX_BLOOM_ENTRIES: usize = 1536;

#[derive(Clone)]
struct BloomEntry {
    mtime_sec: i64,
    mtime_nsec: i64,
    size: u64,
    bits: [u64; 128],
}

struct TrigramBloomCache {
    map: HashMap<String, BloomEntry>,
    order: VecDeque<String>,
}

impl TrigramBloomCache {
    fn new() -> Self {
        Self {
            map: HashMap::with_capacity(256),
            order: VecDeque::with_capacity(256),
        }
    }

    fn get_if_fresh(&self, key: &str, mtime_sec: i64, mtime_nsec: i64, size: u64) -> Option<[u64; 128]> {
        let e = self.map.get(key)?;
        if e.mtime_sec == mtime_sec && e.mtime_nsec == mtime_nsec && e.size == size {
            Some(e.bits)
        } else {
            None
        }
    }

    fn insert(&mut self, key: String, mtime_sec: i64, mtime_nsec: i64, size: u64, bits: [u64; 128]) {
        if let Some(existing) = self.map.get_mut(&key) {
            existing.mtime_sec = mtime_sec;
            existing.mtime_nsec = mtime_nsec;
            existing.size = size;
            existing.bits = bits;
            return;
        }
        while self.map.len() >= MAX_BLOOM_ENTRIES {
            if let Some(oldest) = self.order.pop_front() {
                self.map.remove(&oldest);
            } else {
                break;
            }
        }
        self.order.push_back(key.clone());
        self.map.insert(
            key,
            BloomEntry {
                mtime_sec,
                mtime_nsec,
                size,
                bits,
            },
        );
    }

    fn invalidate(&mut self, key: Option<&str>) {
        match key {
            Some(k) => {
                self.map.remove(k);
            }
            None => {
                self.map.clear();
                self.order.clear();
            }
        }
    }
}

static BLOOM_CACHE: OnceLock<RwLock<TrigramBloomCache>> = OnceLock::new();
static BLOOM_SKIPS: AtomicU64 = AtomicU64::new(0);
static BLOOM_HITS: AtomicU64 = AtomicU64::new(0);

#[inline]
fn bloom_cache() -> &'static RwLock<TrigramBloomCache> {
    BLOOM_CACHE.get_or_init(|| RwLock::new(TrigramBloomCache::new()))
}

#[inline(always)]
fn trigram_hashes(a: u8, b: u8, c: u8) -> (usize, usize) {
    let x = ((a.to_ascii_lowercase() as u32) << 16)
        | ((b.to_ascii_lowercase() as u32) << 8)
        | (c.to_ascii_lowercase() as u32);
    let h1 = x.wrapping_mul(0x9E37_79B1);
    let h2 = (x ^ (h1 >> 16)).wrapping_mul(0x85EB_CA6B);
    (((h1 >> 19) & 8191) as usize, ((h2 >> 19) & 8191) as usize)
}

fn add_trigram_bloom(bits: &mut [u64; 128], bytes: &[u8]) {
    for tri in bytes.windows(3) {
        let (b1, b2) = trigram_hashes(tri[0], tri[1], tri[2]);
        bits[b1 >> 6] |= 1u64 << (b1 & 63);
        bits[b2 >> 6] |= 1u64 << (b2 & 63);
    }
}

fn build_trigram_bloom(bytes: &[u8]) -> [u64; 128] {
    let mut bits = [0u64; 128];
    add_trigram_bloom(&mut bits, bytes);
    bits
}

#[inline]
fn bloom_contains_mask(file_bloom: &[u64; 128], query_mask: &[u64; 128]) -> bool {
    for k in 0..128 {
        if (file_bloom[k] & query_mask[k]) != query_mask[k] {
            return false;
        }
    }
    true
}

#[no_mangle]
pub unsafe extern "C" fn chimera_xray_bloom_invalidate(
    path_ptr: *const u8,
    path_len: usize,
) -> i32 {
    if let Ok(mut guard) = bloom_cache().write() {
        if path_ptr.is_null() || path_len == 0 {
            guard.invalidate(None);
        } else if let Ok(s) = std::str::from_utf8(std::slice::from_raw_parts(path_ptr, path_len)) {
            guard.invalidate(Some(s));
        }
        return 0;
    }
    -1
}

#[no_mangle]
pub unsafe extern "C" fn chimera_xray_bloom_stats(
    out_entries: *mut u64,
    out_skips: *mut u64,
    out_hits: *mut u64,
    out_bytes: *mut u64,
) -> i32 {
    let entries = bloom_cache()
        .read()
        .map(|g| g.map.len() as u64)
        .unwrap_or(0);
    if !out_entries.is_null() {
        *out_entries = entries;
    }
    if !out_skips.is_null() {
        *out_skips = BLOOM_SKIPS.load(Ordering::Relaxed);
    }
    if !out_hits.is_null() {
        *out_hits = BLOOM_HITS.load(Ordering::Relaxed);
    }
    if !out_bytes.is_null() {
        *out_bytes = entries * 1120;
    }
    0
}

// ===========================================================================
// 5. Fast Native Directory Walk, Glob Matcher & Parallel `regex_search`
// ===========================================================================

fn is_skip_dir(name: &str) -> bool {
    matches!(
        name,
        ".git"
            | "bin"
            | "obj"
            | "node_modules"
            | "__pycache__"
            | ".venv"
            | "venv"
            | "target"
            | "dist"
            | "build"
            | "artifacts"
            | ".pytest_cache"
            | ".mypy_cache"
            | ".ruff_cache"
            | ".next"
            | ".chimera_cold_backing"
    )
}

fn is_text_ext(filename: &str) -> bool {
    let Some(dot) = filename.rfind('.') else {
        return false;
    };
    if dot == 0 {
        return false;
    }
    let ext = &filename[dot..];
    ext.eq_ignore_ascii_case(".cs")
        || ext.eq_ignore_ascii_case(".csproj")
        || ext.eq_ignore_ascii_case(".sln")
        || ext.eq_ignore_ascii_case(".py")
        || ext.eq_ignore_ascii_case(".js")
        || ext.eq_ignore_ascii_case(".mjs")
        || ext.eq_ignore_ascii_case(".cjs")
        || ext.eq_ignore_ascii_case(".ts")
        || ext.eq_ignore_ascii_case(".tsx")
        || ext.eq_ignore_ascii_case(".jsx")
        || ext.eq_ignore_ascii_case(".rs")
        || ext.eq_ignore_ascii_case(".c")
        || ext.eq_ignore_ascii_case(".h")
        || ext.eq_ignore_ascii_case(".cpp")
        || ext.eq_ignore_ascii_case(".hpp")
        || ext.eq_ignore_ascii_case(".go")
        || ext.eq_ignore_ascii_case(".java")
        || ext.eq_ignore_ascii_case(".json")
        || ext.eq_ignore_ascii_case(".toml")
        || ext.eq_ignore_ascii_case(".yaml")
        || ext.eq_ignore_ascii_case(".yml")
        || ext.eq_ignore_ascii_case(".xml")
        || ext.eq_ignore_ascii_case(".md")
        || ext.eq_ignore_ascii_case(".txt")
        || ext.eq_ignore_ascii_case(".ini")
        || ext.eq_ignore_ascii_case(".cfg")
        || ext.eq_ignore_ascii_case(".sh")
        || ext.eq_ignore_ascii_case(".ps1")
        || ext.eq_ignore_ascii_case(".sql")
        || ext.eq_ignore_ascii_case(".html")
        || ext.eq_ignore_ascii_case(".css")
        || ext.eq_ignore_ascii_case(".razor")
        || ext.eq_ignore_ascii_case(".xaml")
}

fn fnmatch_match(pat: &[u8], text: &[u8]) -> bool {
    if pat == b"*" {
        return true;
    }
    let (mut pi, mut ti) = (0usize, 0usize);
    let mut star_pi: Option<usize> = None;
    let mut star_ti = 0usize;

    while ti < text.len() {
        if pi < pat.len() && pat[pi] == b'*' {
            star_pi = Some(pi);
            pi += 1;
            star_ti = ti;
        } else if pi < pat.len() && pat[pi] == b'?' {
            pi += 1;
            ti += 1;
        } else if pi < pat.len() && pat[pi] == b'[' {
            if let Some((matched, next_pi)) = match_char_class(pat, pi, text[ti]) {
                if matched {
                    pi = next_pi;
                    ti += 1;
                    continue;
                }
            } else if pat[pi] == text[ti] {
                pi += 1;
                ti += 1;
                continue;
            }
            if let Some(sp) = star_pi {
                pi = sp + 1;
                star_ti += 1;
                ti = star_ti;
            } else {
                return false;
            }
        } else if pi < pat.len() && pat[pi] == text[ti] {
            pi += 1;
            ti += 1;
        } else if let Some(sp) = star_pi {
            pi = sp + 1;
            star_ti += 1;
            ti = star_ti;
        } else {
            return false;
        }
    }
    while pi < pat.len() && pat[pi] == b'*' {
        pi += 1;
    }
    pi == pat.len()
}

fn match_char_class(pat: &[u8], start: usize, ch: u8) -> Option<(bool, usize)> {
    let mut i = start + 1;
    if i >= pat.len() {
        return None;
    }
    let negate = pat[i] == b'!';
    if negate {
        i += 1;
    }
    if i < pat.len() && pat[i] == b']' {
        i += 1;
    }
    let close = pat[i..].iter().position(|&b| b == b']')? + i;
    let body_start = if negate { start + 2 } else { start + 1 };
    let body = &pat[body_start..close];
    let mut matched = false;
    let mut j = 0usize;
    while j < body.len() {
        if j + 2 < body.len() && body[j + 1] == b'-' {
            if ch >= body[j] && ch <= body[j + 2] {
                matched = true;
            }
            j += 3;
        } else {
            if ch == body[j] {
                matched = true;
            }
            j += 1;
        }
    }
    Some((if negate { !matched } else { matched }, close + 1))
}

fn collect_sorted_scan_files(repo: &Path, base: &Path, glob_pat: &str) -> Vec<(PathBuf, String)> {
    let mut out: Vec<(PathBuf, String)> = Vec::new();
    if base.is_file() {
        let rel = base
            .strip_prefix(repo)
            .map(|p| p.to_string_lossy().replace('\\', "/"))
            .unwrap_or_else(|_| base.file_name().unwrap_or_default().to_string_lossy().into_owned());
        out.push((base.to_path_buf(), rel));
        return out;
    }
    if !base.is_dir() {
        return out;
    }
    let glob_is_star = glob_pat == "*";
    let glob_bytes = glob_pat.as_bytes();
    let mut stack: Vec<PathBuf> = vec![base.to_path_buf()];

    while let Some(dir) = stack.pop() {
        let Ok(rd) = fs::read_dir(&dir) else {
            continue;
        };
        let mut subdirs: Vec<(String, PathBuf)> = Vec::new();
        let mut files: Vec<(String, PathBuf)> = Vec::new();
        for entry in rd.flatten() {
            let fname_os = entry.file_name();
            let fname = fname_os.to_string_lossy().into_owned();
            let path = entry.path();
            let Ok(ft) = entry.file_type() else {
                continue;
            };
            if ft.is_dir() {
                if !is_skip_dir(&fname) {
                    subdirs.push((fname, path));
                }
            } else {
                files.push((fname, path));
            }
        }
        subdirs.sort_by(|a, b| a.0.cmp(&b.0));
        files.sort_by(|a, b| a.0.cmp(&b.0));

        for (fname, fp) in files {
            if glob_is_star && !is_text_ext(&fname) {
                continue;
            }
            let rel = match fp.strip_prefix(repo) {
                Ok(r) => r.to_string_lossy().replace('\\', "/"),
                Err(_) => fname.clone(),
            };
            if glob_is_star
                || fnmatch_match(glob_bytes, fname.as_bytes())
                || fnmatch_match(glob_bytes, rel.as_bytes())
            {
                out.push((fp, rel));
            }
        }
        for (_, dp) in subdirs.into_iter().rev() {
            stack.push(dp);
        }
    }
    out
}

#[inline]
fn contains_bytes(hay: &[u8], needle: &[u8], ignore_case: bool) -> Option<usize> {
    if needle.is_empty() {
        return Some(0);
    }
    if needle.len() > hay.len() {
        return None;
    }
    if !ignore_case {
        return find_subslice(hay, needle, 0);
    }
    let first_lo = needle[0].to_ascii_lowercase();
    let first_hi = needle[0].to_ascii_uppercase();
    let nlen = needle.len();
    let end = hay.len() - nlen;
    let mut i = 0usize;
    while i <= end {
        let b = hay[i];
        if (b == first_lo || b == first_hi) && hay[i..i + nlen].eq_ignore_ascii_case(needle) {
            return Some(i);
        }
        i += 1;
    }
    None
}

#[inline]
fn is_ascii_word_byte(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

fn contains_word_literal(
    hay: &[u8], needle: &[u8], ignore_case: bool, mut pos: usize, end: usize,
) -> (bool, bool) {
    if needle.is_empty() || needle.len() > hay.len() {
        return (false, false);
    }
    let nlen = needle.len();
    let mut saw_ambiguous_unicode = false;
    while pos < end && pos + nlen <= hay.len() {
        let Some(rel) = contains_bytes(&hay[pos..], needle, ignore_case) else {
            break;
        };
        let mstart = pos + rel;
        if mstart >= end {
            break;
        }
        let mend = mstart + nlen;
        let left_ok = if mstart == 0 {
            true
        } else if hay[mstart - 1] < 0x80 {
            !is_ascii_word_byte(hay[mstart - 1])
        } else {
            // Decode UTF-8 char immediately preceding mstart
            let mut s = mstart - 1;
            while s > 0 && (hay[s] & 0xC0) == 0x80 {
                s -= 1;
            }
            match std::str::from_utf8(&hay[s..mstart]).ok().and_then(|t| t.chars().next()) {
                Some(c) => !(c.is_alphanumeric() || c == '_'),
                None => { saw_ambiguous_unicode = true; false }
            }
        };
        let right_ok = if mend >= hay.len() {
            true
        } else if hay[mend] < 0x80 {
            !is_ascii_word_byte(hay[mend])
        } else {
            let e = next_utf8_char_end(hay, mend);
            match std::str::from_utf8(&hay[mend..e]).ok().and_then(|t| t.chars().next()) {
                Some(c) => !(c.is_alphanumeric() || c == '_'),
                None => { saw_ambiguous_unicode = true; false }
            }
        };
        if left_ok && right_ok {
            return (true, false);
        }
        pos = mstart + 1;
    }
    (false, saw_ambiguous_unicode)
}

#[inline]
fn starts_with_bytes(hay: &[u8], needle: &[u8], ignore_case: bool) -> bool {
    if needle.len() > hay.len() {
        return false;
    }
    if ignore_case {
        hay[..needle.len()].eq_ignore_ascii_case(needle)
    } else {
        &hay[..needle.len()] == needle
    }
}

fn iter_universal_lines(bytes: &[u8], mut cb: impl FnMut(usize, &[u8]) -> bool) {
    let n = bytes.len();
    let mut pos = 0usize;
    let mut lno = 0usize;
    while pos < n {
        lno += 1;
        let start = pos;
        while pos < n && bytes[pos] != b'\n' && bytes[pos] != b'\r' {
            pos += 1;
        }
        let line_end = pos;
        if pos < n {
            if bytes[pos] == b'\r' && pos + 1 < n && bytes[pos + 1] == b'\n' {
                pos += 2;
            } else {
                pos += 1;
            }
        }
        if !cb(lno, &bytes[start..line_end]) {
            break;
        }
    }
}

const HIT_TEXT_CHARS: usize = 220;

fn hit_whitespace(c: char) -> bool {
    c.is_whitespace() || matches!(c, '\x1c'..='\x1f')
}

fn format_hit_text(raw_line: &[u8]) -> String {
    String::from_utf8_lossy(raw_line)
        .trim_matches(hit_whitespace)
        .chars().take(HIT_TEXT_CHARS).collect()
}

fn json_escape_into(s: &str, out: &mut String) {
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => {
                use std::fmt::Write;
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out.push('"');
}

struct FileScanOutcome {
    rel: String,
    hits: Vec<(usize, String)>,
    needs_py_fallback: bool,
    is_candidate: bool,
}

const MODE_EXACT_LITERAL: u32 = 0;
const MODE_WORD_LITERAL: u32 = 1;
const MODE_ANCHORED_START: u32 = 2;
const MODE_PREFILTER_CANDIDATES: u32 = 3;
const MODE_WALK_ONLY: u32 = 4;
const FLAG_IGNORE_CASE: u32 = 0x10;
const FLAG_USE_BLOOM: u32 = 0x20;

#[cfg(unix)]
fn file_meta_stamp(meta: &fs::Metadata) -> (i64, i64, u64) {
    (meta.mtime(), meta.mtime_nsec(), meta.size())
}

#[cfg(not(unix))]
fn file_meta_stamp(meta: &fs::Metadata) -> (i64, i64, u64) {
    let dur = meta
        .modified()
        .ok()
        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
        .unwrap_or_default();
    (dur.as_secs() as i64, dur.subsec_nanos() as i64, meta.len())
}

const SCAN_INLINE_BYTES: u64 = 512 * 1024;
const SCAN_BLOCK_BYTES: usize = 64 * 1024;
const UTF8_CONTEXT: usize = 4;

struct ScanQuery<'a> {
    needles: &'a [&'a [u8]],
    longest: usize,
    mode: u32,
    ignore_case: bool,
}

impl ScanQuery<'_> {
    // Only starts in start..end belong to this window; hay also holds context.
    fn match_window(&self, hay: &[u8], start: usize, end: usize) -> (bool, bool) {
        match self.mode {
            MODE_EXACT_LITERAL => (
                self.needles.iter().any(|nd| {
                    contains_bytes(&hay[start..], nd, self.ignore_case)
                        .is_some_and(|pos| pos < end - start)
                }),
                false,
            ),
            MODE_WORD_LITERAL => {
                let mut ambiguous = false;
                for nd in self.needles {
                    let (hit, amb) = contains_word_literal(hay, nd, self.ignore_case, start, end);
                    if hit {
                        return (true, false);
                    }
                    ambiguous |= amb;
                }
                (false, ambiguous)
            }
            MODE_ANCHORED_START => (
                start == 0 && self.needles.iter().any(|nd| starts_with_bytes(hay, nd, self.ignore_case)),
                false,
            ),
            _ => (false, false),
        }
    }
}

#[derive(Default)]
struct HitPreview {
    text: String,
    chars: usize,
    trim_to: usize,
}

impl HitPreview {
    // Input ends at a lossy-UTF-8 boundary (or the true end of the line).
    fn push(&mut self, bytes: &[u8]) {
        if self.chars == HIT_TEXT_CHARS && self.trim_to == self.text.len() {
            return;
        }
        for chunk in bytes.utf8_chunks() {
            let chars = chunk.valid().chars().chain(
                (!chunk.invalid().is_empty()).then_some(char::REPLACEMENT_CHARACTER),
            );
            for c in chars {
                if self.chars == HIT_TEXT_CHARS && self.trim_to == self.text.len() {
                    return;
                }
                let blank = hit_whitespace(c);
                if self.chars == 0 && blank {
                    continue;
                }
                if self.chars < HIT_TEXT_CHARS {
                    self.text.push(c);
                    self.chars += 1;
                }
                if !blank {
                    self.trim_to = self.text.len();
                }
            }
        }
    }
}

#[derive(Default)]
struct StreamLine {
    window: Vec<u8>,
    next_start: usize,
    matched: bool,
    ambiguous: bool,
    preview: HitPreview,
}

impl StreamLine {
    fn check_to(&mut self, end: usize, query: &ScanQuery<'_>) {
        if !self.matched {
            let (hit, amb) = query.match_window(&self.window, self.next_start, end);
            self.matched = hit;
            self.ambiguous |= amb;
        }
    }

    fn append(&mut self, mut part: &[u8], query: &ScanQuery<'_>) {
        // One block and query-sized overlap, regardless of line/file length.
        let limit = SCAN_BLOCK_BYTES + query.longest + 2 * UTF8_CONTEXT + 3;
        while !part.is_empty() {
            if self.window.len() == limit {
                let end = limit - query.longest - UTF8_CONTEXT;
                self.check_to(end, query);
                let cut = end - UTF8_CONTEXT;
                // Don't split a lossy UTF-8 unit in the preview. A lead byte
                // which could consume window[cut] is no more than 3 bytes back.
                let cut = (cut - 3..=cut).rev()
                    .find(|&i| (self.window[i] & 0xc0) != 0x80)
                    .unwrap_or(cut);
                self.preview.push(&self.window[..cut]);
                self.window.copy_within(cut.., 0);
                self.window.truncate(limit - cut);
                self.next_start = end - cut;
            }
            let count = part.len().min(limit - self.window.len());
            self.window.extend_from_slice(&part[..count]);
            part = &part[count..];
        }
    }

    fn finish(&mut self, query: &ScanQuery<'_>) -> (Option<String>, bool) {
        self.check_to(self.window.len(), query);
        let hit = if !self.matched {
            None
        } else if self.next_start == 0 {
            Some(format_hit_text(&self.window))
        } else {
            self.preview.push(&self.window);
            self.preview.text.truncate(self.preview.trim_to);
            Some(std::mem::take(&mut self.preview.text))
        };
        let fallback = !self.matched && self.ambiguous;
        self.window.clear();
        self.next_start = 0;
        self.matched = false;
        self.ambiguous = false;
        self.preview = HitPreview::default();
        (hit, fallback)
    }
}

fn scan_file_stream(
    file: &mut File,
    query: &ScanQuery<'_>,
    use_bloom: bool,
    check_ascii: bool,
    max_file_hits: usize,
    outcome: &mut FileScanOutcome,
) -> io::Result<(u64, [u64; 128])> {
    let mut block = vec![0; SCAN_BLOCK_BYTES + 2];
    let mut carry = 0;
    let mut bloom = [0u64; 128];
    let mut size = 0u64;
    let mut line = StreamLine::default();
    let mut raw_overlap = Vec::new();
    let mut lineno = 0;
    let mut after_cr = false;
    loop {
        let n = match file.read(&mut block[2..]) {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => continue,
            other => other?,
        };
        if n == 0 {
            break;
        }
        size += n as u64;
        let mut bytes = &block[2..2 + n];
        if check_ascii && !is_pure_ascii(bytes) {
            outcome.needs_py_fallback = true;
            outcome.is_candidate = true;
        }
        if !outcome.needs_py_fallback && outcome.hits.len() < max_file_hits {
            if query.mode == MODE_PREFILTER_CANDIDATES {
                if !outcome.is_candidate {
                    // Prefilter searches raw file bytes, including line endings.
                    raw_overlap.extend_from_slice(bytes);
                    outcome.is_candidate = query.needles.iter().any(|nd| {
                        contains_bytes(&raw_overlap, nd, query.ignore_case).is_some()
                    });
                    let keep = raw_overlap.len().min(query.longest - 1);
                    let start = raw_overlap.len() - keep;
                    raw_overlap.copy_within(start.., 0);
                    raw_overlap.truncate(keep);
                }
            } else {
                if after_cr && bytes.starts_with(b"\n") {
                    bytes = &bytes[1..];
                }
                after_cr = false;
                while !bytes.is_empty() {
                    let end = bytes.iter().position(|&b| b == b'\r' || b == b'\n');
                    line.append(&bytes[..end.unwrap_or(bytes.len())], query);
                    let Some(end) = end else { break };
                    lineno += 1;
                    let (hit, fallback) = line.finish(query);
                    if let Some(text) = hit {
                        outcome.hits.push((lineno, text));
                    }
                    outcome.needs_py_fallback = fallback;
                    if fallback || outcome.hits.len() >= max_file_hits {
                        break;
                    }
                    let cr = bytes[end] == b'\r';
                    bytes = &bytes[end + 1..];
                    after_cr = cr && bytes.is_empty();
                    if cr && bytes.starts_with(b"\n") {
                        bytes = &bytes[1..];
                    }
                }
            }
        }
        if use_bloom {
            add_trigram_bloom(&mut bloom, &block[2 - carry..2 + n]);
            carry = (carry + n).min(2);
            block.copy_within(2 + n - carry..2 + n, 2 - carry);
        }
    }
    if !line.window.is_empty() && !outcome.needs_py_fallback && outcome.hits.len() < max_file_hits {
        let (hit, fallback) = line.finish(query);
        if let Some(text) = hit {
            outcome.hits.push((lineno + 1, text));
        }
        outcome.needs_py_fallback = fallback;
    }
    Ok((size, bloom))
}

fn scan_one_file(
    fp: &Path,
    rel: &str,
    needles: &[&[u8]],
    query_masks: &Option<Vec<[u64; 128]>>,
    mode: u32,
    ignore_case: bool,
    use_bloom: bool,
    has_unicode_case_sensitive_char: bool,
    max_file_hits: usize,
) -> FileScanOutcome {
    let mut outcome = FileScanOutcome {
        rel: rel.to_string(),
        hits: Vec::new(),
        needs_py_fallback: false,
        is_candidate: false,
    };

    let meta = match fs::metadata(fp) {
        Ok(m) => m,
        Err(_) => return outcome,
    };
    let (mtime_sec, mtime_nsec, fsize) = file_meta_stamp(&meta);
    let cache_key = fp.to_string_lossy();

    if use_bloom {
        if let Some(ref masks) = query_masks {
            let cached_bloom = bloom_cache()
                .read()
                .ok()
                .and_then(|g| g.get_if_fresh(&cache_key, mtime_sec, mtime_nsec, fsize));
            if let Some(file_bloom) = cached_bloom {
                let possible = masks.iter().any(|qm| bloom_contains_mask(&file_bloom, qm));
                if !possible {
                    BLOOM_SKIPS.fetch_add(1, Ordering::Relaxed);
                    return outcome;
                }
                BLOOM_HITS.fetch_add(1, Ordering::Relaxed);
            }
        }
    }

    let Ok(mut file) = File::open(fp) else { return outcome };
    let mut bytes = Vec::new();
    if fsize <= SCAN_INLINE_BYTES {
        bytes.reserve_exact(fsize as usize + 1);
        // The file may have grown since metadata(); keep even this fast path bounded.
        if (&mut file).take(SCAN_INLINE_BYTES + 1).read_to_end(&mut bytes).is_err() {
            return outcome;
        }
    }
    let query = ScanQuery {
        needles,
        longest: needles.iter().map(|nd| nd.len()).max().unwrap_or(1),
        mode,
        ignore_case,
    };
    let check_ascii = ignore_case && has_unicode_case_sensitive_char;
    if fsize > SCAN_INLINE_BYTES || bytes.len() as u64 > SCAN_INLINE_BYTES {
        if !bytes.is_empty() && file.rewind().is_err() {
            return outcome;
        }
        drop(bytes);
        let Ok((size, bloom)) = scan_file_stream(
            &mut file, &query, use_bloom, check_ascii, max_file_hits, &mut outcome,
        ) else {
            outcome.hits.clear();
            outcome.needs_py_fallback = false;
            outcome.is_candidate = false;
            return outcome;
        };
        if use_bloom && size == fsize
            && file.metadata().ok().as_ref().map(file_meta_stamp) == Some((mtime_sec, mtime_nsec, fsize))
        {
            if let Ok(mut g) = bloom_cache().write() {
                g.insert(cache_key.into_owned(), mtime_sec, mtime_nsec, fsize, bloom);
            }
        }
        return outcome;
    }

    if use_bloom && bytes.len() as u64 == fsize {
        let bloom = build_trigram_bloom(&bytes);
        if let Ok(mut g) = bloom_cache().write() {
            g.insert(cache_key.into_owned(), mtime_sec, mtime_nsec, fsize, bloom);
        }
    }

    if check_ascii && !is_pure_ascii(&bytes) {
        outcome.needs_py_fallback = true;
        outcome.is_candidate = true;
        return outcome;
    }

    let any_in_file = needles
        .iter()
        .any(|nd| contains_bytes(&bytes, nd, ignore_case).is_some());
    if !any_in_file {
        return outcome;
    }

    if mode == MODE_PREFILTER_CANDIDATES {
        outcome.is_candidate = true;
        return outcome;
    }

    iter_universal_lines(&bytes, |lno, line_bytes| {
        let (matched, fallback) = query.match_window(line_bytes, 0, line_bytes.len());
        if fallback {
            outcome.needs_py_fallback = true;
            return false;
        }
        if matched {
            outcome.hits.push((lno, format_hit_text(line_bytes)));
            if outcome.hits.len() >= max_file_hits {
                return false;
            }
        }
        true
    });

    outcome
}

#[no_mangle]
pub unsafe extern "C" fn chimera_xray_search_dir(
    repo_ptr: *const u8,
    repo_len: usize,
    base_ptr: *const u8,
    base_len: usize,
    glob_ptr: *const u8,
    glob_len: usize,
    needles_nul_ptr: *const u8,
    needles_nul_len: usize,
    mode_flags: u32,
    max_hits: usize,
    out_ptr_slot: *mut *mut u8,
    out_len_slot: *mut usize,
) -> i32 {
    if repo_ptr.is_null()
        || base_ptr.is_null()
        || out_ptr_slot.is_null()
        || out_len_slot.is_null()
    {
        return -1;
    }
    let repo_str = match std::str::from_utf8(std::slice::from_raw_parts(repo_ptr, repo_len)) {
        Ok(s) => s,
        Err(_) => return -1,
    };
    let base_str = match std::str::from_utf8(std::slice::from_raw_parts(base_ptr, base_len)) {
        Ok(s) => s,
        Err(_) => return -1,
    };
    let glob_str = if glob_ptr.is_null() || glob_len == 0 {
        "*"
    } else {
        match std::str::from_utf8(std::slice::from_raw_parts(glob_ptr, glob_len)) {
            Ok(s) => s,
            Err(_) => "*",
        }
    };

    let mode = mode_flags & 0x0F;
    let ignore_case = (mode_flags & FLAG_IGNORE_CASE) != 0;
    let use_bloom = (mode_flags & FLAG_USE_BLOOM) != 0;

    let scan_files = collect_sorted_scan_files(Path::new(repo_str), Path::new(base_str), glob_str);

    if mode == MODE_WALK_ONLY {
        let mut json = String::with_capacity(64 + scan_files.len() * 48);
        json.push_str("{\"mode\":\"walk\",\"total_files\":");
        json.push_str(&scan_files.len().to_string());
        json.push_str(",\"files\":[");
        for (idx, (_, rel)) in scan_files.iter().enumerate() {
            if idx > 0 {
                json.push(',');
            }
            json_escape_into(rel, &mut json);
        }
        json.push_str("]}");
        return export_rust_string(json, out_ptr_slot, out_len_slot);
    }

    let needles_raw = if needles_nul_ptr.is_null() || needles_nul_len == 0 {
        &[][..]
    } else {
        std::slice::from_raw_parts(needles_nul_ptr, needles_nul_len)
    };
    let needles: Vec<&[u8]> = needles_raw
        .split(|&b| b == 0)
        .filter(|s| !s.is_empty())
        .collect();
    if needles.is_empty() {
        return -2;
    }

    let all_bloom_eligible = needles
        .iter()
        .all(|nd| nd.len() >= 3 && is_pure_ascii(nd));
    let query_masks: Option<Vec<[u64; 128]>> = if use_bloom && all_bloom_eligible {
        Some(needles.iter().map(|nd| build_trigram_bloom(nd)).collect())
    } else {
        None
    };

    let has_unicode_case_sensitive_char = ignore_case
        && needles.iter().any(|nd| {
            nd.iter().any(|&b| {
                b >= 0x80 || matches!(b.to_ascii_lowercase(), b'k' | b's')
            })
        });

    let total_files = scan_files.len();
    let cap_hits = max_hits.max(1);

    if mode == MODE_PREFILTER_CANDIDATES {
        let outcomes: Vec<FileScanOutcome> = run_parallel_outcomes(
            &scan_files,
            &needles,
            &query_masks,
            mode,
            ignore_case,
            use_bloom,
            has_unicode_case_sensitive_char,
            cap_hits,
        );
        let mut json = String::with_capacity(128 + outcomes.len() * 24);
        json.push_str("{\"mode\":\"prefilter\",\"total_files\":");
        json.push_str(&total_files.to_string());
        json.push_str(",\"candidates\":[");
        let mut first = true;
        for (idx, oc) in outcomes.into_iter().enumerate() {
            if oc.is_candidate || oc.needs_py_fallback {
                if !first {
                    json.push(',');
                }
                first = false;
                json.push('[');
                json.push_str(&(idx + 1).to_string());
                json.push(',');
                json_escape_into(&oc.rel, &mut json);
                json.push(']');
            }
        }
        json.push_str("]}");
        return export_rust_string(json, out_ptr_slot, out_len_slot);
    }

    let mut final_hits: Vec<(String, usize, String)> = Vec::with_capacity(cap_hits.min(64));
    let mut fallback_files: Vec<(usize, String)> = Vec::new();
    let mut files_scanned = 0usize;
    let batch_sz = if total_files >= 128 { 128 } else { total_files.max(1) };

    let mut offset = 0usize;
    while offset < total_files && final_hits.len() < cap_hits {
        let end = (offset + batch_sz).min(total_files);
        let slice = &scan_files[offset..end];
        let outcomes = run_parallel_outcomes(
            slice,
            &needles,
            &query_masks,
            mode,
            ignore_case,
            use_bloom,
            has_unicode_case_sensitive_char,
            cap_hits - final_hits.len(),
        );
        for (local_i, oc) in outcomes.into_iter().enumerate() {
            let global_idx = offset + local_i + 1;
            files_scanned = global_idx;
            if oc.needs_py_fallback {
                fallback_files.push((global_idx, oc.rel));
                continue;
            }
            for (lno, txt) in oc.hits {
                final_hits.push((oc.rel.clone(), lno, txt));
                if final_hits.len() >= cap_hits {
                    break;
                }
            }
            if final_hits.len() >= cap_hits && fallback_files.is_empty() {
                break;
            }
        }
        offset = end;
    }

    let mut json = String::with_capacity(128 + final_hits.len() * 96);
    json.push_str("{\"mode\":\"exact\",\"files_scanned\":");
    json.push_str(&files_scanned.to_string());
    json.push_str(",\"total_files\":");
    json.push_str(&total_files.to_string());
    json.push_str(",\"hits\":[");
    for (idx, (rel, lno, txt)) in final_hits.iter().enumerate() {
        if idx > 0 {
            json.push(',');
        }
        json.push_str("{\"file\":");
        json_escape_into(rel, &mut json);
        json.push_str(",\"line\":");
        json.push_str(&lno.to_string());
        json.push_str(",\"text\":");
        json_escape_into(txt, &mut json);
        json.push('}');
    }
    json.push_str("],\"fallback_files\":[");
    for (idx, (fidx, rel)) in fallback_files.iter().enumerate() {
        if idx > 0 {
            json.push(',');
        }
        json.push('[');
        json.push_str(&fidx.to_string());
        json.push(',');
        json_escape_into(rel, &mut json);
        json.push(']');
    }
    json.push_str("]}");
    export_rust_string(json, out_ptr_slot, out_len_slot)
}

fn run_parallel_outcomes(
    files: &[(PathBuf, String)],
    needles: &[&[u8]],
    query_masks: &Option<Vec<[u64; 128]>>,
    mode: u32,
    ignore_case: bool,
    use_bloom: bool,
    has_unicode_case_sensitive_char: bool,
    max_file_hits: usize,
) -> Vec<FileScanOutcome> {
    let n = files.len();
    // Single-lock Bloom pre-pass: eliminates per-file RwLock contention & avoids spawning
    // OS threads altogether when warm Bloom skips 90%+ of files!
    let mut active_indices: Vec<usize> = Vec::with_capacity(n);
    let mut outcomes: Vec<Option<FileScanOutcome>> = (0..n).map(|_| None).collect();

    if use_bloom {
        if let Some(ref masks) = query_masks {
            let mut local_skips = 0u64;
            let mut local_hits = 0u64;
            if let Ok(guard) = bloom_cache().read() {
                for (idx, (fp, rel)) in files.iter().enumerate() {
                    let Ok(meta) = fs::metadata(fp) else {
                        outcomes[idx] = Some(FileScanOutcome {
                            rel: rel.clone(),
                            hits: Vec::new(),
                            needs_py_fallback: false,
                            is_candidate: false,
                        });
                        continue;
                    };
                    let (ms, mns, fsz) = file_meta_stamp(&meta);
                    let key = fp.to_string_lossy();
                    if let Some(file_bloom) = guard.get_if_fresh(&key, ms, mns, fsz) {
                        let possible = masks.iter().any(|qm| bloom_contains_mask(&file_bloom, qm));
                        if !possible {
                            local_skips += 1;
                            outcomes[idx] = Some(FileScanOutcome {
                                rel: rel.clone(),
                                hits: Vec::new(),
                                needs_py_fallback: false,
                                is_candidate: false,
                            });
                            continue;
                        }
                        local_hits += 1;
                    }
                    active_indices.push(idx);
                }
            } else {
                active_indices.extend(0..n);
            }
            if local_skips > 0 {
                BLOOM_SKIPS.fetch_add(local_skips, Ordering::Relaxed);
            }
            if local_hits > 0 {
                BLOOM_HITS.fetch_add(local_hits, Ordering::Relaxed);
            }
        } else {
            active_indices.extend(0..n);
        }
    } else {
        active_indices.extend(0..n);
    }

    let m = active_indices.len();
    if m == 0 {
        return outcomes.into_iter().map(|o| o.unwrap()).collect();
    }

    // Pass None for query_masks since Bloom pre-pass already ran under 1 read lock;
    // still pass use_bloom=true so uncached files populate the Bloom index.
    let no_masks_val: Option<Vec<[u64; 128]>> = None;
    let no_masks = &no_masks_val;
    if m < 16 {
        for idx in active_indices {
            let (ref fp, ref rel) = files[idx];
            outcomes[idx] = Some(scan_one_file(
                fp,
                rel,
                needles,
                no_masks,
                mode,
                ignore_case,
                use_bloom,
                has_unicode_case_sensitive_char,
                max_file_hits,
            ));
        }
    } else {
        let threads = std::thread::available_parallelism()
            .map(|t| t.get())
            .unwrap_or(2)
            .min(4)
            .min(m);
        let chunk_sz = (m + threads - 1) / threads;
        let mut parts: Vec<Vec<(usize, FileScanOutcome)>> = (0..threads).map(|_| Vec::new()).collect();
        std::thread::scope(|s| {
            for (chunk, slot) in active_indices.chunks(chunk_sz).zip(parts.iter_mut()) {
                s.spawn(move || {
                    let mut local = Vec::with_capacity(chunk.len());
                    for &idx in chunk {
                        let (ref fp, ref rel) = files[idx];
                        local.push((
                            idx,
                            scan_one_file(
                                fp,
                                rel,
                                needles,
                                no_masks,
                                mode,
                                ignore_case,
                                use_bloom,
                                has_unicode_case_sensitive_char,
                                max_file_hits,
                            ),
                        ));
                    }
                    *slot = local;
                });
            }
        });
        for p in parts {
            for (idx, oc) in p {
                outcomes[idx] = Some(oc);
            }
        }
    }
    outcomes.into_iter().map(|o| o.unwrap()).collect()
}

unsafe fn export_rust_string(
    s: String,
    out_ptr_slot: *mut *mut u8,
    out_len_slot: *mut usize,
) -> i32 {
    let boxed: Box<[u8]> = s.into_bytes().into_boxed_slice();
    let len = boxed.len();
    let raw = Box::into_raw(boxed) as *mut u8;
    *out_ptr_slot = raw;
    *out_len_slot = len;
    0
}

#[no_mangle]
pub unsafe extern "C" fn chimera_xray_free(ptr: *mut u8, len: usize) {
    if ptr.is_null() {
        return;
    }
    let slice = ptr::slice_from_raw_parts_mut(ptr, len);
    drop(Box::from_raw(slice));
}
