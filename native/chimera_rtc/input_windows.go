//go:build windows

package main

import (
	"encoding/json"
	"os/exec"
	"strings"
	"syscall"
	"unicode/utf16"
	"unsafe"
)

var (
	user32               = syscall.NewLazyDLL("user32.dll")
	procSetCursorPos     = user32.NewProc("SetCursorPos")
	procGetCursorPos     = user32.NewProc("GetCursorPos")
	procGetCursorInfo    = user32.NewProc("GetCursorInfo")
	procLoadCursorW      = user32.NewProc("LoadCursorW")
	procGetGUIThreadInfo = user32.NewProc("GetGUIThreadInfo")
	procSendInput        = user32.NewProc("SendInput")
	procGetSystemMetrics = user32.NewProc("GetSystemMetrics")
)

type winPoint struct{ X, Y int32 }
type winRect struct{ Left, Top, Right, Bottom int32 }
type winCursorInfo struct {
	CbSize      uint32
	Flags       uint32
	HCursor     uintptr
	PtScreenPos winPoint
}
type winGUIThreadInfo struct {
	CbSize        uint32
	Flags         uint32
	HwndActive    uintptr
	HwndFocus     uintptr
	HwndCapture   uintptr
	HwndMenuOwner uintptr
	HwndMoveSize  uintptr
	HwndCaret     uintptr
	RcCaret       winRect
}

// Win32 INPUT struct (MOUSEINPUT) on 64-bit Windows (40 bytes exact)
type winMouseInput struct {
	Type        uint32
	_pad        uint32
	Dx          int32
	Dy          int32
	MouseData   uint32
	DwFlags     uint32
	Time        uint32
	_pad2       uint32
	DwExtraInfo uintptr
}

// Win32 INPUT struct (KEYBDINPUT) on 64-bit Windows (40 bytes exact)
type winKeyInput struct {
	Type        uint32
	_pad        uint32
	WVk         uint16
	WScan       uint16
	DwFlags     uint32
	Time        uint32
	_pad2       uint32
	DwExtraInfo uintptr
	_padUnion   [8]byte
}

var (
	idcIBeam     uintptr
	idcHand      uintptr
	idcResizeMap map[uintptr]bool
	vkMap        map[string]uint16
	vkExtended   map[uint16]bool
)

func init() {
	idcIBeam, _, _ = procLoadCursorW.Call(0, 32513)
	idcHand, _, _ = procLoadCursorW.Call(0, 32649)
	idcResizeMap = map[uintptr]bool{}
	for _, id := range []uintptr{32642, 32643, 32644, 32645, 32646, 32514, 32650} {
		h, _, _ := procLoadCursorW.Call(0, id)
		if h != 0 {
			idcResizeMap[h] = true
		}
	}
	vkMap = map[string]uint16{
		"enter": 0x0D, "return": 0x0D,
		"esc": 0x1B, "escape": 0x1B,
		"tab": 0x09,
		"space": 0x20, " ": 0x20,
		"backspace": 0x08, "bs": 0x08,
		"shift": 0x10, "lshift": 0xA0, "rshift": 0xA1,
		"ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3,
		"alt": 0x12, "menu": 0x12, "lalt": 0xA4, "ralt": 0xA5,
		"win": 0x5B, "lwin": 0x5B, "meta": 0x5B, "rwin": 0x5C,
		"capslock": 0x14, "numlock": 0x90, "scrolllock": 0x91,
		"pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
		"end": 0x23, "home": 0x24,
		"left": 0x25, "arrowleft": 0x25,
		"up": 0x26, "arrowup": 0x26,
		"right": 0x27, "arrowright": 0x27,
		"down": 0x28, "arrowdown": 0x28,
		"printscreen": 0x2C, "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
		"-": 0xBD, "_": 0xBD, "minus": 0xBD,
		"=": 0xBB, "+": 0xBB, "equal": 0xBB,
		"[": 0xDB, "{": 0xDB, "bracketleft": 0xDB,
		"]": 0xDD, "}": 0xDD, "bracketright": 0xDD,
		"\\": 0xDC, "|": 0xDC, "backslash": 0xDC,
		";": 0xBA, ":": 0xBA, "semicolon": 0xBA,
		"'": 0xDE, "\"": 0xDE, "quote": 0xDE,
		",": 0xBC, "<": 0xBC, "comma": 0xBC,
		".": 0xBE, ">": 0xBE, "period": 0xBE,
		"/": 0xBF, "?": 0xBF, "slash": 0xBF,
		"`": 0xC0, "~": 0xC0, "backquote": 0xC0,
	}
	for c := byte('0'); c <= '9'; c++ {
		vkMap[string(c)] = uint16(c)
		vkMap["digit"+string(c)] = uint16(c)
	}
	for c := byte('a'); c <= 'z'; c++ {
		vk := uint16(c - 'a' + 'A')
		vkMap[string(c)] = vk
		vkMap["key"+string(c)] = vk
	}
	for i := 1; i <= 12; i++ {
		vkMap[strings.ToLower("f"+itoaSimple(i))] = uint16(0x6F + i)
	}
	vkExtended = map[uint16]bool{
		0x21: true, 0x22: true, 0x23: true, 0x24: true,
		0x25: true, 0x26: true, 0x27: true, 0x28: true,
		0x2D: true, 0x2E: true, 0x5B: true, 0x5C: true,
		0xA3: true, 0xA5: true,
	}
}

