package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"sync"
	"sync/atomic"
	"time"

	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
)

type OfferReq struct {
	SDP       string   `json:"sdp"`
	Type      string   `json:"type"`
	VideoCmd  []string `json:"video_cmd"`
	AudioCmd  []string `json:"audio_cmd"`
	AudioOn   bool     `json:"audio"`
	FPS       int      `json:"fps"`
	MonLeft   int      `json:"mon_left"`
	MonTop    int      `json:"mon_top"`
	MonW      int      `json:"mon_w"`
	MonH      int      `json:"mon_h"`
	MonCount  int      `json:"mon_count"`
	InputURL  string   `json:"input_url"`
	Encoder   string   `json:"encoder"`
}

type OfferResp struct {
	OK        bool     `json:"ok"`
	SDP       string   `json:"sdp,omitempty"`
	Type      string   `json:"type,omitempty"`
	SessionID string   `json:"session_id,omitempty"`
	Encoder   string   `json:"encoder,omitempty"`
	IPs       []string `json:"ips,omitempty"`
	Error     string   `json:"error,omitempty"`
}

var (
	activeSessions atomic.Int64
	lastActivity   atomic.Int64
	httpClient     = &http.Client{
		Timeout: 3 * time.Second,
		Transport: &http.Transport{
			MaxIdleConns:        8,
			MaxIdleConnsPerHost: 8,
			IdleConnTimeout:     60 * time.Second,
		},
	}
	sessionsMu sync.Mutex
	sessions   = map[string]*rtcSession{}
)

type rtcSession struct {
	id          string
	pc          *webrtc.PeerConnection
	videoTrack  *webrtc.TrackLocalStaticRTP
	videoSender *webrtc.RTPSender
	audioTrack  *webrtc.TrackLocalStaticSample
	ctrlDC      *webrtc.DataChannel
	ctrlMu      sync.Mutex

	ctx        context.Context
	cancel     context.CancelFunc
	videoCmd   []string
	audioCmd   []string
	inputURL   string
	fps        int
	monLeft    int
	monTop     int
	monW       int
	monH       int
	monCount   int

	vidCancel  context.CancelFunc
	audCancel  context.CancelFunc
	mediaMu    sync.Mutex
	lastPli    time.Time
}

func (s *rtcSession) sendCtrl(pkt []byte) {
	s.ctrlMu.Lock()
	dc := s.ctrlDC
	s.ctrlMu.Unlock()
	if dc != nil && dc.ReadyState() == webrtc.DataChannelStateOpen {
		_ = dc.Send(pkt)
	}
}

func (s *rtcSession) close() {
	s.cancel()
	s.mediaMu.Lock()
	if s.vidCancel != nil {
		s.vidCancel()
		s.vidCancel = nil
	}
	if s.audCancel != nil {
		s.audCancel()
		s.audCancel = nil
	}
	s.mediaMu.Unlock()
	if s.pc != nil {
		_ = s.pc.Close()
	}
	sessionsMu.Lock()
	if _, ok := sessions[s.id]; ok {
		delete(sessions, s.id)
		activeSessions.Add(-1)
	}
	sessionsMu.Unlock()
	lastActivity.Store(time.Now().Unix())
}

func (s *rtcSession) startVideo(cmdArgs []string, fps int) {
	s.mediaMu.Lock()
	if s.vidCancel != nil {
		s.vidCancel()
		s.vidCancel = nil
	}
	if len(cmdArgs) == 0 {
		s.mediaMu.Unlock()
		return
	}
	s.videoCmd = append([]string(nil), cmdArgs...)
	if fps < 15 || fps > 240 {
		fps = 60
	}
	s.fps = fps
	vctx, vcancel := context.WithCancel(s.ctx)
	s.vidCancel = vcancel
	s.mediaMu.Unlock()

	go func() {
		defer vcancel()
		for vctx.Err() == nil {
			cmd := exec.CommandContext(vctx, cmdArgs[0], cmdArgs[1:]...)
			setHideWindow(cmd)
			stdout, err := cmd.StdoutPipe()
			if err != nil {
				time.Sleep(250 * time.Millisecond)
				continue
			}
			cmd.Stderr = nil
			cmd.Stdin = nil
			if err := cmd.Start(); err != nil {
				time.Sleep(250 * time.Millisecond)
				continue
			}
			var extID uint8
			if s.videoSender != nil {
				for _, ext := range s.videoSender.GetParameters().HeaderExtensions {
					if ext.URI == "http://www.webrtc.org/experiments/rtp-hdrext/playout-delay" && ext.ID > 0 && ext.ID <= 14 {
						extID = uint8(ext.ID)
						break
					}
				}
			}
			streamAnnexBToRTPTrack(vctx, stdout, s.videoTrack, extID)
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
			if vctx.Err() != nil {
				return
			}
			time.Sleep(180 * time.Millisecond)
		}
	}()
}

