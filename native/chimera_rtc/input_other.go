//go:build !windows

package main

import "os/exec"

func setHideWindow(cmd *exec.Cmd) {}

func nativeMove(x, y int) bool { return false }

func nativeMouseBtn(btnIdx uint8, isDown bool, x, y int) bool { return false }

func nativeMouseClick(btnIdx uint8, isDbl bool, x, y int) bool { return false }

func nativeScroll(dx, dy, x, y int) bool { return false }

func nativeHandleKeyJSON(raw []byte) bool { return false }

func nativeCursorState() (int, int, uint8) { return 0, 0, 0 }

func nativeCaretProbeCode() byte { return 0x00 }