func itoaSimple(n int) string {
	if n == 0 {
		return "0"
	}
	var b [12]byte
	i := len(b)
	for n > 0 {
		i--
		b[i] = byte('0' + n%10)
		n /= 10
	}
	return string(b[i:])
}

func setHideWindow(cmd *exec.Cmd) {
	// CREATE_NO_WINDOW (0x08000000) | ABOVE_NORMAL_PRIORITY_CLASS (0x00008000)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: 0x08008000}
}

func nativeMove(x, y int) bool {
	procSetCursorPos.Call(uintptr(int32(x)), uintptr(int32(y)))
	return true
}

func sendMouseFlags(flags uint32, mouseData uint32) {
	inp := winMouseInput{
		Type:      0, // INPUT_MOUSE
		MouseData: mouseData,
		DwFlags:   flags,
	}
	procSendInput.Call(1, uintptr(unsafe.Pointer(&inp)), unsafe.Sizeof(inp))
}

func sendKeyInputs(items []winKeyInput) {
	if len(items) == 0 {
		return
	}
	procSendInput.Call(
		uintptr(len(items)),
		uintptr(unsafe.Pointer(&items[0])),
		unsafe.Sizeof(items[0]),
	)
}

func makeVkInput(vk uint16, isUp bool) winKeyInput {
	var flags uint32
	if vkExtended[vk] {
		flags |= 0x0001 // KEYEVENTF_EXTENDEDKEY
	}
	if isUp {
		flags |= 0x0002 // KEYEVENTF_KEYUP
	}
	return winKeyInput{
		Type:    1, // INPUT_KEYBOARD
		WVk:     vk,
		DwFlags: flags,
	}
}

func resolveVK(name string) (uint16, bool) {
	k := strings.ToLower(strings.TrimSpace(name))
	if k == "" && name == " " {
		return 0x20, true
	}
	vk, ok := vkMap[k]
	return vk, ok
}

func buildUnicodeKeyInputs(backspaces int, text string, pressEnter bool) []winKeyInput {
	if backspaces < 0 {
		backspaces = 0
	} else if backspaces > 64 {
		backspaces = 64
	}
	u16 := utf16.Encode([]rune(text))
	items := make([]winKeyInput, 0, backspaces*2+len(u16)*2+2)
	for i := 0; i < backspaces; i++ {
		items = append(items, makeVkInput(0x08, false), makeVkInput(0x08, true))
	}
	for _, code := range u16 {
		if code == '\r' {
			continue
		}
		if code == '\n' {
			items = append(items, makeVkInput(0x0D, false), makeVkInput(0x0D, true))
			continue
		}
		if code == '\t' {
			items = append(items, makeVkInput(0x09, false), makeVkInput(0x09, true))
			continue
		}
		items = append(items,
			winKeyInput{Type: 1, WScan: code, DwFlags: 0x0004},          // KEYEVENTF_UNICODE down
			winKeyInput{Type: 1, WScan: code, DwFlags: 0x0004 | 0x0002}, // KEYEVENTF_UNICODE up
		)
	}
	if pressEnter {
		items = append(items, makeVkInput(0x0D, false), makeVkInput(0x0D, true))
	}
	return items
}

func nativeTypeUnicode(backspaces int, text string, pressEnter bool) bool {
	if backspaces <= 0 && text == "" && !pressEnter {
		return true
	}
	items := buildUnicodeKeyInputs(backspaces, text, pressEnter)
	// Batch in chunks of 64 events so Win32 SendInput never truncates long strings
	for i := 0; i < len(items); i += 64 {
		end := i + 64
		if end > len(items) {
			end = len(items)
		}
		sendKeyInputs(items[i:end])
	}
	return true
}

type keyPayloadJSON struct {
	Op         string   `json:"op"`
	Key        string   `json:"key"`
	Keys       []string `json:"keys"`
	Text       string   `json:"text"`
	PressEnter bool     `json:"press_enter"`
	Backspaces int      `json:"backspaces"`
}

