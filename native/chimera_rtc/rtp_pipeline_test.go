package main

import (
	"bytes"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/pion/rtp"
	"github.com/pion/webrtc/v4"
)

func TestPlayoutDelayEncoding(t *testing.T) {
	got := encodePlayoutDelayExt(10, 40)
	if !bytes.Equal(got, []byte{0x00, 0x10, 0x04}) {
		t.Fatalf("expected [0x00 0x10 0x04], got %x", got)
	}
	if !bytes.Equal(adaptivePlayoutDelay, got) {
		t.Fatalf("adaptivePlayoutDelay mismatch: %x vs %x", adaptivePlayoutDelay, got)
	}
}

func TestIsRTPKeyframeH264AndHEVC(t *testing.T) {
	// H.264 single IDR (NAL 5), SPS (NAL 7), P-slice (NAL 1)
	if !isRTPKeyframe("h264", []byte{0x65, 0x88}) {
		t.Fatal("expected H.264 single IDR to be keyframe")
	}
	if !isRTPKeyframe("h264", []byte{0x67, 0x64}) {
		t.Fatal("expected H.264 SPS to be keyframe")
	}
	if isRTPKeyframe("h264", []byte{0x41, 0x9a}) {
		t.Fatal("did not expect H.264 P-frame to be keyframe")
	}
	// H.264 STAP-A containing SPS + PPS
	stap := []byte{24, 0, 2, 0x67, 0x64, 0, 2, 0x68, 0xee}
	if !isRTPKeyframe("h264", stap) {
		t.Fatal("expected H.264 STAP-A with SPS to be keyframe")
	}
	// H.264 FU-A start of IDR vs middle fragment of IDR
	if !isRTPKeyframe("h264", []byte{0x7c, 0x85, 0x00}) {
		t.Fatal("expected H.264 FU-A start of IDR to be keyframe")
	}
	if isRTPKeyframe("h264", []byte{0x7c, 0x05, 0x00}) {
		t.Fatal("did not expect H.264 FU-A middle fragment to be keyframe")
	}
	// H.265 IDR_W_RADL (type 19 -> (19<<1)=0x26), VPS (type 32 -> 0x40), TRAIL_R (type 1 -> 0x02)
	if !isRTPKeyframe("hevc", []byte{0x26, 0x01, 0xaf}) {
		t.Fatal("expected HEVC IDR_W_RADL to be keyframe")
	}
	if !isRTPKeyframe("hevc", []byte{0x40, 0x01, 0x0c}) {
		t.Fatal("expected HEVC VPS to be keyframe")
	}
	if isRTPKeyframe("hevc", []byte{0x02, 0x01, 0xd0}) {
		t.Fatal("did not expect HEVC TRAIL_R to be keyframe")
	}
	// HEVC FU start of IDR (type 49 -> 0x62, fuHdr = 0x80|19 = 0x93)
	if !isRTPKeyframe("hevc", []byte{0x62, 0x01, 0x93, 0xaa}) {
		t.Fatal("expected HEVC FU start of IDR to be keyframe")
	}
}

func TestPatchCmdBitrateAndRTPPortSubstitution(t *testing.T) {
	base := []string{
		"ffmpeg", "-c:v", "h264_nvenc", "-cq", "14",
		"-b:v", "0", "-maxrate", "16200k", "-bufsize", "6000k",
		"-f", "rtp", "rtp://127.0.0.1:{RTP_PORT}?pkt_size=1200",
	}
	if !cmdUsesLoopbackRTP(base) {
		t.Fatal("expected cmdUsesLoopbackRTP=true")
	}
	sub := substituteRTPPort(base, 45123)
	if sub[len(sub)-1] != "rtp://127.0.0.1:45123?pkt_size=1200" {
		t.Fatalf("unexpected substituted RTP URL: %s", sub[len(sub)-1])
	}
	patched := patchCmdBitrate(base, 4000)
	if base[4] != "14" || base[8] != "16200k" {
		t.Fatal("patchCmdBitrate mutated base command slice")
	}
	joined := strings.Join(patched, " ")
	if !strings.Contains(joined, "-cq 19") || !strings.Contains(joined, "-maxrate 5400k") || !strings.Contains(joined, "-bufsize 2000k") {
		t.Fatalf("unexpected patched command: %s", joined)
	}
	if !strings.Contains(joined, "-b:v 0") {
		t.Fatalf("expected NVENC -b:v 0 to remain 0, got: %s", joined)
	}
}