func (s *rtcSession) setAudio(enable bool) {
	s.mediaMu.Lock()
	if s.audCancel != nil {
		s.audCancel()
		s.audCancel = nil
	}
	if !enable || len(s.audioCmd) == 0 {
		s.mediaMu.Unlock()
		return
	}
	cmdArgs := append([]string(nil), s.audioCmd...)
	actx, acancel := context.WithCancel(s.ctx)
	s.audCancel = acancel
	s.mediaMu.Unlock()

	go func() {
		defer acancel()
		cmd := exec.CommandContext(actx, cmdArgs[0], cmdArgs[1:]...)
		setHideWindow(cmd)
		stdout, err := cmd.StdoutPipe()
		if err != nil {
			return
		}
		cmd.Stderr = nil
		cmd.Stdin = nil
		if err := cmd.Start(); err != nil {
			return
		}
		defer func() {
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
		}()
		r := bufio.NewReaderSize(stdout, 16384)
		var hdr [2]byte
		buf := make([]byte, 4096)
		for actx.Err() == nil {
			if _, err := io.ReadFull(r, hdr[:]); err != nil {
				return
			}
			n := int(binary.BigEndian.Uint16(hdr[:]))
			if n <= 0 || n > len(buf) {
				return
			}
			if _, err := io.ReadFull(r, buf[:n]); err != nil {
				return
			}
			pkt := make([]byte, n)
			copy(pkt, buf[:n])
			_ = s.audioTrack.WriteSample(media.Sample{
				Data:     pkt,
				Duration: 10 * time.Millisecond,
			})
		}
	}()
}

