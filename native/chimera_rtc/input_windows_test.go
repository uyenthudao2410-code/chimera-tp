//go:build windows

package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"
	"time"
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

func TestUipiPrivilegeInitAndOrderedForwarder(t *testing.T) {
	if selfPrivRID == 0 {
		t.Fatalf("expected non-zero selfPrivRID after initSelfPrivilege")
	}
	if isHwndBlockedByUIPI(0) {
		t.Fatalf("null HWND must never report UIPI blocked")
	}

	var mu sync.Mutex
	var got []string
	done := make(chan struct{})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		b, _ := io.ReadAll(r.Body)
		mu.Lock()
		got = append(got, string(b))
		n := len(got)
		mu.Unlock()
		w.WriteHeader(http.StatusOK)
		if n == 3 {
			close(done)
		}
	}))
	defer srv.Close()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	s := &rtcSession{
		ctx:      ctx,
		cancel:   cancel,
		inputURL: srv.URL,
		inputCh:  make(chan []byte, 16),
	}
	s.startInputForwarder()
	s.forwardInputJSON([]byte(`{"op":"mouse_down","x":10,"y":20}`), false)
	s.forwardInputJSON([]byte(`{"op":"move","x":30,"y":40}`), true)
	s.forwardInputJSON([]byte(`{"op":"mouse_up","x":30,"y":40}`), false)

	select {
	case <-done:
	case <-time.After(3 * time.Second):
		t.Fatalf("timed out waiting for ordered forwarded inputs, got=%v", got)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(got) != 3 ||
		got[0] != `{"op":"mouse_down","x":10,"y":20}` ||
		got[1] != `{"op":"move","x":30,"y":40}` ||
		got[2] != `{"op":"mouse_up","x":30,"y":40}` {
		t.Fatalf("out-of-order forwarded inputs: %v", got)
	}
}
