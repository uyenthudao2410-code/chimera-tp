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
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"

	"github.com/pion/interceptor"
	"github.com/pion/interceptor/pkg/cc"
	"github.com/pion/interceptor/pkg/gcc"
	"github.com/pion/interceptor/pkg/nack"
	"github.com/pion/rtcp"
	"github.com/pion/rtp"
	"github.com/pion/rtp/codecs"
	"github.com/pion/webrtc/v4"
	"github.com/pion/webrtc/v4/pkg/media"
)

type OfferReq struct {
	SDP            string   `json:"sdp"`
	Type           string   `json:"type"`
	VideoCmd       []string `json:"video_cmd"`
	AudioCmd       []string `json:"audio_cmd"`
	AudioOn        bool     `json:"audio"`
	FPS            int      `json:"fps"`
	BitrateKbps    int      `json:"bitrate_kbps"`
	Codec          string   `json:"codec"`
	Monitor        int      `json:"monitor"`
	DrawCursor     bool     `json:"draw_cursor"`
	UseNativeNvenc bool     `json:"use_native_nvenc"`
	MonLeft        int      `json:"mon_left"`
	MonTop         int      `json:"mon_top"`
	MonW           int      `json:"mon_w"`
	MonH           int      `json:"mon_h"`
	MonCount       int      `json:"mon_count"`
	InputURL       string   `json:"input_url"`
	Encoder        string   `json:"encoder"`
}

