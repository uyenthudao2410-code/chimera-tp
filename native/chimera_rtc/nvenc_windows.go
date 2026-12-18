//go:build windows

package main

import (
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"syscall"
	"unsafe"
)

type nvencConfigC struct {
	MonitorIdx  int32
	FPS         int32
	BitrateKbps int32
	Codec       int32 // 0=H.264 High, 1=HEVC Main, 2=H.264 High 4:4:4
	DrawCursor  int32
	Reserved    int32
}

type nvencFrameInfoC struct {
	BytesWritten uint32
	Flags        uint32 // bit0=key, bit1=dirty, bit2=idle_repeat, bit3=rpi, bit4=yuv444
	Timestamp    uint64
	MonLeft      int32
	MonTop       int32
	MonW         int32
	MonH         int32
	DirtyX       int32
	DirtyY       int32
	DirtyW       int32
	DirtyH       int32
	DirtyCount   uint32
	EncodeUs     uint32
}

type nativeNvencLib struct {
	once          sync.Once
	ok            bool
	dllPath       string
	probeProc     *syscall.Proc
	openProc      *syscall.Proc
	grabProc      *syscall.Proc
	forceIdrProc  *syscall.Proc
	setBrProc     *syscall.Proc
	invRefProc    *syscall.Proc
	closeProc     *syscall.Proc
}

var gNvencLib nativeNvencLib

func (l *nativeNvencLib) init() bool {
	l.once.Do(func() {
		var cands []string
		if exe, err := os.Executable(); err == nil {
			dir := filepath.Dir(exe)
			cands = append(cands,
				filepath.Join(dir, "chimera_nvenc.dll"),
				filepath.Join(dir, "..", "..", "chimera_tp", "_bin", "chimera_nvenc.dll"),
			)
		}
		if localApp := os.Getenv("LOCALAPPDATA"); localApp != "" {
			cands = append(cands, filepath.Join(localApp, "chimera", "bin", "chimera_nvenc.dll"))
		}
		cands = append(cands, "chimera_nvenc.dll")

		for _, p := range cands {
			if p != "chimera_nvenc.dll" {
				if _, err := os.Stat(p); err != nil {
					continue
				}
			}
			dll, err := syscall.LoadDLL(p)
			if err != nil {
				continue
			}
			probe, e1 := dll.FindProc("chimera_nvenc_probe")
			open, e2 := dll.FindProc("chimera_nvenc_open")
			grab, e3 := dll.FindProc("chimera_nvenc_grab_encode")
			forceIdr, e4 := dll.FindProc("chimera_nvenc_force_idr")
			setBr, e5 := dll.FindProc("chimera_nvenc_set_bitrate")
			invRef, e6 := dll.FindProc("chimera_nvenc_invalidate_ref")
			closeFn, e7 := dll.FindProc("chimera_nvenc_close")
			if e1 == nil && e2 == nil && e3 == nil && e4 == nil && e5 == nil && e6 == nil && e7 == nil {
				l.dllPath = p
				l.probeProc = probe
				l.openProc = open
				l.grabProc = grab
				l.forceIdrProc = forceIdr
				l.setBrProc = setBr
				l.invRefProc = invRef
				l.closeProc = closeFn
				l.ok = true
				return
			}
			_ = dll.Release()
		}
	})
	return l.ok
}

func nativeNvencProbe() (ok bool, apiVer int32, capsMask int32) {
	if !gNvencLib.init() {
		return false, 0, 0
	}
	r, _, _ := gNvencLib.probeProc.Call(
		uintptr(unsafe.Pointer(&apiVer)),
		uintptr(unsafe.Pointer(&capsMask)),
	)
	return int32(r) == 0, apiVer, capsMask
}

type nativeNvencHandle struct {
	mu     sync.Mutex
	ptr    uintptr
	closed bool
}

func openNativeNvenc(monitorIdx, fps, bitrateKbps int, wireCodec string, drawCursor bool) (*nativeNvencHandle, error) {
	if !gNvencLib.init() {
		return nil, fmt.Errorf("chimera_nvenc_dll_unavailable")
	}
	var cMode int32 = 0
	if wireCodec == "hevc" || wireCodec == "h265" {
		cMode = 1
	} else if wireCodec == "h264_444" {
		cMode = 2
	}
	var dc int32 = 0
	if drawCursor {
		dc = 1
	}
	cfg := nvencConfigC{
		MonitorIdx:  int32(monitorIdx),
		FPS:         int32(fps),
		BitrateKbps: int32(bitrateKbps),
		Codec:       cMode,
		DrawCursor:  dc,
	}
	errBuf := make([]byte, 256)
	ptr, _, _ := gNvencLib.openProc.Call(
		uintptr(unsafe.Pointer(&cfg)),
		uintptr(unsafe.Pointer(&errBuf[0])),
		uintptr(len(errBuf)),
	)
	if ptr == 0 {
		msg := "open_failed"
		for i, b := range errBuf {
			if b == 0 {
				if i > 0 {
					msg = string(errBuf[:i])
				}
				break
			}
		}
		return nil, fmt.Errorf("%s", msg)
	}
	return &nativeNvencHandle{ptr: ptr}, nil
}

func (h *nativeNvencHandle) GrabEncode(timeoutMs int, outBuf []byte) (int, nvencFrameInfoC) {
	var info nvencFrameInfoC
	if h == nil || h.ptr == 0 || len(outBuf) == 0 {
		return -1, info
	}
	r, _, _ := gNvencLib.grabProc.Call(
		h.ptr,
		uintptr(int32(timeoutMs)),
		uintptr(unsafe.Pointer(&outBuf[0])),
		uintptr(uint32(len(outBuf))),
		uintptr(unsafe.Pointer(&info)),
	)
	return int(int32(r)), info
}

func (h *nativeNvencHandle) ForceIDR() bool {
	if h == nil || h.ptr == 0 {
		return false
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.closed || h.ptr == 0 {
		return false
	}
	r, _, _ := gNvencLib.forceIdrProc.Call(h.ptr)
	return int32(r) == 0
}

func (h *nativeNvencHandle) SetBitrate(kbps int) bool {
	if h == nil || h.ptr == 0 {
		return false
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.closed || h.ptr == 0 {
		return false
	}
	r, _, _ := gNvencLib.setBrProc.Call(h.ptr, uintptr(int32(kbps)))
	return int32(r) == 0
}

func (h *nativeNvencHandle) InvalidateRef(ts uint64) bool {
	if h == nil || h.ptr == 0 {
		return false
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.closed || h.ptr == 0 {
		return false
	}
	r, _, _ := gNvencLib.invRefProc.Call(h.ptr, uintptr(ts))
	return int32(r) == 0
}

func (h *nativeNvencHandle) Close() {
	if h == nil {
		return
	}
	h.mu.Lock()
	defer h.mu.Unlock()
	if h.closed || h.ptr == 0 {
		return
	}
	h.closed = true
	_, _, _ = gNvencLib.closeProc.Call(h.ptr)
	h.ptr = 0
}
