//go:build windows

package main

import (
	"encoding/json"
	"testing"
)

func TestBuildUnicodeKeyInputsWithBackspaces(t *testing.T) {
	items := buildUnicodeKeyInputs(2, "ộn", false)
	// 2 backspaces (4 events) + 2 Vietnamese runes (4 events) = 8 events
	if len(items) != 8 {
		t.Fatalf("expected 8 Win32 key events, got %d", len(items))
	}
	for i := 0; i < 4; i++ {
		if items[i].WVk != 0x08 {
			t.Fatalf("event %d expected VK_BACK (0x08), got 0x%x", i, items[i].WVk)
		}
	}
	if items[0].DwFlags != 0 || items[1].DwFlags != 0x0002 {
		t.Fatalf("expected down/up flags for BS #1, got %d/%d", items[0].DwFlags, items[1].DwFlags)
	}
	// First Unicode rune 'ộ' = U+1ED9
	if items[4].WScan != 0x1ED9 || items[4].DwFlags != 0x0004 || items[5].DwFlags != 0x0006 {
		t.Fatalf("unexpected Unicode event for 'ộ': %+v / %+v", items[4], items[5])
	}

	// Pure backspace-only edit (e.g., iOS deleting last buffered char)
	bsOnly := buildUnicodeKeyInputs(1, "", false)
	if len(bsOnly) != 2 || bsOnly[0].WVk != 0x08 || bsOnly[1].WVk != 0x08 {
		t.Fatalf("expected 2 VK_BACK events for backspace-only edit, got %+v", bsOnly)
	}

	// Clamp guard > 64
	clamped := buildUnicodeKeyInputs(999, "", false)
	if len(clamped) != 128 {
		t.Fatalf("expected clamped 64 backspaces (128 events), got %d", len(clamped))
	}

	// Verify JSON unmarshalling includes backspaces
	var p keyPayloadJSON
	if err := json.Unmarshal([]byte(`{"op":"type_text","backspaces":2,"text":"ộn","press_enter":false}`), &p); err != nil {
		t.Fatalf("unmarshal failed: %v", err)
	}
	if p.Backspaces != 2 || p.Text != "ộn" {
		t.Fatalf("unexpected parsed payload: %+v", p)
	}
}