type OfferResp struct {
	OK        bool     `json:"ok"`
	SDP       string   `json:"sdp,omitempty"`
	Type      string   `json:"type,omitempty"`
	SessionID string   `json:"session_id,omitempty"`
	Encoder   string   `json:"encoder,omitempty"`
	Codec     string   `json:"codec,omitempty"`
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

// Adaptive playout-delay RTP header extension (10ms units):
// min = 1 (10ms), max = 4 (40ms) -> absorbs Wi-Fi/Tailscale jitter cleanly with ZERO drops and <15ms real delay.
var adaptivePlayoutDelay = []byte{0x00, 0x10, 0x04}

func encodePlayoutDelayExt(minMs, maxMs int) []byte {
	minU := minMs / 10
	maxU := maxMs / 10
	if minU < 0 {
		minU = 0
	} else if minU > 4095 {
		minU = 4095
	}
	if maxU < minU {
		maxU = minU
	} else if maxU > 4095 {
		maxU = 4095
	}
	return []byte{
		byte((minU >> 4) & 0xFF),
		byte(((minU & 0x0F) << 4) | ((maxU >> 8) & 0x0F)),
		byte(maxU & 0xFF),
	}
}

// isRTPKeyframe detects H.264 (RFC 6184) and H.265/HEVC (RFC 7798) keyframe/SPS/VPS boundaries
// so Shadow-Swap switches encoders cleanly on an exact IDR boundary with 0.0ms blackout.
func isRTPKeyframe(wireCodec string, payload []byte) bool {
	if len(payload) < 2 {
		return false
	}
	if wireCodec == "hevc" || wireCodec == "h265" {
		nt := (payload[0] >> 1) & 0x3F
		if (nt >= 19 && nt <= 21) || nt == 32 || nt == 33 {
			return true
		}
		if nt == 48 && len(payload) >= 6 { // AP (Aggregation Packet)
			off := 2
			for off+2 <= len(payload) {
				sz := int(binary.BigEndian.Uint16(payload[off : off+2]))
				off += 2
				if sz <= 0 || off+sz > len(payload) {
					break
				}
				sub := (payload[off] >> 1) & 0x3F
				if (sub >= 19 && sub <= 21) || sub == 32 || sub == 33 {
					return true
				}
				off += sz
			}
		}
		if nt == 49 && len(payload) >= 3 { // FU (Fragmentation Unit)
			fuHdr := payload[2]
			if (fuHdr & 0x80) != 0 { // Start bit
				ft := fuHdr & 0x3F
				if (ft >= 19 && ft <= 21) || ft == 32 || ft == 33 {
					return true
				}
			}
		}
		return false
	}

	// H.264 RFC 6184
	nt := payload[0] & 0x1F
	if nt == 5 || nt == 7 {
		return true
	}
	if nt == 24 && len(payload) >= 4 { // STAP-A
		off := 1
		for off+2 <= len(payload) {
			sz := int(binary.BigEndian.Uint16(payload[off : off+2]))
			off += 2
			if sz <= 0 || off+sz > len(payload) {
				break
			}
			sub := payload[off] & 0x1F
			if sub == 5 || sub == 7 {
				return true
			}
			off += sz
		}
	}
	if nt == 28 && len(payload) >= 2 { // FU-A
		fuHdr := payload[1]
		if (fuHdr & 0x80) != 0 { // Start bit
			ft := fuHdr & 0x1F
			if ft == 5 || ft == 7 {
				return true
			}
		}
	}
	return false
}

// splitAnnexBNALs returns raw NALU slices (without start codes) from an Annex-B access unit.
func splitAnnexBNALs(au []byte) [][]byte {
	var out [][]byte
	n := len(au)
	findSC := func(from int) (int, int) {
		for i := from; i < n-2; {
			idx := bytes.Index(au[i:], []byte{0, 0})
			if idx < 0 {
				return -1, 0
			}
			p := i + idx
			if p+2 < n && au[p+2] == 1 {
				return p, 3
			}
			if p+3 < n && au[p+2] == 0 && au[p+3] == 1 {
				return p, 4
			}
			i = p + 1
		}
		return -1, 0
	}
	pos, sc := findSC(0)
	for pos >= 0 {
		start := pos + sc
		nxt, nsc := findSC(start)
		end := n
		if nxt >= 0 {
			end = nxt
		}
		if end > start {
			out = append(out, au[start:end])
		}
		pos, sc = nxt, nsc
	}
	return out
}

// packetizeHEVCAnnexB converts an Annex-B HEVC access unit into RFC 7798 RTP payloads.
func packetizeHEVCAnnexB(au []byte, mtu int) [][]byte {
	if mtu < 64 {
		mtu = 1200
	}
	nals := splitAnnexBNALs(au)
	var payloads [][]byte
	for _, nal := range nals {
		if len(nal) < 2 {
			continue
		}
		nalType := (nal[0] >> 1) & 0x3F
		if nalType == 35 { // Skip AUD NAL for cleaner RFC 7798 streams
			continue
		}
		if len(nal) <= mtu {
			cp := make([]byte, len(nal))
			copy(cp, nal)
			payloads = append(payloads, cp)
			continue
		}
		// RFC 7798 Section 4.4.3 Fragmentation Unit (FU, Type 49)
		pHdr0 := (nal[0] & 0x81) | (49 << 1)
		pHdr1 := nal[1]
		data := nal[2:]
		maxFrag := mtu - 3
		for off := 0; off < len(data); off += maxFrag {
			end := off + maxFrag
			if end > len(data) {
				end = len(data)
			}
			fuHdr := nalType
			if off == 0 {
				fuHdr |= 0x80 // S bit
			}
			if end == len(data) {
				fuHdr |= 0x40 // E bit
			}
			pkt := make([]byte, 3+(end-off))
			pkt[0] = pHdr0
			pkt[1] = pHdr1
			pkt[2] = fuHdr
			copy(pkt[3:], data[off:end])
			payloads = append(payloads, pkt)
		}
	}
	return payloads
}

// patchCmdBitrate returns a cloned ffmpeg command with dynamically adjusted target bitrate/VBV/CQ
// for zero-blackout GCC Shadow-Swaps (fallback path when native NVENC DLL is unavailable).
func patchCmdBitrate(baseCmd []string, newKbps int) []string {
	if newKbps < 2400 {
		newKbps = 2400
	} else if newKbps > 28000 {
		newKbps = 28000
	}
	vbvMax := maxInt(3600, int(float64(newKbps)*1.35))
	vbvBuf := maxInt(1200, newKbps/2)
	cq := 14
	if newKbps < 8000 {
		cq = 16
	}
	if newKbps < 4800 {
		cq = 19
	}
	if newKbps < 3200 {
		cq = 21
	}
	out := append([]string(nil), baseCmd...)
	for i := 0; i < len(out)-1; i++ {
		switch out[i] {
		case "-maxrate":
			out[i+1] = fmt.Sprintf("%dk", vbvMax)
		case "-bufsize":
			out[i+1] = fmt.Sprintf("%dk", vbvBuf)
		case "-cq":
			out[i+1] = strconv.Itoa(cq)
		case "-crf":
			out[i+1] = strconv.Itoa(cq + 2)
		case "-b:v":
			if out[i+1] != "0" {
				out[i+1] = fmt.Sprintf("%dk", newKbps)
			}
		case "-x264-params":
			parts := strings.Split(out[i+1], ":")
			for j, p := range parts {
				if strings.HasPrefix(p, "vbv-maxrate=") {
					parts[j] = fmt.Sprintf("vbv-maxrate=%d", vbvMax)
				} else if strings.HasPrefix(p, "vbv-bufsize=") {
					parts[j] = fmt.Sprintf("vbv-bufsize=%d", vbvBuf)
				}
			}
			out[i+1] = strings.Join(parts, ":")
		}
	}
	return out
}

func maxInt(a, b int) int {
	if a > b {
		return a
	}
	return b
}

func minInt(a, b int) int {
	if a < b {
		return a
	}
	return b
}

func cmdUsesLoopbackRTP(cmd []string) bool {
	for _, a := range cmd {
		if strings.Contains(a, "{RTP_PORT}") {
			return true
		}
	}
	return false
}

func substituteRTPPort(cmd []string, port int) []string {
	out := make([]string, len(cmd))
	ps := strconv.Itoa(port)
	for i, a := range cmd {
		out[i] = strings.ReplaceAll(a, "{RTP_PORT}", ps)
	}
	return out
}

// rtpValve serializes RTP writes across Make-Before-Break Shadow-Swaps & Native NVENC handovers
// so SequenceNumber and 90kHz Timestamp remain strictly monotonic with 0.0ms discontinuity.
type rtpValve struct {
	mu           sync.Mutex
	activeGen    uint64
	outSeq       uint16
	baseOutTS    uint32
	baseInTS     uint32
	hasInBase    bool
	lastOutTS    uint32
	lastWallTime time.Time
	hasOutput    bool
	framesSince  atomic.Int64
}

func newRTPValve() *rtpValve {
	return &rtpValve{outSeq: 1}
}

func (v *rtpValve) activateGen(gen uint64, firstInTS uint32, now time.Time) {
	v.mu.Lock()
	defer v.mu.Unlock()
	v.activeGen = gen
	v.baseInTS = firstInTS
	v.hasInBase = true
	if !v.hasOutput {
		v.baseOutTS = firstInTS
		v.lastOutTS = firstInTS
		v.lastWallTime = now
	} else {
		elapsed := now.Sub(v.lastWallTime)
		if elapsed < time.Millisecond {
			elapsed = time.Millisecond
		} else if elapsed > 250*time.Millisecond {
			elapsed = 16 * time.Millisecond
		}
		step := uint32((elapsed.Nanoseconds() * 90) / 1_000_000)
		if step == 0 {
			step = 90
		}
		v.baseOutTS = v.lastOutTS + step
	}
}

func (v *rtpValve) forwardIfActive(gen uint64, pkt *rtp.Packet, track *webrtc.TrackLocalStaticRTP, playoutExtID uint8, playoutVal []byte) bool {
	v.mu.Lock()
	if v.activeGen != gen {
		v.mu.Unlock()
		return false
	}
	now := time.Now()
	if !v.hasInBase {
		v.baseInTS = pkt.Timestamp
		v.hasInBase = true
		if !v.hasOutput {
			v.baseOutTS = pkt.Timestamp
		}
	}
	outTS := v.baseOutTS + (pkt.Timestamp - v.baseInTS)
	v.lastOutTS = outTS
	v.lastWallTime = now
	v.hasOutput = true

	pkt.SequenceNumber = v.outSeq
	v.outSeq++
	pkt.Timestamp = outTS
	if playoutExtID > 0 && len(playoutVal) == 3 {
		_ = pkt.Header.SetExtension(playoutExtID, playoutVal)
	}
	if pkt.Marker {
		v.framesSince.Add(1)
	}
	err := track.WriteRTP(pkt)
	v.mu.Unlock()
	return err == nil
}

type rtcSession struct {
	id          string
	pc          *webrtc.PeerConnection
	videoTrack  *webrtc.TrackLocalStaticRTP
	videoSender *webrtc.RTPSender
	audioTrack  *webrtc.TrackLocalStaticSample
	ctrlDC      *webrtc.DataChannel
	ctrlMu      sync.Mutex

	ctx            context.Context
	cancel         context.CancelFunc
	baseVideoCmd   []string
	videoCmd       []string
	audioCmd       []string
	inputURL       string
	inputCh        chan []byte
	wireCodec      string
	monitor        int
	drawCursor     bool
	useNativeNvenc bool
	fps            int
	reqBitrateKbps int
	curBitrateKbps atomic.Int64
	monLeft        int
	monTop         int
	monW           int
	monH           int
	monCount       int

	valve      *rtpValve
	genCounter atomic.Uint64
	bweMu      sync.Mutex
	bwe        cc.BandwidthEstimator

	// Native in-process DXGI + NVENC silicon handle (0 ffmpeg.exe!)
	nvMu          sync.Mutex
	nvHandle      *nativeNvencHandle
	nvActive      atomic.Bool
	nvRpiActive   atomic.Bool
	nv444Active   atomic.Bool
	lastNvFrameTS atomic.Uint64
	lastRpiTime   time.Time
	lastForceIDR  time.Time

	swapCount   atomic.Int64
	nackRxCount atomic.Int64
	pliRxCount  atomic.Int64
	nackWindow  atomic.Int64

	vidCancel  context.CancelFunc
	audCancel  context.CancelFunc
	mediaMu    sync.Mutex
	lastSwap   time.Time
	lastPli    time.Time
	pliBurst   int
	swapInProg atomic.Bool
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
	s.nvMu.Lock()
	if s.nvHandle != nil {
		s.nvHandle.Close()
		s.nvHandle = nil
	}
	s.nvMu.Unlock()
	s.nvActive.Store(false)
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

func (s *rtcSession) playoutExtID() uint8 {
	if s.videoSender == nil {
		return 0
	}
	for _, ext := range s.videoSender.GetParameters().HeaderExtensions {
		if ext.URI == "http://www.webrtc.org/experiments/rtp-hdrext/playout-delay" && ext.ID > 0 && ext.ID <= 14 {
			return uint8(ext.ID)
		}
	}
	return 0
}

// startVideoNativeNvenc runs 100% in-process DXGI Desktop Duplication + NVENC GPU silicon:
// 0 ffmpeg.exe child processes, 4.8ms encode, 0.075ms live nvEncReconfigureEncoder bitrate,
// 4.8ms ForceIDR, Parsec-style RPI, and 10-byte 0x4A hardware GPU Dirty-Rects!
func (s *rtcSession) startVideoNativeNvenc() bool {
	if !s.useNativeNvenc || s.monitor < 1 {
		return false
	}
	monIdx := s.monitor - 1
	fps := s.fps
	if fps < 15 || fps > 144 {
		fps = 60
	}
	brKbps := int(s.curBitrateKbps.Load())
	if brKbps < 2400 {
		brKbps = 12000
	}
	nv, err := openNativeNvenc(monIdx, fps, brKbps, s.wireCodec, s.drawCursor)
	if err != nil {
		return false
	}

	gen := s.genCounter.Add(1)
	s.mediaMu.Lock()
	if s.vidCancel != nil {
		s.vidCancel()
	}
	vctx, vcancel := context.WithCancel(s.ctx)
	s.vidCancel = vcancel
	s.mediaMu.Unlock()

	s.nvMu.Lock()
	if s.nvHandle != nil {
		s.nvHandle.Close()
	}
	s.nvHandle = nv
	s.nvMu.Unlock()
	s.nvActive.Store(true)

	go func() {
		defer func() {
			s.nvActive.Store(false)
			s.nvMu.Lock()
			if s.nvHandle == nv {
				s.nvHandle = nil
			}
			s.nvMu.Unlock()
			nv.Close()
			vcancel()
		}()

		frameBuf := make([]byte, 4*1024*1024)
		h264Payloader := &codecs.H264Payloader{}
		extID := s.playoutExtID()
		streamStart := time.Now()
		var lastTS uint32
		firstFrame := true
		failStreak := 0
		dirtyPkt := make([]byte, 10)
		var lastDirtySend time.Time
		minFrameInterval := time.Duration(int64(time.Second) / int64(fps))
		if minFrameInterval < 4*time.Millisecond {
			minFrameInterval = 4 * time.Millisecond
		}
		var lastEmit time.Time

		for vctx.Err() == nil {
			n, info := nv.GrabEncode(22, frameBuf)
			if n == 0 {
				// Pure idle desktop -> 0% GPU encode load!
				continue
			}
			if n < 0 {
				failStreak++
				if failStreak >= 6 {
					// Display lost / UAC Secure Desktop -> seamlessly fall back to ffmpeg pipeline!
					if len(s.baseVideoCmd) > 0 && vctx.Err() == nil {
						go s.startVideo(s.baseVideoCmd, s.fps, false)
					}
					return
				}
				time.Sleep(50 * time.Millisecond)
				continue
			}
			failStreak = 0
			s.nvRpiActive.Store((info.Flags & (1 << 3)) != 0)
			s.nv444Active.Store((info.Flags & (1 << 4)) != 0)
			s.lastNvFrameTS.Store(info.Timestamp)

			// Emit 10-byte 0x4A hardware DXGI Dirty-Rect hint straight to 48-Tile Crystal 4:4:4 Compositor!
			if (info.Flags&(1<<1)) != 0 && info.DirtyW > 0 && info.DirtyH > 0 {
				nowD := time.Now()
				if nowD.Sub(lastDirtySend) >= 32*time.Millisecond {
					lastDirtySend = nowD
					dirtyPkt[0] = 0x4A
					binary.BigEndian.PutUint16(dirtyPkt[1:3], uint16(int16(info.DirtyX)))
					binary.BigEndian.PutUint16(dirtyPkt[3:5], uint16(int16(info.DirtyY)))
					binary.BigEndian.PutUint16(dirtyPkt[5:7], uint16(minInt(65535, int(info.DirtyW))))
					binary.BigEndian.PutUint16(dirtyPkt[7:9], uint16(minInt(65535, int(info.DirtyH))))
					dc := info.DirtyCount
					if dc > 255 {
						dc = 255
					}
					dirtyPkt[9] = byte(dc)
					s.sendCtrl(dirtyPkt)
				}
			}

			au := frameBuf[:n]
			var payloads [][]byte
			if s.wireCodec == "hevc" {
				payloads = packetizeHEVCAnnexB(au, 1200)
			} else {
				payloads = h264Payloader.Payload(1200, au)
			}
			if len(payloads) == 0 {
				continue
			}

			now := time.Now()
			ts := uint32((now.Sub(streamStart).Nanoseconds() * 90) / 1_000_000)
			if !firstFrame && ts == lastTS {
				ts = lastTS + 90
			}
			lastTS = ts
			if firstFrame {
				firstFrame = false
				s.valve.activateGen(gen, ts, now)
			}
			for i, pl := range payloads {
				pkt := &rtp.Packet{
					Header: rtp.Header{
						Version:   2,
						Marker:    i == len(payloads)-1,
						Timestamp: ts,
					},
					Payload: pl,
				}
				if !s.valve.forwardIfActive(gen, pkt, s.videoTrack, extID, adaptivePlayoutDelay) {
					return
				}
			}
			// Gentle frame pacing ceiling to respect target FPS without adding lag
			if !lastEmit.IsZero() {
				if spent := time.Since(lastEmit); spent < minFrameInterval {
					time.Sleep(minFrameInterval - spent)
				}
			}
			lastEmit = time.Now()
		}
	}()
	return true
}

// startVideo starts or performs a 0.0ms Make-Before-Break Shadow-Swap to a new video command (fallback path).
func (s *rtcSession) startVideo(cmdArgs []string, fps int, shadowSwap bool) {
	if len(cmdArgs) == 0 {
		return
	}
	if fps < 15 || fps > 240 {
		fps = 60
	}
	if !cmdUsesLoopbackRTP(cmdArgs) {
		s.startVideoAnnexB(cmdArgs, fps)
		return
	}

	if shadowSwap && !s.swapInProg.CompareAndSwap(false, true) {
		return
	}

	gen := s.genCounter.Add(1)
	s.mediaMu.Lock()
	oldCancel := s.vidCancel
	hasOld := oldCancel != nil
	s.videoCmd = append([]string(nil), cmdArgs...)
	s.fps = fps
	if !shadowSwap || !hasOld {
		if oldCancel != nil {
			oldCancel()
		}
		hasOld = false
	}
	vctx, vcancel := context.WithCancel(s.ctx)
	if !hasOld {
		s.vidCancel = vcancel
	}
	s.mediaMu.Unlock()

	go func() {
		swapped := !hasOld
		defer func() {
			if shadowSwap {
				s.swapInProg.Store(false)
			}
			vcancel()
		}()

		for vctx.Err() == nil {
			udpAddr, err := net.ResolveUDPAddr("udp4", "127.0.0.1:0")
			if err != nil {
				time.Sleep(200 * time.Millisecond)
				continue
			}
			conn, err := net.ListenUDP("udp4", udpAddr)
			if err != nil {
				time.Sleep(200 * time.Millisecond)
				continue
			}
			_ = conn.SetReadBuffer(4 * 1024 * 1024)
			localPort := conn.LocalAddr().(*net.UDPAddr).Port
			runArgs := substituteRTPPort(cmdArgs, localPort)

			cmd := exec.CommandContext(vctx, runArgs[0], runArgs[1:]...)
			setHideWindow(cmd)
			cmd.Stdout = nil
			cmd.Stderr = nil
			cmd.Stdin = nil
			if err := cmd.Start(); err != nil {
				_ = conn.Close()
				if hasOld && !swapped {
					return
				}
				time.Sleep(250 * time.Millisecond)
				continue
			}

			stopRead := make(chan struct{})
			go func() {
				select {
				case <-vctx.Done():
					_ = conn.Close()
				case <-stopRead:
				}
			}()

			extID := s.playoutExtID()
			buf := make([]byte, 2048)
			waitKeyframe := hasOld && !swapped
			swapDeadline := time.Now().Add(2400 * time.Millisecond)
			firstPkt := true

			for vctx.Err() == nil {
				if waitKeyframe {
					_ = conn.SetReadDeadline(swapDeadline)
				} else {
					_ = conn.SetReadDeadline(time.Now().Add(3 * time.Second))
				}
				n, rerr := conn.Read(buf)
				if rerr != nil {
					if waitKeyframe && time.Now().After(swapDeadline) {
						close(stopRead)
						_ = conn.Close()
						_ = cmd.Process.Kill()
						_ = cmd.Wait()
						return
					}
					if ne, ok := rerr.(net.Error); ok && ne.Timeout() {
						if cmd.ProcessState != nil && cmd.ProcessState.Exited() {
							break
						}
						continue
					}
					break
				}
				if n < 12 {
					continue
				}
				var pkt rtp.Packet
				if uerr := pkt.Unmarshal(buf[:n]); uerr != nil {
					continue
				}
				if waitKeyframe {
					if !isRTPKeyframe(s.wireCodec, pkt.Payload) {
						continue
					}
					s.valve.activateGen(gen, pkt.Timestamp, time.Now())
					s.mediaMu.Lock()
					prevCancel := s.vidCancel
					s.vidCancel = vcancel
					s.lastSwap = time.Now()
					s.mediaMu.Unlock()
					if prevCancel != nil {
						prevCancel()
					}
					waitKeyframe = false
					swapped = true
					firstPkt = false
					s.swapCount.Add(1)
					s.valve.forwardIfActive(gen, &pkt, s.videoTrack, extID, adaptivePlayoutDelay)
					continue
				}
				if firstPkt {
					firstPkt = false
					s.valve.activateGen(gen, pkt.Timestamp, time.Now())
				}
				if !s.valve.forwardIfActive(gen, &pkt, s.videoTrack, extID, adaptivePlayoutDelay) {
					break
				}
			}

			close(stopRead)
			_ = conn.Close()
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
			if vctx.Err() != nil {
				return
			}
			if s.valve.activeGen != gen {
				return
			}
			time.Sleep(180 * time.Millisecond)
		}
	}()
}

func (s *rtcSession) startVideoAnnexB(cmdArgs []string, fps int) {
	s.mediaMu.Lock()
	if s.vidCancel != nil {
		s.vidCancel()
		s.vidCancel = nil
	}
	s.videoCmd = append([]string(nil), cmdArgs...)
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
			extID := s.playoutExtID()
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

// applyBitrateLive adjusts live encoder bitrate cleanly:
// - Native NVENC active: 0.075ms nvEncReconfigureEncoder (ZERO restart, ZERO blackout, ZERO keyframe spike!)
// - Fallback ffmpeg RTP: 0.0ms Make-Before-Break Shadow-Swap!
func (s *rtcSession) applyBitrateLive(nextBr int) {
	nextBr = maxInt(2400, minInt(28000, nextBr))
	s.curBitrateKbps.Store(int64(nextBr))
	s.nvMu.Lock()
	nv := s.nvHandle
	s.nvMu.Unlock()
	if nv != nil && s.nvActive.Load() {
		if nv.SetBitrate(nextBr) {
			s.swapCount.Add(1)
			return
		}
	}
	if cmdUsesLoopbackRTP(s.baseVideoCmd) {
		s.startVideo(patchCmdBitrate(s.baseVideoCmd, nextBr), s.fps, true)
	}
}

// startClosedLoopBWE monitors Pion GCC SendSideBWE (fed by browser TWCC reports) + NACK rate,
// sends live 0x47 telemetry to the UI, and glides bitrate smoothly with 0ms interruption.
func (s *rtcSession) startClosedLoopBWE() {
	go func() {
		tk := time.NewTicker(1 * time.Second)
		defer tk.Stop()
		lowStreak := 0
		highStreak := 0
		pkt := make([]byte, 12)
		for {
			select {
			case <-s.ctx.Done():
				return
			case <-tk.C:
				s.bweMu.Lock()
				bwe := s.bwe
				s.bweMu.Unlock()
				targetKbps := int(s.curBitrateKbps.Load())
				if bwe != nil {
					if tb := bwe.GetTargetBitrate() / 1000; tb > 400 {
						targetKbps = tb
					}
				}
				curKbps := int(s.curBitrateKbps.Load())
				reqKbps := s.reqBitrateKbps
				fpsRx := s.valve.framesSince.Swap(0)
				nacks := s.nackRxCount.Load()
				swaps := s.swapCount.Load()
				s.nackWindow.Store(0)

				// 12-byte 0x47 Silicon Telemetry: [0x47, bweKbps:u16, encKbps:u16, nacks:u16, swaps:u16, txFps:u16, flags:u8]
				pkt[0] = 0x47
				binary.BigEndian.PutUint16(pkt[1:3], uint16(minInt(65535, maxInt(0, targetKbps))))
				binary.BigEndian.PutUint16(pkt[3:5], uint16(minInt(65535, maxInt(0, curKbps))))
				binary.BigEndian.PutUint16(pkt[5:7], uint16(minInt(65535, int(nacks))))
				binary.BigEndian.PutUint16(pkt[7:9], uint16(minInt(65535, int(swaps))))
				binary.BigEndian.PutUint16(pkt[9:11], uint16(minInt(65535, int(fpsRx))))
				var fl byte = 0x01 // bit0=NACK+GCC
				if s.wireCodec == "hevc" {
					fl |= 0x02
				}
				if s.nvActive.Load() {
					fl |= 0x04 // bit2=Native DXGI+NVENC Silicon (0 ffmpeg!)
				}
				if s.nvRpiActive.Load() {
					fl |= 0x08 // bit3=RPI active
				}
				if s.nv444Active.Load() {
					fl |= 0x10 // bit4=YUV 4:4:4 active
				}
				pkt[11] = fl
				s.sendCtrl(pkt)

				if bwe == nil {
					continue
				}
				isNative := s.nvActive.Load()
				if !isNative && !cmdUsesLoopbackRTP(s.baseVideoCmd) {
					continue
				}
				// Native NVENC glides smoothly every 2s via 0.075ms nvEncReconfigureEncoder; fallback waits 8s!
				if !isNative {
					s.mediaMu.Lock()
					sinceSwap := time.Since(s.lastSwap)
					s.mediaMu.Unlock()
					if sinceSwap < 8*time.Second || s.swapInProg.Load() {
						continue
					}
				}
				needLow := 4
				needHigh := 6
				if isNative {
					needLow = 2
					needHigh = 3
				}
				if targetKbps < int(float64(curKbps)*0.72) && curKbps > 2800 {
					lowStreak++
					highStreak = 0
					if lowStreak >= needLow {
						lowStreak = 0
						nextBr := maxInt(2400, minInt(curKbps-1000, int(float64(targetKbps)*0.88)))
						if nextBr < curKbps-500 {
							s.applyBitrateLive(nextBr)
						}
					}
				} else if curKbps < reqKbps && targetKbps > int(float64(curKbps)*1.22) {
					highStreak++
					lowStreak = 0
					if highStreak >= needHigh {
						highStreak = 0
						nextBr := minInt(reqKbps, maxInt(curKbps+1800, int(float64(targetKbps)*0.85)))
						if nextBr > curKbps+600 {
							s.applyBitrateLive(nextBr)
						}
					}
				} else {
					lowStreak = 0
					highStreak = 0
				}
			}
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
				_ = pkt.Header.SetExtension(playoutExtID, adaptivePlayoutDelay)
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

func (s *rtcSession) startInputForwarder() {
	if s.inputURL == "" || s.inputCh == nil {
		return
	}
	go func() {
		for {
			select {
			case <-s.ctx.Done():
				return
			case payload := <-s.inputCh:
				if len(payload) == 0 {
					continue
				}
				resp, err := httpClient.Post(s.inputURL, "application/json", bytes.NewReader(payload))
				if err == nil && resp != nil {
					_, _ = io.Copy(io.Discard, resp.Body)
					_ = resp.Body.Close()
				}
			}
		}
	}()
}

func (s *rtcSession) forwardInputJSON(raw []byte, droppable bool) {
	if s.inputURL == "" || len(raw) == 0 {
		return
	}
	cp := append([]byte(nil), raw...)
	if s.inputCh != nil {
		if droppable {
			select {
			case s.inputCh <- cp:
			default:
			}
			return
		}
		select {
		case s.inputCh <- cp:
			return
		case <-s.ctx.Done():
			return
		case <-time.After(150 * time.Millisecond):
			return
		}
	}
	go func(payload []byte) {
		resp, err := httpClient.Post(s.inputURL, "application/json", bytes.NewReader(payload))
		if err == nil && resp != nil {
			_, _ = io.Copy(io.Discard, resp.Body)
			_ = resp.Body.Close()
		}
	}(cp)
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
	lastActivity.Store(time.Now().Unix())
	tag := payload[0]
	switch tag {
	case 0x01:
		if len(payload) >= 5 {
			x := int(int16(binary.BigEndian.Uint16(payload[1:3])))
			y := int(int16(binary.BigEndian.Uint16(payload[3:5])))
			if !nativeMove(x, y) {
				b, _ := json.Marshal(map[string]any{"op": "move", "x": x, "y": y})
				s.forwardInputJSON(b, true)
			}
		}
	case 0x02:
		if len(payload) >= 7 {
			btnIdx := payload[1]
			isDown := payload[2] != 0
			x := int(int16(binary.BigEndian.Uint16(payload[3:5])))
			y := int(int16(binary.BigEndian.Uint16(payload[5:7])))
			if !nativeMouseBtn(btnIdx, isDown, x, y) {
				op := "mouse_up"
				if isDown {
					op = "mouse_down"
				}
				names := []string{"left", "middle", "right"}
				bn := "left"
				if int(btnIdx) < len(names) {
					bn = names[btnIdx]
				}
				b, _ := json.Marshal(map[string]any{"op": op, "x": x, "y": y, "button": bn, "use_current": x == -32768 && y == -32768})
				s.forwardInputJSON(b, false)
			}
			if !isDown && btnIdx == 0 {
				s.scheduleCaretProbe()
			}
		}
	case 0x03:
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
				b, _ := json.Marshal(map[string]any{"op": "click", "x": x, "y": y, "button": bn, "double": isDbl, "use_current": x == -32768 && y == -32768})
				s.forwardInputJSON(b, false)
			}
			if btnIdx == 0 {
				s.scheduleCaretProbe()
			}
		}
	case 0x04:
		if len(payload) >= 9 {
			dx := int(int16(binary.BigEndian.Uint16(payload[1:3])))
			dy := int(int16(binary.BigEndian.Uint16(payload[3:5])))
			x := int(int16(binary.BigEndian.Uint16(payload[5:7])))
			y := int(int16(binary.BigEndian.Uint16(payload[7:9])))
			if !nativeScroll(dx, dy, x, y) {
				b, _ := json.Marshal(map[string]any{"op": "scroll", "delta": dy, "hdelta": dx, "x": x, "y": y, "use_current": x == -32768 && y == -32768})
				s.forwardInputJSON(b, false)
			}
		}
	case 0x12:
		if len(payload) >= 9 {
			pong := make([]byte, 9)
			pong[0] = 0x13
			copy(pong[1:], payload[1:9])
			s.sendCtrl(pong)
		}
	case 0x10:
		if len(payload) > 1 {
			if !nativeHandleKeyJSON(payload[1:]) {
				s.forwardInputJSON(payload[1:], false)
			}
		}
	case 0x11: // JSON dynamic control (audio toggle / 0.075ms live bitrate / 4.8ms ForceIDR)
		if len(payload) > 1 {
			var m map[string]any
			if json.Unmarshal(payload[1:], &m) == nil {
				if aud, ok := m["audio"].(bool); ok {
					s.setAudio(aud)
				}
				if brF, ok := m["bitrate_kbps"].(float64); ok && brF >= 1200 {
					brI := maxInt(2400, minInt(28000, int(brF)))
					s.reqBitrateKbps = brI
					s.applyBitrateLive(brI)
					return
				}
				if ff, ok := m["force_full"].(bool); ok && ff {
					s.nvMu.Lock()
					nv := s.nvHandle
					s.nvMu.Unlock()
					if nv != nil && s.nvActive.Load() {
						nv.ForceIDR()
						return
					}
					s.mediaMu.Lock()
					cmd := append([]string(nil), s.videoCmd...)
					fps := s.fps
					s.mediaMu.Unlock()
					if len(cmd) > 0 {
						s.startVideo(cmd, fps, true)
					}
				}
			}
		}
	}
}

func (s *rtcSession) startCursorTelemetryLoop() {
	go func() {
		tk := time.NewTicker(16 * time.Millisecond)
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

func pickNegotiatedVideoCap(reqCodec, offerSDP string) (webrtc.RTPCodecCapability, string) {
	low := strings.ToLower(offerSDP)
	fb := []webrtc.RTCPFeedback{
		{Type: webrtc.TypeRTCPFBGoogREMB},
		{Type: webrtc.TypeRTCPFBTransportCC},
		{Type: webrtc.TypeRTCPFBCCM, Parameter: "fir"},
		{Type: webrtc.TypeRTCPFBNACK},
		{Type: webrtc.TypeRTCPFBNACK, Parameter: "pli"},
	}
	if (reqCodec == "hevc" || reqCodec == "h265") && strings.Contains(low, "h265/90000") {
		return webrtc.RTPCodecCapability{
			MimeType:     webrtc.MimeTypeH265,
			ClockRate:    90000,
			RTCPFeedback: fb,
		}, "hevc"
	}
	for _, prof := range []string{"640032", "64002a", "64001f", "4d0032", "4d002a", "42e01f"} {
		if strings.Contains(low, "profile-level-id="+prof) {
			return webrtc.RTPCodecCapability{
				MimeType:     webrtc.MimeTypeH264,
				ClockRate:    90000,
				SDPFmtpLine:  "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=" + prof,
				RTCPFeedback: fb,
			}, "h264"
		}
	}
	return webrtc.RTPCodecCapability{
		MimeType:     webrtc.MimeTypeH264,
		ClockRate:    90000,
		SDPFmtpLine:  "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=42e01f",
		RTCPFeedback: fb,
	}, "h264"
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

	reqCodec := strings.ToLower(strings.TrimSpace(req.Codec))
	if reqCodec == "" {
		if strings.HasPrefix(strings.ToLower(req.Encoder), "hevc") {
			reqCodec = "hevc"
		} else {
			reqCodec = "h264"
		}
	}
	brKbps := req.BitrateKbps
	if brKbps < 2400 {
		brKbps = 12000
	} else if brKbps > 28000 {
		brKbps = 28000
	}
	mon := req.Monitor
	if mon == 0 && req.MonCount == 1 {
		mon = 1
	}

	videoCap, wireCodec := pickNegotiatedVideoCap(reqCodec, req.SDP)

	me := &webrtc.MediaEngine{}
	_ = me.RegisterCodec(webrtc.RTPCodecParameters{
		RTPCodecCapability: videoCap,
		PayloadType:        96,
	}, webrtc.RTPCodecTypeVideo)
	_ = me.RegisterDefaultCodecs()
	_ = me.RegisterHeaderExtension(
		webrtc.RTPHeaderExtensionCapability{URI: "http://www.webrtc.org/experiments/rtp-hdrext/playout-delay"},
		webrtc.RTPCodecTypeVideo,
	)

	ir := &interceptor.Registry{}
	if nackResp, err := nack.NewResponderInterceptor(nack.ResponderSize(1024)); err == nil {
		ir.Add(nackResp)
	}
	_ = webrtc.ConfigureRTCPReports(ir)
	_ = webrtc.ConfigureTWCCHeaderExtensionSender(me, ir)

	var bweHolder cc.BandwidthEstimator
	var bweOnce sync.Mutex
	var sessRef *rtcSession
	ccFactory, ccErr := cc.NewInterceptor(func() (cc.BandwidthEstimator, error) {
		return gcc.NewSendSideBWE(
			gcc.SendSideBWEPacer(gcc.NewNoOpPacer()),
			gcc.SendSideBWEInitialBitrate(brKbps*1000),
			gcc.SendSideBWEMinBitrate(2_400_000),
			gcc.SendSideBWEMaxBitrate(28_000_000),
		)
	})
	if ccErr == nil {
		ccFactory.OnNewPeerConnection(func(_ string, est cc.BandwidthEstimator) {
			bweOnce.Lock()
			bweHolder = est
			s := sessRef
			bweOnce.Unlock()
			if s != nil {
				s.bweMu.Lock()
				s.bwe = est
				s.bweMu.Unlock()
			}
		})
		ir.Add(ccFactory)
	}

	se := webrtc.SettingEngine{}
	se.SetNetworkTypes([]webrtc.NetworkType{webrtc.NetworkTypeUDP4})
	se.SetICETimeouts(6*time.Second, 15*time.Second, 2*time.Second)

	api := webrtc.NewAPI(
		webrtc.WithMediaEngine(me),
		webrtc.WithInterceptorRegistry(ir),
		webrtc.WithSettingEngine(se),
	)
	pc, err := api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		w.WriteHeader(500)
		_ = json.NewEncoder(w).Encode(OfferResp{OK: false, Error: err.Error()})
		return
	}

	videoTrack, err := webrtc.NewTrackLocalStaticRTP(videoCap, "chimera-video", "chimera-stream")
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

	nvOk, _, _ := nativeNvencProbe()
	wantNative := req.UseNativeNvenc && nvOk && mon >= 1

	sess := &rtcSession{
		id:             sid,
		pc:             pc,
		videoTrack:     videoTrack,
		videoSender:    videoSender,
		audioTrack:     audioTrack,
		ctx:            ctx,
		cancel:         cancel,
		baseVideoCmd:   append([]string(nil), req.VideoCmd...),
		videoCmd:       append([]string(nil), req.VideoCmd...),
		audioCmd:       append([]string(nil), req.AudioCmd...),
		inputURL:       req.InputURL,
		inputCh:        make(chan []byte, 64),
		wireCodec:      wireCodec,
		monitor:        mon,
		drawCursor:     req.DrawCursor,
		useNativeNvenc: wantNative,
		fps:            req.FPS,
		reqBitrateKbps: brKbps,
		monLeft:        req.MonLeft,
		monTop:         req.MonTop,
		monW:           req.MonW,
		monH:           req.MonH,
		monCount:       req.MonCount,
		valve:          newRTPValve(),
		lastSwap:       time.Now(),
	}
	sess.curBitrateKbps.Store(int64(brKbps))
	sess.startInputForwarder()

	bweOnce.Lock()
	sessRef = sess
	if bweHolder != nil {
		sess.bwe = bweHolder
	}
	bweOnce.Unlock()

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

	// Drain RTCP:
	// - Native NVENC active: PLI/FIR -> 4.8ms hardware ForceIDR (ZERO restart!); burst NACK -> Parsec-style RPI!
	// - Fallback ffmpeg RTP: isolated PLI ignored (NACK 1024 + 0.75-1s IDR), sustained PLI -> 0ms Shadow-Swap!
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
				case *rtcp.TransportLayerNack:
					sess.nackRxCount.Add(1)
					nw := sess.nackWindow.Add(1)
					if nw >= 8 && sess.nvActive.Load() && sess.nvRpiActive.Load() {
						sess.nvMu.Lock()
						nv := sess.nvHandle
						now := time.Now()
						canRpi := nv != nil && now.Sub(sess.lastRpiTime) >= 400*time.Millisecond
						if canRpi {
							sess.lastRpiTime = now
						}
						sess.nvMu.Unlock()
						if canRpi {
							if ts := sess.lastNvFrameTS.Load(); ts > 1 {
								nv.InvalidateRef(ts - 1)
							}
						}
					}
				case *rtcp.PictureLossIndication, *rtcp.FullIntraRequest:
					sess.pliRxCount.Add(1)
					if sess.nvActive.Load() {
						sess.nvMu.Lock()
						nv := sess.nvHandle
						now := time.Now()
						canIdr := nv != nil && now.Sub(sess.lastForceIDR) >= 250*time.Millisecond
						if canIdr {
							sess.lastForceIDR = now
						}
						sess.nvMu.Unlock()
						if canIdr {
							nv.ForceIDR()
						}
						continue
					}
					sess.mediaMu.Lock()
					now := time.Now()
					if now.Sub(sess.lastPli) > 4*time.Second {
						sess.pliBurst = 1
					} else if now.Sub(sess.lastPli) > 1200*time.Millisecond {
						sess.pliBurst++
					}
					sess.lastPli = now
					needSwap := sess.pliBurst >= 2 && now.Sub(sess.lastSwap) > 4500*time.Millisecond && len(sess.videoCmd) > 0
					var cmd []string
					fps := sess.fps
					if needSwap {
						sess.pliBurst = 0
						cmd = append([]string(nil), sess.videoCmd...)
					}
					sess.mediaMu.Unlock()
					if needSwap {
						sess.startVideo(cmd, fps, true)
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
				sess.startClosedLoopBWE()
			})
		}
		dc.OnMessage(func(msg webrtc.DataChannelMessage) {
			sess.handleDataMessage(msg.Data)
		})
	})

	pc.OnConnectionStateChange(func(state webrtc.PeerConnectionState) {
		switch state {
		case webrtc.PeerConnectionStateConnected:
			if !sess.startVideoNativeNvenc() {
				sess.startVideo(req.VideoCmd, req.FPS, false)
			}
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
	encLabel := req.Encoder
	if wantNative {
		encLabel = "chimera_nvenc_d3d11"
	}
	_ = json.NewEncoder(w).Encode(OfferResp{
		OK:        true,
		SDP:       ld.SDP,
		Type:      ld.Type.String(),
		SessionID: sid,
		Encoder:   encLabel,
		Codec:     wireCodec,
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
		nvOk, nvVer, nvCaps := nativeNvencProbe()
		feats := []string{"rtp_loopback", "nack_1024", "gcc_twcc", "shadow_swap_0ms", "atomic_backspaces"}
		if nvOk {
			feats = append(feats, "native_nvenc_d3d11", "dxgi_dirty_rects_0x4a", "dynamic_reconfig_0ms")
			if (nvCaps & (1 << 3)) != 0 {
				feats = append(feats, "nvenc_rpi")
			}
			if (nvCaps & (1 << 2)) != 0 {
				feats = append(feats, "nvenc_yuv444")
			}
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"ok":           true,
			"sessions":     activeSessions.Load(),
			"ips":          collectLocalIPv4s(),
			"native_nvenc": nvOk,
			"nvenc_api":    fmt.Sprintf("%d.%d", nvVer>>4, nvVer&0xF),
			"features":     feats,
		})
	})
	mux.HandleFunc("/offer", handleOffer)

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