func TestRTPValveShadowSwapMonotonicity(t *testing.T) {
	v := newRTPValve()
	t0 := time.Now()
	v.activateGen(1, 10000, t0)

	// Verify monotonic seq/TS and immediate rejection of stale gen after gen 2 takes over
	track, err := webrtc.NewTrackLocalStaticRTP(
		webrtc.RTPCodecCapability{MimeType: webrtc.MimeTypeH264, ClockRate: 90000},
		"test-v", "test-s",
	)
	if err != nil {
		t.Fatalf("track create failed: %v", err)
	}
	p1 := &rtp.Packet{Header: rtp.Header{Version: 2, SequenceNumber: 900, Timestamp: 10000}, Payload: []byte{0x65, 0x01}}
	p2 := &rtp.Packet{Header: rtp.Header{Version: 2, SequenceNumber: 901, Timestamp: 11500, Marker: true}, Payload: []byte{0x41, 0x02}}
	v.forwardIfActive(1, p1, track, 0, nil)
	v.forwardIfActive(1, p2, track, 0, nil)
	if p1.SequenceNumber != 1 || p2.SequenceNumber != 2 {
		t.Fatalf("expected monotonic seq 1,2 got %d,%d", p1.SequenceNumber, p2.SequenceNumber)
	}
	if p2.Timestamp <= p1.Timestamp {
		t.Fatalf("expected increasing timestamp, got %d <= %d", p2.Timestamp, p1.Timestamp)
	}

	// Gen 2 shadow-swap activates with a completely unrelated ffmpeg RTP timestamp (e.g. 50)
	v.activateGen(2, 50, t0.Add(16*time.Millisecond))
	stale := &rtp.Packet{Header: rtp.Header{Version: 2, SequenceNumber: 902, Timestamp: 13000}, Payload: []byte{0x41, 0x03}}
	if v.forwardIfActive(1, stale, track, 0, nil) {
		t.Fatal("expected stale gen 1 packet to be rejected after gen 2 activation")
	}
	p3 := &rtp.Packet{Header: rtp.Header{Version: 2, SequenceNumber: 1, Timestamp: 50, Marker: true}, Payload: []byte{0x65, 0x04}}
	v.forwardIfActive(2, p3, track, 0, nil)
	if p3.SequenceNumber != 3 {
		t.Fatalf("expected seamless seq=3 across Shadow-Swap, got %d", p3.SequenceNumber)
	}
	if p3.Timestamp <= p2.Timestamp {
		t.Fatalf("expected monotonic timestamp across Shadow-Swap: %d <= %d", p3.Timestamp, p2.Timestamp)
	}
}