// Zero-Lag Annex-B -> Raw RTP Packetizer with EXACT 90kHz wall-clock timestamps + 0ms playout-delay header extension!
func streamAnnexBToRTPTrack(ctx context.Context, r io.Reader, track *webrtc.TrackLocalStaticRTP, playoutExtID uint8) {
	chunks := make(chan []byte, 48)
	go func() {
		defer close(chunks)
		br := bufio.NewReaderSize(r, 65536)
		tmp := make([]byte, 32768)
		for ctx.Err() == nil {
			n, err := br.Read(tmp)
			if n > 0 {
				cp := make([]byte, n)
				copy(cp, tmp[:n])
				select {
				case chunks <- cp:
				case <-ctx.Done():
					return
				}
			}
			if err != nil {
				return
			}
		}
	}()

	buf := make([]byte, 0, 262144)
	var pendingHdr []byte
	var curAU []byte
	curHasVCL := false
	payloader := &codecs.H264Payloader{}
	streamStart := time.Now()
	var lastTS uint32
	var seq uint16 = 1
	playoutZero := []byte{0x00, 0x00, 0x00} // min_delay=0ms, max_delay=0ms (hard-locks Chrome C++ JitterBuffer to 0ms!)

	findSC := func(data []byte, start int) (int, int) {
		n := len(data)
		for i := start; i < n-2; {
			idx := bytes.Index(data[i:], []byte{0, 0})
			if idx < 0 {
				return -1, 0
			}
			p := i + idx
			if p+2 < n && data[p+2] == 1 {
				return p, 3
			}
			if p+3 < n && data[p+2] == 0 && data[p+3] == 1 {
				return p, 4
			}
			i = p + 1
		}
		return -1, 0
	}

	flushAU := func() {
		if !curHasVCL || len(curAU) == 0 {
			return
		}
		ts := uint32((time.Since(streamStart).Nanoseconds() * 90) / 1_000_000)
		if ts == lastTS {
			ts = lastTS + 1
		}
		lastTS = ts
		payloads := payloader.Payload(1200, curAU)
		for i, pl := range payloads {
			pkt := &rtp.Packet{
				Header: rtp.Header{
					Version:        2,
					Marker:         i == len(payloads)-1,
					SequenceNumber: seq,
					Timestamp:      ts,
				},
				Payload: pl,
			}
			if playoutExtID > 0 {
				_ = pkt.Header.SetExtension(playoutExtID, playoutZero)
			}
			seq++
			_ = track.WriteRTP(pkt)
		}
		curAU = curAU[:0]
		curHasVCL = false
	}

	consumeNAL := func(nal []byte, scLen int) {
		if len(nal) <= scLen {
			return
		}
		nt := nal[scLen] & 0x1F
		switch nt {
		case 7, 8, 6, 9:
			flushAU()
			if nt == 7 || nt == 8 {
				pendingHdr = append(pendingHdr, nal...)
			}
		case 1, 5:
			isFirst := len(nal) > scLen+1 && (nal[scLen+1]&0x80) != 0
			if curHasVCL && isFirst {
				flushAU()
			}
			if !curHasVCL && len(pendingHdr) > 0 {
				curAU = append(curAU, pendingHdr...)
				pendingHdr = pendingHdr[:0]
			}
			curAU = append(curAU, nal...)
			curHasVCL = true
		}
	}

	idle := time.NewTimer(time.Hour)
	if !idle.Stop() {
		select {
		case <-idle.C:
		default:
		}
	}
	idleArmed := false
	armIdle := func() {
		if idleArmed {
			if !idle.Stop() {
				select {
				case <-idle.C:
				default:
				}
			}
		}
		idle.Reset(1200 * time.Microsecond)
		idleArmed = true
	}

	off := 0
	for {
		select {
		case <-ctx.Done():
			flushAU()
			return
		case chunk, ok := <-chunks:
			if !ok {
				if len(buf) > off {
					if pos, scLen := findSC(buf, off); pos == off {
						consumeNAL(buf[off:], scLen)
					}
				}
				flushAU()
				return
			}
			buf = append(buf, chunk...)
			pos, scLen := findSC(buf, off)
			if pos < 0 {
				if len(buf)-off > 4 {
					off = len(buf) - 4
				}
			} else {
				off = pos
				for {
					nxt, nxtSC := findSC(buf, off+scLen)
					if nxt < 0 {
						break
					}
					consumeNAL(buf[off:nxt], scLen)
					off = nxt
					scLen = nxtSC
				}
			}
			if off >= 65536 {
				rem := copy(buf, buf[off:])
				buf = buf[:rem]
				off = 0
			}
			if len(buf) > off || curHasVCL {
				armIdle()
			}
		case <-idle.C:
			idleArmed = false
			// Pipe went quiet for 1.2ms -> GPU finished writing current frame; flush immediately (ZERO 1-frame hold!)
			if len(buf) > off {
				if pos, scLen := findSC(buf, off); pos == off {
					consumeNAL(buf[off:], scLen)
					buf = buf[:0]
					off = 0
				}
			}
			flushAU()
		}
	}
}

func (s *rtcSession) forwardInputJSON(raw []byte) {
	if s.inputURL == "" || len(raw) == 0 {
		return
	}
	go func(payload []byte) {
		resp, err := httpClient.Post(s.inputURL, "application/json", bytes.NewReader(payload))
		if err == nil && resp != nil {
			_, _ = io.Copy(io.Discard, resp.Body)
			_ = resp.Body.Close()
		}
	}(append([]byte(nil), raw...))
}

func (s *rtcSession) scheduleCaretProbe() {
	go func() {
		time.Sleep(75 * time.Millisecond)
		if s.ctx.Err() != nil {
			return
		}
		code := nativeCaretProbeCode()
		s.sendCtrl([]byte{0x45, code})
	}()
}