// Native 0.2ms Go Win32 keyboard fast-path (bypasses Python + localhost HTTP completely!)
func nativeHandleKeyJSON(raw []byte) bool {
	var p keyPayloadJSON
	if err := json.Unmarshal(raw, &p); err != nil {
		return false
	}
	switch strings.ToLower(strings.TrimSpace(p.Op)) {
	case "key_down":
		vk, ok := resolveVK(p.Key)
		if !ok {
			return false
		}
		sendKeyInputs([]winKeyInput{makeVkInput(vk, false)})
		return true
	case "key_up":
		vk, ok := resolveVK(p.Key)
		if !ok {
			return false
		}
		sendKeyInputs([]winKeyInput{makeVkInput(vk, true)})
		return true
	case "key":
		vk, ok := resolveVK(p.Key)
		if !ok {
			return false
		}
		sendKeyInputs([]winKeyInput{makeVkInput(vk, false), makeVkInput(vk, true)})
		return true
	case "hotkey":
		if len(p.Keys) == 0 {
			return true
		}
		vks := make([]uint16, 0, len(p.Keys))
		for _, kn := range p.Keys {
			vk, ok := resolveVK(kn)
			if !ok {
				return false
			}
			vks = append(vks, vk)
		}
		items := make([]winKeyInput, 0, len(vks)*2)
		for _, vk := range vks {
			items = append(items, makeVkInput(vk, false))
		}
		for i := len(vks) - 1; i >= 0; i-- {
			items = append(items, makeVkInput(vks[i], true))
		}
		sendKeyInputs(items)
		return true
	case "type_text", "text":
		return nativeTypeUnicode(p.Backspaces, p.Text, p.PressEnter)
	default:
		return false
	}
}

func nativeMouseBtn(btnIdx uint8, isDown bool, x, y int) bool {
	if x != -32768 || y != -32768 {
		procSetCursorPos.Call(uintptr(int32(x)), uintptr(int32(y)))
	}
	var flag uint32
	switch btnIdx {
	case 0: // left
		if isDown {
			flag = 0x0002
		} else {
			flag = 0x0004
		}
	case 1: // middle
		if isDown {
			flag = 0x0020
		} else {
			flag = 0x0040
		}
	case 2: // right
		if isDown {
			flag = 0x0008
		} else {
			flag = 0x0010
		}
	default:
		return false
	}
	sendMouseFlags(flag, 0)
	return true
}

func nativeMouseClick(btnIdx uint8, isDbl bool, x, y int) bool {
	if x != -32768 || y != -32768 {
		procSetCursorPos.Call(uintptr(int32(x)), uintptr(int32(y)))
	}
	n := 1
	if isDbl {
		n = 2
	}
	for i := 0; i < n; i++ {
		nativeMouseBtn(btnIdx, true, -32768, -32768)
		nativeMouseBtn(btnIdx, false, -32768, -32768)
	}
	return true
}

func nativeScroll(dx, dy, x, y int) bool {
	if x != -32768 || y != -32768 {
		procSetCursorPos.Call(uintptr(int32(x)), uintptr(int32(y)))
	}
	if dy != 0 {
		sendMouseFlags(0x0800, uint32(int32(dy))) // MOUSEEVENTF_WHEEL
	}
	if dx != 0 {
		sendMouseFlags(0x1000, uint32(int32(dx))) // MOUSEEVENTF_HWHEEL
	}
	return true
}

func nativeCursorState() (x int, y int, flags uint8) {
	var pt winPoint
	r, _, _ := procGetCursorPos.Call(uintptr(unsafe.Pointer(&pt)))
	if r != 0 {
		x, y = int(pt.X), int(pt.Y)
	}
	var ci winCursorInfo
	ci.CbSize = uint32(unsafe.Sizeof(ci))
	r2, _, _ := procGetCursorInfo.Call(uintptr(unsafe.Pointer(&ci)))
	if r2 != 0 && ci.HCursor != 0 {
		if idcIBeam != 0 && ci.HCursor == idcIBeam {
			flags = 0x02
		} else if idcHand != 0 && ci.HCursor == idcHand {
			flags = 0x04
		} else if idcResizeMap[ci.HCursor] {
			flags = 0x08
		}
	}
	return x, y, flags
}

func nativeCaretProbeCode() byte {
	var gti winGUIThreadInfo
	gti.CbSize = uint32(unsafe.Sizeof(gti))
	r, _, _ := procGetGUIThreadInfo.Call(0, uintptr(unsafe.Pointer(&gti)))
	if r != 0 {
		if gti.HwndCaret != 0 || (gti.RcCaret.Right > gti.RcCaret.Left && gti.RcCaret.Bottom > gti.RcCaret.Top) {
			return 0x02
		}
	}
	_, _, cf := nativeCursorState()
	if (cf & 0x02) != 0 {
		return 0x01
	}
	return 0x00
}