func TestOfferNegotiatesH264HighWithNackAndTWCC(t *testing.T) {
	// Build a realistic Chrome/Safari recvonly offer with H.264 High 64002a + NACK + TWCC
	me := &webrtc.MediaEngine{}
	fb := []webrtc.RTCPFeedback{
		{Type: webrtc.TypeRTCPFBTransportCC},
		{Type: webrtc.TypeRTCPFBNACK},
		{Type: webrtc.TypeRTCPFBNACK, Parameter: "pli"},
	}
	_ = me.RegisterCodec(webrtc.RTPCodecParameters{
		RTPCodecCapability: webrtc.RTPCodecCapability{
			MimeType:     webrtc.MimeTypeH264,
			ClockRate:    90000,
			SDPFmtpLine:  "level-asymmetry-allowed=1;packetization-mode=1;profile-level-id=64002a",
			RTCPFeedback: fb,
		},
		PayloadType: 102,
	}, webrtc.RTPCodecTypeVideo)
	_ = me.RegisterDefaultCodecs()
	api := webrtc.NewAPI(webrtc.WithMediaEngine(me))
	clientPC, err := api.NewPeerConnection(webrtc.Configuration{})
	if err != nil {
		t.Fatalf("client pc failed: %v", err)
	}
	defer clientPC.Close()
	_, _ = clientPC.AddTransceiverFromKind(webrtc.RTPCodecTypeVideo, webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly})
	_, _ = clientPC.AddTransceiverFromKind(webrtc.RTPCodecTypeAudio, webrtc.RTPTransceiverInit{Direction: webrtc.RTPTransceiverDirectionRecvonly})
	_, _ = clientPC.CreateDataChannel("ctrl", nil)
	offer, err := clientPC.CreateOffer(nil)
	if err != nil {
		t.Fatalf("CreateOffer failed: %v", err)
	}
	_ = clientPC.SetLocalDescription(offer)

	body, _ := json.Marshal(OfferReq{
		SDP:         offer.SDP,
		Type:        "offer",
		FPS:         60,
		BitrateKbps: 12000,
		Codec:       "h264",
		Encoder:     "h264_nvenc",
	})
	req := httptest.NewRequest(http.MethodPost, "/offer", bytes.NewReader(body))
	rec := httptest.NewRecorder()
	handleOffer(rec, req)
	if rec.Code != 200 {
		t.Fatalf("expected 200, got %d: %s", rec.Code, rec.Body.String())
	}
	var resp OfferResp
	if err := json.Unmarshal(rec.Body.Bytes(), &resp); err != nil {
		t.Fatalf("decode resp: %v", err)
	}
	if !resp.OK || resp.Codec != "h264" {
		t.Fatalf("unexpected offer resp: %+v", resp)
	}
	lowSDP := strings.ToLower(resp.SDP)
	if !strings.Contains(lowSDP, "profile-level-id=64002a") {
		t.Fatalf("expected H.264 High 64002a in answer SDP:\n%s", resp.SDP)
	}
	if !strings.Contains(lowSDP, "rtcp-fb:") || !strings.Contains(lowSDP, " nack") {
		t.Fatalf("expected NACK feedback in answer SDP:\n%s", resp.SDP)
	}
	if !strings.Contains(lowSDP, "transport-cc") {
		t.Fatalf("expected transport-cc (TWCC) in answer SDP:\n%s", resp.SDP)
	}
	// Clean up created server session
	sessionsMu.Lock()
	if s, ok := sessions[resp.SessionID]; ok {
		sessionsMu.Unlock()
		s.close()
	} else {
		sessionsMu.Unlock()
	}
}

func TestPacketizeHEVCAnnexBAndNativeNvencProbe(t *testing.T) {
	// AUD (35 -> 0x46 0x01) + small VPS (32 -> 0x40 0x01) + large IDR_W_RADL (19 -> 0x26 0x01, 2500B -> 3 FU-49 packets)
	au := []byte{0, 0, 0, 1, 0x46, 0x01, 0x10, 0, 0, 0, 1, 0x40, 0x01, 0x0c, 0x01, 0, 0, 0, 1, 0x26, 0x01}
	for i := 0; i < 2500; i++ {
		au = append(au, byte(i&0xFF))
	}
	pkts := packetizeHEVCAnnexB(au, 1200)
	if len(pkts) != 4 { // 1 VPS + 3 FU packets (AUD skipped)
		t.Fatalf("expected 4 RFC 7798 RTP payloads, got %d", len(pkts))
	}
	if ((pkts[0][0] >> 1) & 0x3F) != 32 {
		t.Fatalf("expected first payload VPS(32), got %d", (pkts[0][0]>>1)&0x3F)
	}
	if ((pkts[1][0] >> 1) & 0x3F) != 49 || (pkts[1][2]&0x80) == 0 || (pkts[1][2]&0x3F) != 19 {
		t.Fatalf("expected second payload FU(49) start of IDR(19), got %x", pkts[1][:3])
	}
	if (pkts[3][2] & 0x40) == 0 {
		t.Fatalf("expected last FU packet E-bit set, got %x", pkts[3][:3])
	}
	if !isRTPKeyframe("hevc", pkts[1]) {
		t.Fatal("expected first HEVC FU IDR packet to be detected as keyframe")
	}
}