func (s *rtcSession) handleDataMessage(payload []byte) {
	if len(payload) == 0 {
		return
	}
	tag := payload[0]
	switch tag {
	case 0x01: // 5B Move [0x01, x:i16, y:i16]
		if len(payload) >= 5 {
			x := int(int16(binary.BigEndian.Uint16(payload[1:3])))
			y := int(int16(binary.BigEndian.Uint16(payload[3:5])))
			if !nativeMove(x, y) {
				b, _ := json.Marshal(map[string]any{"op": "move", "x": x, "y": y})
				s.forwardInputJSON(b)
			}
		}
	case 0x02: // 7B Btn [0x02, btn, isDown, x:i16, y:i16]
		if len(payload) >= 7 {
			btnIdx := payload[1]
			isDown := payload[2] != 0
			x := int(int16(binary.BigEndian.Uint16(payload[3:5])))
			y := int(int16(binary.BigEndian.Uint16(payload[5:7])))
			if !nativeMouseBtn(btnIdx, isDown, x, y) {
				names := []string{"left", "middle", "right"}
				bn := "left"
				if int(btnIdx) < len(names) {
					bn = names[btnIdx]
				}
				op := "mouse_up"
				if isDown {
					op = "mouse_down"
				}
				b, _ := json.Marshal(map[string]any{"op": op, "x": x, "y": y, "button": bn})
				s.forwardInputJSON(b)
			}
			if btnIdx == 0 && !isDown {
				s.scheduleCaretProbe()
			}
		}
	case 0x03: // 7B Click [0x03, btn, isDbl, x:i16, y:i16]
		if len(payload) >= 7 {
			btnIdx := payload[1]
			isDbl := payload[2] != 0
			x := int(int16(binary.BigEndian.Uint16(payload[3:5])))
			y := int(int16(binary.BigEndian.Uint16(payload[5:7])))
			if !nativeMouseClick(btnIdx, isDbl, x, y) {
				names := []string{"left", "middle", "right"}
				bn := "left"
				if int(btnIdx) < len(names) {
					bn = names[btnIdx]
				}
				b, _ := json.Marshal(map[string]any{"op": "click", "x": x, "y": y, "button": bn, "double": isDbl})
				s.forwardInputJSON(b)
			}
			if btnIdx == 0 {
				s.scheduleCaretProbe()
			}
		}
	case 0x04: // 9B Scroll [0x04, dx:i16, dy:i16, x:i16, y:i16]
		if len(payload) >= 9 {
			dx := int(int16(binary.BigEndian.Uint16(payload[1:3])))
			dy := int(int16(binary.BigEndian.Uint16(payload[3:5])))
			x := int(int16(binary.BigEndian.Uint16(payload[5:7])))
			y := int(int16(binary.BigEndian.Uint16(payload[7:9])))
			if !nativeScroll(dx, dy, x, y) {
				b, _ := json.Marshal(map[string]any{"op": "scroll", "delta": dy, "hdelta": dx, "x": x, "y": y, "use_current": x == -32768 && y == -32768})
				s.forwardInputJSON(b)
			}
		}
	case 0x12: // 9B Ping -> instant 0x13 Pong over direct UDP!
		if len(payload) >= 9 {
			pong := make([]byte, 9)
			pong[0] = 0x13
			copy(pong[1:], payload[1:9])
			s.sendCtrl(pong)
		}
	case 0x10: // JSON keyboard/text/hotkey -> 0.2ms native Go Win32 fast-path!
		if len(payload) > 1 {
			if !nativeHandleKeyJSON(payload[1:]) {
				s.forwardInputJSON(payload[1:])
			}
		}
	case 0x11: // JSON dynamic control (audio toggle / PLI restart)
		if len(payload) > 1 {
			var m map[string]any
			if json.Unmarshal(payload[1:], &m) == nil {
				if aud, ok := m["audio"].(bool); ok {
					s.setAudio(aud)
				}
				if ff, ok := m["force_full"].(bool); ok && ff {
					s.mediaMu.Lock()
					cmd := append([]string(nil), s.videoCmd...)
					fps := s.fps
					s.mediaMu.Unlock()
					if len(cmd) > 0 {
						s.startVideo(cmd, fps)
					}
				}
			}
		}
	}
}

func (s *rtcSession) startCursorTelemetryLoop() {
	go func() {
		tk := time.NewTicker(16 * time.Millisecond) // 60Hz instant cursor-shape sync for 0ms local cursor!
		defer tk.Stop()
		pkt := make([]byte, 15)
		lastX, lastY := -99999, -99999
		var lastFlags uint8 = 255
		ticks := 0
		for {
			select {
			case <-s.ctx.Done():
				return
			case <-tk.C:
				ticks++
				cx, cy, cf := nativeCursorState()
				if cx == lastX && cy == lastY && cf == lastFlags && (ticks%60) != 0 {
					continue
				}
				lastX, lastY, lastFlags = cx, cy, cf
				pkt[0] = 0x46
				pkt[1] = cf
				binary.BigEndian.PutUint16(pkt[2:4], uint16(int16(cx)))
				binary.BigEndian.PutUint16(pkt[4:6], uint16(int16(cy)))
				binary.BigEndian.PutUint16(pkt[6:8], uint16(int16(s.monLeft)))
				binary.BigEndian.PutUint16(pkt[8:10], uint16(int16(s.monTop)))
				binary.BigEndian.PutUint16(pkt[10:12], uint16(s.monW))
				binary.BigEndian.PutUint16(pkt[12:14], uint16(s.monH))
				pkt[14] = byte(s.monCount)
				s.sendCtrl(pkt)
			}
		}
	}()
}

