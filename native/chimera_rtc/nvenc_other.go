//go:build !windows

package main

import "fmt"

type nvencFrameInfoC struct {
	BytesWritten uint32
	Flags        uint32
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

type nativeNvencHandle struct{}

func nativeNvencProbe() (bool, int32, int32) { return false, 0, 0 }

func openNativeNvenc(monitorIdx, fps, bitrateKbps int, wireCodec string, drawCursor bool) (*nativeNvencHandle, error) {
	return nil, fmt.Errorf("native_nvenc_windows_only")
}

func (h *nativeNvencHandle) GrabEncode(timeoutMs int, outBuf []byte) (int, nvencFrameInfoC) {
	return -1, nvencFrameInfoC{}
}
func (h *nativeNvencHandle) ForceIDR() bool                 { return false }
func (h *nativeNvencHandle) SetBitrate(kbps int) bool       { return false }
func (h *nativeNvencHandle) InvalidateRef(ts uint64) bool   { return false }
func (h *nativeNvencHandle) Close()                         {}