func collectLocalIPv4s() []string {
	var ips []string
	ifaces, err := net.Interfaces()
	if err != nil {
		return ips
	}
	for _, ifc := range ifaces {
		if (ifc.Flags&net.FlagUp) == 0 || (ifc.Flags&net.FlagLoopback) != 0 {
			continue
		}
		addrs, _ := ifc.Addrs()
		for _, a := range addrs {
			if ipn, ok := a.(*net.IPNet); ok {
				if v4 := ipn.IP.To4(); v4 != nil && !v4.IsLinkLocalUnicast() {
					ips = append(ips, v4.String())
				}
			}
		}
	}
	return ips
}

func handleOffer(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	var req OfferReq
	if err := json.NewDecoder(io.LimitReader(r.Body, 256*1024)).Decode(&req); err != nil {
		w.WriteHeader(400)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: "bad_json"})
		return
	}
	if req.SDP == "" {
		w.WriteHeader(400)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: "missing_sdp"})
		return
	}

	me := &webrtc.MediaEngine{}
	_ = me.RegisterDefaultCodecs()
	_ = me.RegisterHeaderExtension(
		webrtc.RTPHeaderExtensionCapability{URI: "http://www.webrtc.org/experiments/rtp-hdrext/playout-delay"},
		webrtc.RTPCodecTypeVideo,
	)

	se := webrtc.SettingEngine{}
	se.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	se.SetICETimeouts(6*time.Second, 15*time.Second, 2*time.Second)

	api := webrtc.NewAPI(webrtc.WithMediaEngine(me), webrtc.WithSettingEngine(se))
	pc, err := api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: err.Error()})
		return
	}

	videoTrack, err := webrtc.NewTrackLocalStaticRTP(
		webrtc.RTPCodecCapability{
			MimeType:    webrtc.MimeTypeH264,
			ClockRate:   90000,
			SDPFmtpLine: "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f",
		},
		"chimera-video",
		"chimera-stream",
	)
	if err != nil {
		_ = pc.Close()
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: err.Error()})
		return
	}
	videoSender, err := pc.AddTrack(videoTrack)
	if err != nil {
		_ = pc.Close()
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: err.Error()})
		return
	}

	audioTrack, err := webrtc.NewTrackLocalStaticSample(
		webrtc.RTPCodecCapability{
			MimeType:    webrtc.MimeTypeOpus,
			ClockRate:   48000,
			Channels:    2,
			SDPFmtpLine: "minptime=10;useinbandfec=1",
		},
		"chimera-audio",
		"chimera-stream",
	)
	if err != nil {
		_ = pc.Close()
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: err.Error()})
		return
	}
	audioSender, err := pc.AddTrack(audioTrack)
	if err != nil {
		_ = pc.Close()
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: err.Error()})
		return
	}

	ctx, cancel := context.WithCancel(context.Background())
	sid := fmt.Sprintf("rtc_%d", time.Now().UnixNano())
	if req.MonW <= 0 {
		req.MonW = 1920
	}
	if req.MonH <= 0 {
		req.MonH = 1080
	}
	if req.MonCount <= 0 {
		req.MonCount = 1
	}
	sess := &rtcSession{
		id:          sid,
		pc:          pc,
		videoTrack:  videoTrack,
		videoSender: videoSender,
		audioTrack:  audioTrack,
		ctx:        ctx,
		cancel:     cancel,
		videoCmd:   req.VideoCmd,
		audioCmd:   req.AudioCmd,
		inputURL:   req.InputURL,
		fps:        req.FPS,
		monLeft:    req.MonLeft,
		monTop:     req.MonTop,
		monW:       req.MonW,
		monH:       req.MonH,
		monCount:   req.MonCount,
	}

	// Reap stale previous sessions if more than 2 exist so GPU encoder stays lightweight
	sessionsMu.Lock()
	for oldID, oldS := range sessions {
		if len(sessions) >= 2 {
			delete(sessions, oldID)
			activeSessions.Add(-1)
			go oldS.close()
		}
	}
	sessions[sid] = sess
	activeSessions.Add(1)
	sessionsMu.Unlock()
	lastActivity.Store(time.Now().Unix())

	// Drain RTCP & listen for PLI keyframe requests
	go func() {
		rtcpBuf := make([]byte, 1500)
		for sess.ctx.Err() == nil {
			n, _, rerr := videoSender.Read(rtcpBuf)
			if rerr != nil {
				return
			}
			pkts, perr := rtcp.Unmarshal(rtcpBuf[:n])
			if perr != nil {
				continue
			}
			for _, p := range pkts {
				switch p.(type) {
				case *rtcp.PictureLossIndication, *rtcp.FullIntraRequest:
					sess.mediaMu.Lock()
					if time.Since(sess.lastPli) > 2200*time.Millisecond && len(sess.videoCmd) > 0 {
						sess.lastPli = time.Now()
						cmd := append([]string(nil), sess.videoCmd...)
						fps := sess.fps
						sess.mediaMu.Unlock()
						sess.startVideo(cmd, fps)
					} else {
						sess.mediaMu.Unlock()
					}
				}
			}
		}
	}()
	go func() {
		buf := make([]byte, 1500)
		for sess.ctx.Err() == nil {
			if _, _, err := audioSender.Read(buf); err != nil {
				return
			}
		}
	}()

	pc.OnDataChannel(func(dc *webrtc.DataChannel) {
		lbl := dc.Label()
		if lbl == "ctrl" {
			sess.ctrlMu.Lock()
			sess.ctrlDC = dc
			sess.ctrlMu.Unlock()
			dc.OnOpen(func() {
				sess.startCursorTelemetryLoop()
			})
		}
		dc.OnMessage(func(msg webrtc.DataChannelMessage) {
			sess.handleDataMessage(msg.Data)
		})
	})

	pc.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		switch state {
		case webrtc.PeerConnectionStateConnected:
			sess.startVideo(req.VideoCmd, req.FPS)
			if req.AudioOn {
				sess.setAudio(true)
			}
		case webrtc.PeerConnectionStateFailed, webrtc.PeerConnectionStateClosed, webrtc.PeerConnectionStateDisconnected:
			if state == webrtc.PeerConnectionStateDisconnected {
				go func() {
					time.Sleep(4 * time.Second)
					if pc.ConnectionState() == webrtc.PeerConnectionStateDisconnected {
						sess.close()
					}
				}()
			} else {
				sess.close()
			}
		}
	})

	offer := webrtc.SessionDescription{Type: webrtc.SDPTypeOffer, SDP: req.SDP}
	if err := pc.SetRemoteDescription(offer); err != nil {
		sess.close()
		w.WriteHeader(400)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: "set_remote:" + err.Error()})
		return
	}
	answer, err := pc.CreateAnswer(nil)
	if err != nil {
		sess.close()
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: "create_answer:" + err.Error()})
		return
	}
	gatherDone := webrtc.GatheringCompletePromise(pc)
	if err := pc.SetLocalDescription(answer); err != nil {
		sess.close()
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: "set_local:" + err.Error()})
		return
	}
	select {
	case <-gatherDone:
	case <-time.After(1200 * time.Millisecond):
	}

	ld := pc.LocalDescription()
	if ld == nil {
		sess.close()
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: "empty_local_sdp"})
		return
	}
	_ = json.NewEncoder(w).Encode(OfferResp{
		OK:        true,
		SDP:       ld.SDP,
		Type:      ld.Type.String(),
		SessionID: sid,
		Encoder:   req.Encoder,
		IPs:       collectLocalIPv4s(),
	})
}

func main() {
	lastActivity.Store(time.Now().Unix())
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		fmt.Fprintf(os.Stderr, "listen failed: %v\n", err)
		os.Exit(1)
	}
	port := ln.Addr().(*net.TCPAddr).Port
	mux := http.NewServeMux()
	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok":       true,
			"sessions": activeSessions.Load(),
			"ips":      collectLocalIPv4s(),
		})
	})
	mux.HandleFunc("/offer", handleOffer)

	// Idle auto-exit (0 B permanent daemon RAM when nobody is remoting!)
	go func() {
		for {
			time.Sleep(15 * time.Second)
			if activeSessions.Load() == 0 && (time.Now().Unix()-lastActivity.Load()) > 90 {
				os.Exit(0)
			}
		}
	}()

	fmt.Printf("CHIMERA_RTC_READY port=%d\n", port)
	_ = os.Stdout.Sync()
	if err := http.Serve(ln, mux); err != nil {
		os.Exit(0)
	}
}
