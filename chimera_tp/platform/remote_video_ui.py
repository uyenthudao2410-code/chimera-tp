"""Browser-side presentation and flow control, embedded in the remote page."""

VIDEO_SESSION_JS = r"""
  let videoSession = null;
  const avoid444 = new Set();

  function videoFallback() {
    if (!liveRunning || liveMode !== 'h264') return;
    if (videoSession && videoSession.want444 && !avoid444.has(currentPeer)) {
      avoid444.add(currentPeer);
    } else {
      liveMode = 'ws';
    }
    startLive();
  }

  function resetVideoSession() {
    if (videoSession) videoSession.close();
    videoSession = null;
    const panel = $('tvWsMetrics');
    if (panel) panel.hidden = true;
    $('tvDelayLegend').textContent = 'JB';
    sparkHistory.length = 0;
    window.__chimeraWSStats = null;
  }

  // Keep at most 32 small PNGs in the current viewer. A caller can move
  // the same caret or glyph to a different position. Reuse requires both
  // declared dimensions and every compressed byte to match. No wire IDs.
  class SmallTileCache {
    constructor() {
      this.entries = [];
      this.hits = 0;
    }

    find(bytes, width, height) {
      const index = this.entries.findIndex(item => {
        if (item.bitmap.width !== width || item.bitmap.height !== height ||
            item.bytes.length !== bytes.length) return false;
        for (let i = 0; i < bytes.length; ++i) {
          if (item.bytes[i] !== bytes[i]) return false;
        }
        return true;
      });
      if (index < 0) return null;
      if (index > 0) this.entries.unshift(this.entries.splice(index, 1)[0]);
      return this.entries[0].bitmap;
    }

    retain(bytes, bitmap) {
      // Multiple parts in one packet can have identical content. Keep just
      // one native handle and copy the range, never its full backing frame.
      if (this.find(bytes, bitmap.width, bitmap.height)) return false;
      const owned = bytes.slice();
      if (this.entries.length >= 32) this.entries.pop().bitmap.close();
      this.entries.unshift({ bytes: owned, bitmap });
      return true;
    }

    clear() {
      for (const item of this.entries) item.bitmap.close();
      this.entries.length = 0;
    }
  }

  // The native sender's small, opaque RGB patches have one IDAT, filter 0
  // and no ancillary chunks. Some tile-only browsers wait for a graphics
  // tick when createImageBitmap reads a Blob. Inflate only this narrow
  // subset into a bounded buffer, then import ImageData instead. Other
  // layouts, including colour profiles, always use the browser's PNG codec.
  let pngCrcTable = null;
  function pngCrc(bytes, start, end) {
    if (!pngCrcTable) {
      pngCrcTable = new Uint32Array(256);
      for (let n = 0; n < 256; n++) {
        let crc = n;
        for (let i = 0; i < 8; i++) crc = (crc >>> 1) ^ (crc & 1 ? 0xedb88320 : 0);
        pngCrcTable[n] = crc;
      }
    }
    let crc = -1;
    for (let i = start; i < end; i++) crc = pngCrcTable[(crc ^ bytes[i]) & 255] ^ (crc >>> 8);
    return (crc ^ -1) >>> 0;
  }

  function validPatchPng(bytes, width, height) {
    const n = bytes.byteLength;
    if (n < 63 || n > 65536 || width * height > 32768) return false;
    const v = new DataView(bytes.buffer, bytes.byteOffset, n);
    if (v.getUint32(0) !== 0x89504e47 || v.getUint32(4) !== 0x0d0a1a0a ||
        v.getUint32(8) !== 13 || v.getUint32(12) !== 0x49484452 ||
        v.getUint32(24) !== 0x08020000 || bytes[28] !== 0 ||
        v.getUint32(33) !== n - 57 || v.getUint32(37) !== 0x49444154 ||
        v.getUint32(n - 12) !== 0 || v.getUint32(n - 8) !== 0x49454e44) return false;
    if (v.getUint32(16) !== width || v.getUint32(20) !== height ||
        v.getUint32(29) !== pngCrc(bytes, 12, 29) ||
        v.getUint32(n - 16) !== pngCrc(bytes, 37, n - 16) ||
        v.getUint32(n - 4) !== 0xae426082) throw Error('invalid RGB patch');
    return true;
  }

  // A negotiated repair atlas follows both full-width copy commands.
  // The PNG is private. Only its checked subrectangles reach the canvas.
  function repairAtlas(bytes, width, height, screenWidth, screenHeight) {
    if (bytes.length < 8 || !width || !height || width > 512 || height > 512 ||
        width * height > 32768) throw Error('invalid atlas dimensions');
    const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
    const count = bytes[3], end = 4 + 12 * count;
    if (v.getUint16(0) !== 0x4152 || bytes[2] !== 1 || count < 3 || count > 16 ||
        end + 4 >= bytes.length || v.getUint32(end) !== pngCrc(bytes, 0, end)) {
      throw Error('bad atlas manifest');
    }
    const rects = [];
    for (let off = 4; off < end; off += 12) {
      const x = v.getUint16(off), y = v.getUint16(off + 2);
      const w = v.getUint16(off + 4), h = v.getUint16(off + 6);
      const sx = v.getUint16(off + 8), sy = v.getUint16(off + 10);
      if (!w || !h || x + w > screenWidth || y + h > screenHeight ||
          sx + w > width || sy + h > height) throw Error('invalid atlas rectangle');
      for (const p of rects) {
        if ((x < p.x + p.w && p.x < x + w && y < p.y + p.h && p.y < y + h) ||
            (sx < p.sx + p.w && p.sx < sx + w && sy < p.sy + p.h && p.sy < sy + h)) {
          throw Error('overlapping atlas rectangles');
        }
      }
      rects.push({x, y, w, h, sx, sy});
    }
    const data = bytes.subarray(end + 4);
    if (!validPatchPng(data, width, height)) throw Error('invalid atlas PNG');
    return {width, height, data, rects};
  }

  async function nativePatchBitmap(bytes, width, height, validated = false) {
    const n = bytes.byteLength;
    if (typeof DecompressionStream !== 'function' || typeof createImageBitmap !== 'function' ||
        typeof ImageData !== 'function' || typeof Response !== 'function' ||
        (!validated && !validPatchPng(bytes, width, height))) return null;
    let reader;
    try {
      const payload = new Response(bytes.subarray(41, n - 16)).body;
      reader = payload.pipeThrough(new DecompressionStream('deflate')).getReader();
    } catch (_) {
      return null;
    }
    const scan = new Uint8Array((3 * width + 1) * height);
    let offset = 0;
    try {
      for (;;) {
        const {done, value} = await reader.read();
        if (done) break;
        if (value.length > scan.length - offset) {
          await reader.cancel();
          throw Error('oversized RGB patch');
        }
        scan.set(value, offset);
        offset += value.length;
      }
    } finally {
      reader.releaseLock();
    }
    if (offset !== scan.length) throw Error('truncated RGB patch');
    const image = new ImageData(width, height);
    const rgba = image.data;
    let src = 0, dst = 0;
    for (let y = 0; y < height; y++) {
      if (scan[src++] !== 0) return null;
      for (let x = 0; x < width; x++) {
        rgba[dst++] = scan[src++];
        rgba[dst++] = scan[src++];
        rgba[dst++] = scan[src++];
        rgba[dst++] = 255;
      }
    }
    try {
      return await createImageBitmap(image);
    } catch (_) {
      // Some engines implement the Blob overload only.
      return null;
    }
  }

  class VideoSession {
    constructor(socket, want444, desktop = false, allowSwitch = false, tiles420 = false,
                repeatRows = false, tileSurface = false, atlas = false) {
      this.socket = socket;
      this.desktop = desktop;
      this.tiles420 = tiles420 && allowSwitch && !want444;
      this.tileSurface = tileSurface && !allowSwitch && !want444;
      this.surfaceReady = false;
      this.repeatRows = repeatRows && (this.tileSurface || (allowSwitch && (desktop || this.tiles420)));
      this.repeatedEdges = 0;
      this.atlas = atlas && this.repeatRows;
      this.repairAtlases = this.atlasRects = 0;
      this.rgbPatches = 0;
      this.desktopBase = false;
      this.desktopProfiles = false;
      this.allowSwitch = allowSwitch;
      this.canSwitch = false;
      this.modeRequest = null;
      this.deferredProfile = false;
      this.modeChanges = 0;
      this.want444 = want444;
      this.frames = new Map();
      this.pending = null;
      this.lastTimestamp = -1;
      this.lastAck = null;
      this.lastSeq = null;
      this.tiles = Promise.resolve();
      this.tileCache = new SmallTileCache();
      this.tileDepth = 0;
      this.tileGeneration = 0;
      this.codeFragment = null;
      this.needFull = true;
      this.inRepaint = false;
      this.copies = 0;
      this.stage = null;
      this.exact = false;
      this.hostLevel = null;
      this.received = this.drawn = this.dropped = this.failures = 0;
      this.bytes = this.intervalFrames = 0;
      this.samples = [];
      this.requested = this.since = performance.now();
      this.lastDraw = this.opened = this.lastInput = 0;
      this.firstDrawMs = this.openToDrawMs = this.rttMs = null;
      this.probes = new Set();
      this.lastProbe = this.lastInputProbe = -Infinity;
      this.inputTimer = this.awaitingInputEcho = null;
      this.lastPaddedProbe = -Infinity;
      this.inputProbes = this.paddedProbes = 0;
      this.refreshStarted = 0;
      this.recoveries = 0;
      this.drainTimer = this.drain = null;
      this.fallingBack = false;
      this.decoderFallbacks = 0;
      this.prepared = null;
      this.sawAvc = this.triedAvc = this.reusedAvc = false;
      this.watchdog = setInterval(() => this.check(), 250);
    }

    current() {
      return videoSession === this && liveWs === this.socket && this.socket.readyState === 1;
    }

    ping(measure = true, padded = false) {
      if (!this.current()) return false;
      const now = performance.now();
      // Heartbeats sent while the host is starting keep the connection
      // alive. Do not mix launch time with a steady-state round trip.
      if (now <= this.lastProbe) return false;
      this.lastProbe = now;
      if (this.drawn && measure) {
        this.probes.add(now);
        if (this.probes.size > 8) this.probes.delete(this.probes.values().next().value);
      }
      _pingDv.setFloat64(1, now, false);
      if (padded) {
        // 1528-byte body + 8-byte masked WebSocket header. Only the
        // timestamp is echoed. Padding never contains input or pixels.
        const packet = new Uint8Array(1528);
        packet.set(new Uint8Array(_pingBuf));
        this.socket.send(packet.buffer);
      } else {
        this.socket.send(_pingBuf);
      }
      return true;
    }

    cancelInputProbe() {
      if (this.inputTimer !== null) clearTimeout(this.inputTimer);
      this.inputTimer = this.awaitingInputEcho = null;
    }

    canProbeInput() {
      return videoLab && this.drawn && this.current() && !this.socket.bufferedAmount &&
        !document.hidden && !viewOnlyMode && !pausedByUser && activeTab === 'live' && !_rtcCtrlReady();
    }

    watchInputEcho(sent) {
      // A TCP relay with Nagle enabled can queue all short writes behind
      // a lost command. Allow one full segment only if neither the ordinary
      // ping nor a frame came back. Do not compete with a congested path.
      if (!this.rttMs || this.rttMs > 45 || this.hostLevel > 0 ||
          sent - this.lastPaddedProbe < 1000) return;
      const grace = Math.max(16, Math.ceil(1.5 * this.rttMs + 2));
      this.awaitingInputEcho = sent;
      this.inputTimer = setTimeout(() => {
        if (this.awaitingInputEcho !== sent) return;
        this.inputTimer = this.awaitingInputEcho = null;
        const elapsed = performance.now() - sent;
        if (elapsed < grace - 1 || elapsed > grace + 30 || this.lastProbe !== sent ||
            !this.canProbeInput() || this.hostLevel > 0 || this.rttMs > 45) return;
        if (this.ping(false, true)) {
          this.paddedProbes++;
          this.lastPaddedProbe = this.lastProbe;
        }
      }, grace);
    }

    expectInputFrame(keyboard = false) {
      if (!videoLab || !this.drawn || this.inputTimer !== null || !this.current() ||
          document.hidden || viewOnlyMode || pausedByUser || activeTab !== 'live') return;
      const start = performance.now();
      if (start - this.lastInputProbe < 40) return;
      const wait = Math.min(95, Math.max(20, (this.rttMs || 0) + 10));
      // A lost last TCP segment can leave either end waiting for a
      // retransmit timeout. One ordinary ping gives both sides a chance
      // to generate ACK feedback. Never repeat a command or a gesture.
      this.inputTimer = setTimeout(() => {
        this.inputTimer = null;
        const now = performance.now();
        if (!this.canProbeInput() || now - start > wait + 60 || this.lastProbe > start) return;
        // This conditional sample would skew the adaptive RTT estimate.
        if (this.ping(false)) {
          this.inputProbes++;
          this.lastInputProbe = now;
          if (keyboard) this.watchInputEcho(this.lastProbe);
        }
      }, wait);
    }

    acceptPong(sent) {
      if (!this.current()) return false;
      if (sent === this.awaitingInputEcho) this.cancelInputProbe();
      if (!this.probes.has(sent)) return false;
      const elapsed = performance.now() - sent;
      if (!Number.isFinite(elapsed) || elapsed < 0) return false;
      // A delayed or duplicate echo must not roll the RTT back or count
      // twice towards legacy adaptive bitrate thresholds.
      for (const stamp of this.probes) {
        if (stamp > sent) break;
        this.probes.delete(stamp);
      }
      this.rttMs = Math.max(1, Math.round(elapsed));
      return true;
    }

    prepareAvc(dv) {
      // Hints have neither sequence numbers nor paint credit. Only the next
      // self-contained access unit can promote this decoder to the screen.
      if (!this.current() || !this.desktop || !this.want444 || !this.allowSwitch ||
          this.sawAvc || this.triedAvc || h264Decoder || this.fallingBack ||
          this.modeRequest || liveMode !== 'h264' || document.hidden ||
          dv.byteLength < 17 || dv.byteLength > 778 || dv.getUint8(1) !== 1) return;
      const w = dv.getUint16(2), h = dv.getUint16(4);
      const n = dv.getUint16(6), m = dv.getUint16(8);
      if (w < 2 || h < 2 || w > 8192 || h > 8192 || w * h > 16777216 ||
          n < 5 || n > 512 || m < 2 || m > 256 || 10 + n + m !== dv.byteLength) return;
      const sps = new Uint8Array(dv.buffer, dv.byteOffset + 10, n);
      const pps = new Uint8Array(dv.buffer, dv.byteOffset + 10 + n, m);
      if ((sps[0] & 159) !== 7 || sps[1] !== 244 || (pps[0] & 159) !== 8) return;
      this.triedAvc = true;
      this.bytes += dv.byteLength;
      const config = avcConfig(w, h, sps, pps);
      try {
        const decoder = createAvcDecoder(this, config);
        const timer = setTimeout(() => this.disposePrepared(), 2000);
        this.prepared = {decoder, config, timer};
      } catch (_) {
        // A failed speculative configuration must not change codec or UI.
        this.disposePrepared();
      }
    }

    disposePrepared() {
      const item = this.prepared;
      if (!item) return;
      this.prepared = null;
      clearTimeout(item.timer);
      try { item.decoder.close(); } catch (_) {}
    }

    takePrepared(config) {
      const item = this.prepared;
      if (!item) return null;
      if (item.decoder.state !== 'configured' || !sameAvcConfig(item.config, config)) {
        this.disposePrepared();
        return null;
      }
      clearTimeout(item.timer);
      this.prepared = null;
      this.reusedAvc = true;
      return item.decoder;
    }

    close() {
      this.disposePrepared();
      this.cancelInputProbe();
      this.probes.clear();
      clearInterval(this.watchdog);
      this.cancelDrainTimer();
      if (this.drain) clearTimeout(this.drain.timeout);
      this.drain = null;
      this.frames.clear();
      this.pending = this.stage = this.codeFragment = null;
      this.tileGeneration++;
      this.tileCache.clear();
    }

    requestMode(code, recovering = false) {
      const firstVideoFailed = recovering && code && this.tiles420 && this.lastSeq !== null;
      if (!this.current() || !this.canSwitch || (!this.drawn && !firstVideoFailed)) return false;
      if (this.modeRequest) return true;
      if (!code && prevVideoModeBeforeCode !== 'h264') return false;
      this.disposePrepared();
      this.modeRequest = { code, started: performance.now(), confirmed: false };
      try {
        this.socket.send(Uint8Array.of(0x18, code ? 1 : 0).buffer);
      } catch (_) {
        this.modeRequest = null;
        return false;
      }
      return true;
    }

    acceptMode(dv) {
      if (!this.current() || dv.byteLength !== 5 || dv.getUint8(1) !== 1 || dv.getUint8(2) > 1) return;
      if (!this.allowSwitch) {
        // Tile-only capability, without WebCodecs. This is never permission
        // to send a mode change or accept an H.264 frame.
        if (this.tileSurface && liveMode === 'ws' && this.lastSeq === null &&
            dv.getUint8(2) === 1 && dv.getUint16(3) === 0) this.surfaceReady = true;
        return;
      }
      const code = dv.getUint8(2) === 1;
      const seq = dv.getUint16(3);
      // A capability must precede the first screen packet. A switch then
      // commits only after all earlier frames have reached the old canvas.
      if (this.lastSeq === null) {
        if (!code && seq === 0 && liveMode === 'h264') this.canSwitch = true;
        return;
      }
      const request = this.modeRequest;
      if (!request || request.confirmed || code !== request.code ||
          seq !== this.lastAck || seq !== this.lastSeq || this.frames.size || this.pending) return;
      request.confirmed = true;
      if (code && this.fallingBack) {
        if (this.drain) this.finishDrain(this.drain);
        this.fallingBack = false;
      }
      this.tileGeneration++;
      this.stage = this.codeFragment = null;
      this.desktopBase = this.inRepaint = this.exact = false;
      this.needFull = true;
      this.hostLevel = null;
      if (code) {
        // The first non-hybrid tile uses the normal video -> Code path.
        // Keep the old surface visible until that packet arrives.
        prevVideoModeBeforeCode = 'h264';
      } else {
        liveMode = 'h264';
      }
    }

    release(seq) {
      if (!this.current()) return;
      if (this.lastAck !== null) {
        const distance = (seq - this.lastAck) & 0xffff;
        if (distance === 0 || distance >= 32768) return;
      }
      this.lastAck = seq;
      wsSendAck(seq);
    }

    receive(seq, bytes) {
      this.cancelInputProbe();
      this.received++;
      this.bytes += bytes;
      this.lastSeq = seq;
      this.lastInput = performance.now();
      return { seq, start: this.lastInput, decoded: 0 };
    }

    cancelDrainTimer() {
      if (this.drainTimer !== null) clearTimeout(this.drainTimer);
      this.drainTimer = null;
    }

    checkMobileDecoder() {
      this.cancelDrainTimer();
      if (!this.tiles420 || !this.canSwitch || this.fallingBack || !this.frames.size ||
          !this.current() || liveMode !== 'h264' || document.hidden) return;
      // Some phone decoders report support but keep two pictures even in
      // low-latency mode. The sender then waits forever for a draw credit.
      // A normal decoder cancels this timer on output, before a GPU draw.
      const oldest = this.frames.values().next().value;
      const age = performance.now() - oldest.start;
      let wait = (this.frames.size >= 2 ? 110 : 220) - age;
      // decodeQueueSize is normally positive immediately after decode().
      // Only extend the grace period if the queue is STILL busy at the
      // deadline. A device retaining already consumed inputs gets no delay.
      if (wait <= 0 && h264Decoder?.decodeQueueSize > 0) wait = 320 - age;
      if (wait <= 0) {
        this.useTileDecoder(true);
        return;
      }
      this.drainTimer = setTimeout(() => this.checkMobileDecoder(), Math.ceil(wait));
    }

    useTileDecoder(flush) {
      if (!this.tiles420 || !this.canSwitch || !this.current() || liveMode !== 'h264' ||
          this.lastSeq === null || this.modeRequest?.confirmed && this.modeRequest.code) return false;
      if (this.fallingBack) {
        if (!flush && this.drain) this.finishDrain(this.drain);
        return true;
      }
      // A confirmed return to video can fail on its very first access unit.
      // Supersede that unfinished transition only at the negotiated fence.
      if (this.modeRequest?.confirmed && !this.modeRequest.code) this.modeRequest = null;
      if (this.modeRequest && !this.modeRequest.code) return false;
      if (!this.requestMode(true, true)) return false;
      this.cancelDrainTimer();
      this.fallingBack = true;
      this.decoderFallbacks++;
      this.refreshStarted = 0;
      this.stage = this.codeFragment = null;
      this.inRepaint = false;
      const decoder = h264Decoder;
      const drain = {decoder, timeout: null, tail: this.lastSeq};
      this.drain = drain;
      const finish = () => this.finishDrain(drain);
      // The 0x18 request is already ordered before any credit below. flush()
      // makes future deltas illegal, so a late delta is retired separately.
      // A rejected or missing flush must still let the native PNG arrive.
      if (flush && decoder?.state === 'configured' && typeof decoder.flush === 'function') {
        drain.timeout = setTimeout(finish, 400);
        try {
          Promise.resolve(decoder.flush()).then(finish, finish);
        } catch (_) {
          finish();
        }
      } else {
        finish();
      }
      return true;
    }

    finishDrain(drain) {
      if (this.drain !== drain || !this.current() || !this.fallingBack) return;
      clearTimeout(drain.timeout);
      this.drain = null;
      if (drain.decoder === h264Decoder) closeH264Decoder();
      this.needFull = true;
      this.release(drain.tail);
    }

    retireDelta(meta) {
      if (!this.fallingBack) return false;
      // A frame may have been in flight before the host saw the switch.
      // Keep its cumulative credit behind any output still being drained.
      this.dropped++;
      if (this.drain) this.drain.tail = meta.seq;
      else this.release(meta.seq);
      return true;
    }

    submit(meta, ptsMs) {
      // Coarse host clocks and wrapped PTS must never alias two outstanding frames.
      const timestamp = Math.max(ptsMs * 1000, this.lastTimestamp + 1);
      this.lastTimestamp = timestamp;
      this.frames.set(timestamp, meta);
      return timestamp;
    }

    output(frame) {
      const meta = this.frames.get(frame.timestamp);
      if (!meta || !this.current()) {
        frame.close();
        return;
      }
      this.frames.delete(frame.timestamp);
      if (!this.frames.size) this.cancelDrainTimer();
      meta.decoded = performance.now();
      if (pendingVideoFrame) {
        pendingVideoFrame.close();
        this.dropped++;
      }
      pendingVideoFrame = frame;
      this.pending = meta;
      // Display the first visible Lab frame, a confirmed handoff or the
      // first update after idle without waiting for a mobile animation tick.
      // During sustained 4:2:0 motion keep coalescing to the panel cadence.
      const firstVisible = this.allowSwitch && (!this.drawn || this.modeRequest?.confirmed ||
        meta.decoded - this.lastDraw >= 80);
      if (!document.hidden && ((this.desktop && h264Is444) || firstVisible || this.drain)) {
        drawPendingVideoFrame();
      } else {
        scheduleRaf();
      }
    }

    clearDecoder() {
      this.cancelDrainTimer();
      this.dropped += this.frames.size + (this.pending ? 1 : 0);
      this.frames.clear();
      this.pending = null;
    }

    refresh(seq) {
      this.needFull = true;
      this.stage = this.codeFragment = null;
      this.inRepaint = false;
      if (!this.refreshStarted) this.refreshStarted = performance.now();
      this.release(seq);
      wsSendPli();
    }

    truncated(dv) {
      if (!this.current()) return;
      // Discard pending decodes before releasing a cumulative credit. The
      // last good canvas remains visible while we request a fresh base.
      this.tileGeneration++;
      if (dv.byteLength < 4) {
        this.socket.close();
        return;
      }
      const seq = dv.getUint16(2, false);
      if (this.lastSeq !== null && seq !== ((this.lastSeq + 1) & 0xffff)) {
        this.socket.close();
        return;
      }
      this.receive(seq, dv.byteLength);
      this.corrupt(seq);
    }

    corrupt(seq) {
      if (!this.current()) return;
      this.failures++;
      closeH264Decoder();
      this.refresh(seq);
    }

    presented(meta, w, h, codec, more = false) {
      if (!meta || !this.current()) return;
      const now = performance.now();
      this.lastDraw = now;
      this.refreshStarted = this.recoveries = 0;
      this.width = w;
      this.height = h;
      const modeChanged = this.codec !== codec;
      this.codec = codec;
      if (codec === 'H.264' || codec === 'H.264 4:4:4') {
        this.desktopBase = false;
        this.stage = null;
        this.needFull = false;
        this.inRepaint = this.exact = tileLosslessActive = false;
      }
      const request = this.modeRequest;
      if (!more && request && request.confirmed && liveMode === (request.code ? 'ws' : 'h264')) {
        this.modeChanges++;
        this.modeRequest = null;
        syncToolbarLabels();
      } else if (modeChanged) syncToolbarLabels();
      if (!more) {
        this.drawn++;
        this.intervalFrames++;
        this.samples.push([meta.decoded - meta.start, now - meta.start]);
        if (this.samples.length > 120) this.samples.shift();
      }
      this.release(meta.seq);
      if (!more && this.drawn === 1) {
        this.firstDrawMs = Math.round(now - this.requested);
        this.openToDrawMs = this.opened ? Math.round(now - this.opened) : null;
        this.ping();
      }
      if (!more && this.deferredProfile && !this.modeRequest) {
        this.deferredProfile = false;
        if (!pushWsConfigUpdate()) {
          startLive();
          return;
        }
      }
      if ((!more && modeChanged) || this.drawn === 1 || now - this.since >= 1000) this.report(now);
    }

    check() {
      if (!this.current() || !this.opened || document.hidden) return;
      if (this.modeRequest && performance.now() - this.modeRequest.started > 3000) {
        liveMode = this.modeRequest.code ? 'ws' : 'h264';
        prevVideoModeBeforeCode = 'h264';
        this.modeRequest = null;
        startLive();
        return;
      }
      const now = performance.now();
      const expired = this.stage && now - this.stage.updated > 8000;
      if (!this.tileDepth && ((expired && (this.stage.codeSurface || this.stage.handoff)) ||
          (this.codeFragment && now - this.codeFragment.updated > 8000))) {
        // An incomplete Code update has no valid delta base. The next
        // message might be a small edit, or the desktop might stay still.
        this.failures++;
        this.refresh(this.lastSeq);
        return;
      }
      if (expired && !this.tileDepth) this.stage = null;
      if (this.refreshStarted) {
        // Reissue a throttled PLI even for a static screen. A lost keyframe
        // has no subsequent delta to trigger recovery when the host is idle.
        if (now - this.refreshStarted >= 6500) {
          if (liveMode === 'h264') videoFallback();
          else this.socket.close();
          return;
        }
        if (!this.tileDepth && !this.pending && !this.frames.size) wsSendPli();
      }
      if (this.tileDepth && this.lastInput && now - this.lastInput >= 6500) {
        this.socket.close();
        return;
      }
      const oldest = this.frames.values().next().value;
      if (oldest && this.fallingBack) return;
      if (oldest && this.tiles420 && this.canSwitch && this.drainTimer === null) {
        this.checkMobileDecoder();
        if (this.fallingBack) return;
      }
      if (oldest && now - oldest.start > 850) {
        // A buffering or wedged decoder can otherwise hold both credits forever.
        if (++this.recoveries > 1) {
          videoFallback();
          return;
        }
        this.corrupt(this.lastSeq);
      }
      if (!this.lastDraw && now - this.opened > 6500) {
        if (liveMode === 'h264') videoFallback();
        else this.socket.close();
        return;
      }
      if (this.lastDraw && now - this.since >= 1000) this.report(now);
    }

    report(now) {
      const dt = Math.max(1, now - this.since);
      const tick = dt >= 900;
      const p95 = index => {
        const values = this.samples.map(item => item[index]).sort((a, b) => a - b);
        return values.length ? Math.round(values[Math.ceil(values.length * 0.95) - 1] * 10) / 10 : null;
      };
      // Counters are live even when no new paint follows the last ACK.
      // Keep percentile sorting and DOM writes at the panel refresh rate.
      const session = this;
      const stats = {
        get codec() { return session.codec; },
        get mode() { return liveMode === 'ws' ? 'tile' : liveMode; },
        get modeChanges() { return session.modeChanges; },
        get decoderFallbacks() { return session.decoderFallbacks; },
        get avcInitAttempted() { return session.triedAvc; },
        get avcInitUsed() { return session.reusedAvc; },
        get switchPending() { return !!session.modeRequest; },
        get width() { return session.width; },
        get height() { return session.height; },
        get received() { return session.received; },
        get drawn() { return session.drawn; },
        get dropped() { return session.dropped; },
        get errors() { return session.failures; },
        get lastAck() { return session.lastAck; },
        get queue() { return session.frames.size + session.tileDepth; },
        get copies() { return session.copies; },
        get repeatedEdges() { return session.repeatedEdges; },
        get repairAtlases() { return session.repairAtlases; },
        get atlasRects() { return session.atlasRects; },
        get cachedTiles() { return session.tileCache.entries.length; },
        get rgbPatches() { return session.rgbPatches; },
        get tileCacheHits() { return session.tileCache.hits; },
        get repaintPending() { return session.inRepaint; },
        get rttMs() { return session.rttMs; },
        get inputProbes() { return session.inputProbes; },
        get paddedProbes() { return session.paddedProbes; },
        firstDrawMs: this.firstDrawMs, openToDrawMs: this.openToDrawMs,
        decodeP95Ms: p95(0), drawP95Ms: p95(1),
        samples: this.samples.length,
        fps: tick ? Math.round(this.intervalFrames * 1000 / dt) : null,
        kbps: tick ? Math.round(this.bytes * 8 / dt) : null, level: this.hostLevel,
      };
      window.__chimeraWSStats = stats;
      const button = $('btnAutoPilot');
      if (button) {
        button.title = this.codec + ' · ' + this.width + '×' + this.height +
          ' · Khung đầu ' + this.firstDrawMs + ' ms · P95 nhận → vẽ ' +
          stats.drawP95Ms + ' ms · lỗi ' + this.failures;
      }
      const label = $('tvFloatStat');
      label.dataset.codec = stats.codec;
      label.dataset.fps = stats.fps === null ? '' : String(stats.fps);
      label.dataset.kbps = stats.kbps === null ? '' : String(stats.kbps);
      label.dataset.drop = String(stats.dropped);
      label.dataset.drawP95 = String(stats.drawP95Ms);
      const rate = stats.fps === null ? '' : (stats.fps === 0 ? ' · Tĩnh' : ' · ' + stats.fps + ' FPS');
      const ping = stats.rttMs ? ' · RTT ' + stats.rttMs + ' ms' : '';
      label.textContent = this.codec + rate + ping;
      const panel = $('tvWsMetrics');
      panel.hidden = false;
      const bw = stats.kbps === null ? '' : ' · ' + (stats.kbps / 1000).toFixed(2) + ' Mb/s';
      const level = stats.level === null ? '' : ' · Auto ' + stats.level + '/3';
      panel.textContent = [
        this.codec + ' · ' + this.width + '×' + this.height + bw,
        'P95 nhận → vẽ ' + stats.drawP95Ms + ' ms · giải mã ' + stats.decodeP95Ms + ' ms',
        'Đã vẽ ' + this.drawn + ' · bỏ ' + this.dropped + ' · lỗi ' + this.failures + level,
      ].join('\n');
      if (tick) {
        this.since = now;
        this.intervalFrames = this.bytes = 0;
        liveFpsVal = stats.fps;
        $('tvDelayLegend').textContent = 'Vẽ';
        sparkHistory.push({ rtt: wsRttMs, jb: stats.fps ? stats.drawP95Ms : 0, fps: stats.fps });
        if (sparkHistory.length > 60) sparkHistory.shift();
        drawDiagSparkline();
      }
    }

    queueTiles(ab, dv) {
      if (ab.byteLength < 22) return this.truncated(dv);
      const flags = dv.getUint8(1);
      const full = !!(flags & 1);
      const seq = dv.getUint16(2, false);
      const gap = this.lastSeq !== null && seq !== ((this.lastSeq + 1) & 0xffff);
      const meta = this.receive(seq, ab.byteLength);
      if (this.tileDepth >= 6 || (gap && !full)) {
        this.tileGeneration++;
        this.failures++;
        this.refresh(seq);
        return;
      }
      const gen = this.tileGeneration;
      this.tileDepth++;
      // Each patch depends on the previous canvas. Ordered commits also keep
      // a slow PNG from painting over a newer JPEG or a different session.
      this.tiles = this.tiles.then(async () => {
        if (!this.current() || gen !== this.tileGeneration) return;
        const continuing = (this.stage?.handoff || this.stage?.codeSurface) &&
          (flags & 0x10) && !(flags & 0x40);
        if (this.needFull && !full && !continuing) {
          this.refresh(seq);
          return;
        }
        await this.blit(ab, dv, flags, meta, gen);
      }).catch(() => {
        if (!this.current() || gen !== this.tileGeneration) return;
        this.failures++;
        this.refresh(seq);
      }).finally(() => { this.tileDepth--; });
    }

    async bitmap(blob) {
      if (typeof createImageBitmap === 'function') return createImageBitmap(blob);
      const url = URL.createObjectURL(blob);
      try {
        const image = new Image();
        await new Promise((resolve, reject) => {
          image.onload = resolve;
          image.onerror = reject;
          image.src = url;
        });
        return image;
      } finally {
        URL.revokeObjectURL(url);
      }
    }

    async blit(ab, dv, flags, meta, gen) {
      const png = !!(flags & 4), more = !!(flags & 8), full = !!(flags & 1);
      const w = dv.getUint16(4, false), h = dv.getUint16(6, false);
      const count = dv.getUint8(21);
      const copying = !!(flags & 0x20), hybrid = !!(flags & 0x40);
      // A second low-entropy scene can replace a complete desktop without
      // creating an H.264 decoder. Apply the same bounds as the first image.
      // The same negotiated desktop can return from a scaled Eco video.
      // Never retire the previous decoder until the complete native image
      // has decoded, the dimensions match and all video credits are clear.
      // The decoder may hand over to a single, self-contained packet.
      // Parallel columns need the same switch fence as a mobile bitmap.
      const negotiated420 = this.tiles420 && this.canSwitch;
      const returning = (this.desktopProfiles || (this.canSwitch && this.desktop) || negotiated420) &&
        h264GotKey && !h264Is444 && this.frames.size === 0 && !this.pending;
      const initial = ((this.desktop && this.want444) || negotiated420) &&
        (returning || (!h264GotKey && (this.needFull || this.desktopBase))) &&
        flags === 0xc7 && (count === 1 || (this.canSwitch && count <= 8)) && w * h <= 2500000 &&
        w === dv.getUint16(12) && h === dv.getUint16(14);
      const nativePatch = this.desktopBase && !this.needFull && !full && !more && png;
      // After Eco the old WebGL frame is still the last valid picture.
      // Only a negotiated, self-contained native base can replace it.
      if (hybrid && (liveMode !== 'h264' || (glActive && !initial) ||
          (!(h264GotKey && h264Is444) && !initial && !nativePatch))) {
        throw Error('missing video base');
      }
      if (copying && (full || more || !png || count < 2)) throw Error('invalid copy command');
      const copies = [];
      let repeatedEdge = false;
      if (!w || !h || !count || w * h > 33554432) throw Error('bad tile dimensions');
      const handoff = !hybrid && liveMode === 'h264';
      const codeSurface = !hybrid && liveMode === 'ws' && (this.canSwitch || this.surfaceReady);
      const continuation = !!(flags & 0x10);
      const staged = (hybrid || handoff || (codeSurface && (full || this.stage?.codeSurface))) &&
        (more || continuation);
      // FULL may supersede any unfinished update. A split dirty update
      // has its own continuation chain and never opens a new full surface.
      // Pointer coordinates can change between strips, monitor bounds cannot.
      let geometry = null;
      if (codeSurface || handoff) {
        if (copying && (!this.exact || continuation)) throw Error('inexact copy source');
        if (more || continuation) {
          geometry = [w, h, dv.getInt16(8), dv.getInt16(10),
            dv.getUint16(12), dv.getUint16(14), png].join('/');
        }
        const chain = this.stage || this.codeFragment;
        if (full ? continuation : continuation !== !!chain ||
            (chain && geometry !== chain.geometry)) throw Error('invalid tile continuation');
      }
      if (handoff && !full && !(this.stage?.handoff && (flags & 0x10))) {
        throw Error('missing tile base');
      }
      // During a native repaint, ordinary lossless glyph patches touch both
      // the visible (possibly downscaled) image and its offscreen replacement.
      // A copy or full frame still supersedes the unfinished repaint.
      const editing = this.stage && hybrid && png && !staged && !full && !copying &&
        this.stage.surface.width === w && this.stage.surface.height === h &&
        liveRect.width === w && liveRect.height === h;
      const resized = tvCanvas.width !== w || tvCanvas.height !== h;
      if (!staged && !full && !editing && resized) throw Error('missing resize');
      let offset = 22;
      const parts = [];
      // Cache only complete, small, lossless edits. Exclude full repaints,
      // video overlays, JPEG, copy operations and unnegotiated viewers.
      const mayReuse = (this.desktop || this.allowSwitch || this.surfaceReady) && this.exact && png &&
        !full && !staged && !copying && !editing && !more && count <= 8;
      for (let i = 0; i < count; ++i) {
        if (offset + 12 > ab.byteLength) throw Error('short tile header');
        const x = dv.getUint16(offset), y = dv.getUint16(offset + 2);
        const width = dv.getUint16(offset + 4), height = dv.getUint16(offset + 6);
        const len = dv.getUint32(offset + 8);
        offset += 12;
        if (!len || !width || !height || offset + len > ab.byteLength) throw Error('invalid tile bounds');
        if (x === 65535 && y === 65535) {
          // The two validated copies prove the edge geometry, ordered mode
          // handshake and exact source. Reject a monitor change or extra part.
          if (!this.atlas || !repeatedEdge || i !== 2 || count !== 3 || ab.byteLength > 65536 ||
              w !== dv.getUint16(12) || h !== dv.getUint16(14) ||
              liveRect.left !== dv.getInt16(8) || liveRect.top !== dv.getInt16(10)) {
            throw Error('unexpected repair atlas');
          }
          parts.push(repairAtlas(new Uint8Array(ab, offset, len), width, height, w, h));
          offset += len;
          continue;
        }
        if (x + width > w || y + height > h) throw Error('invalid tile bounds');
        if (copying && (i === 0 || len === 4)) {
          if (len !== 4 || parts.length || copies.length >= 2) throw Error('bad copy descriptor');
          const sx = dv.getUint16(offset), sy = dv.getUint16(offset + 2);
          if (sx + width > w || sy + height > h) throw Error('copy outside source');
          if (copies.length) {
            const a = copies[0];
            if (a.width === w && width === w) {
              // An exact, ordered pair may fill only the newly exposed edge.
              // Its source must be wholly inside the just-translated region.
              // PNG validation below precedes both copies and every repair.
              const move = a.y - a.sy;
              const exposed = move < 0 ? a.y + a.height : a.y - height;
              const authorized = codeSurface ? flags === 0x26 : this.canSwitch && flags === 0xe6;
              if (!this.repeatRows || !authorized || !this.exact ||
                  w !== liveRect.width || h !== liveRect.height || width > 4096 ||
                  height < 4 || height > 80 || width * height > 150000 ||
                  Math.abs(move) !== height || y !== exposed ||
                  sy < a.y || sy + height > a.y + a.height) {
                throw Error('invalid repeated edge');
              }
              repeatedEdge = true;
            } else {
              // Independent panes never observe another copy's output.
              const codePanes = codeSurface && this.exact;
              const nativePanes = hybrid && (this.desktop || (negotiated420 && nativePatch && this.exact));
              if ((!codePanes && !nativePanes) ||
                  sx !== x || a.sx !== a.x || a.x + a.width > x) {
                throw Error('invalid pane copy');
              }
            }
          }
          copies.push({sx, sy, x, y, width, height});
          offset += len;
          continue;
        }
        const data = new Uint8Array(ab, offset, len);
        // A block close to raw RGB size is unlikely to be a reusable glyph.
        // Bypass both lookup and retention for these high-entropy updates.
        const area = width * height;
        const small = mayReuse && area <= 2048 && len <= 2048 && len <= area * 2 + 96 ? data : null;
        const cached = small && this.tileCache.find(small, width, height);
        parts.push({x, y, width, height, data, small, cached});
        offset += len;
      }
      if (offset !== ab.byteLength || !parts.length) throw Error('incomplete tile data');
      if (initial || ((hybrid || codeSurface) && full && !staged) ||
          (handoff && this.modeRequest?.confirmed && !staged)) {
        // Equal area alone cannot prove coverage. Require a left-to-right
        // partition with no gaps, overlaps or vertical offsets. All bitmaps
        // below must decode before any resize, decoder reset or visible draw.
        const columns = (hybrid || handoff) ? this.canSwitch : codeSurface;
        if (parts.length > 1 && (!columns || !png || w * h > 2500000 || parts.length > 8)) {
          throw Error('unexpected desktop columns');
        }
        let edge = 0;
        for (const p of parts) {
          if (p.x !== edge || p.y !== 0 || p.height !== h) throw Error('invalid desktop partition');
          edge += p.width;
        }
        if (edge !== w) throw Error('incomplete initial desktop');
      }
      // Exact Auto patches contain the same RGB scanlines as Code mode.
      // Keep video, full repaints, unconfirmed bases and legacy sockets
      // on the browser decoder. All siblings still commit atomically.
      const exactAuto = hybrid && this.canSwitch && this.exact && nativePatch &&
        (this.desktop || negotiated420);
      const fastPng = (this.surfaceReady && codeSurface) || exactAuto;
      let budget = fastPng && !full && !staged && png && parts.length <= 8 ? 65536 : 0;
      const results = await Promise.allSettled(parts.map(async p => {
        if (p.cached) return p.cached;
        const area = p.width * p.height;
        if (area <= budget && area <= 32768) {
          budget -= area;
          const image = await nativePatchBitmap(p.data, p.width, p.height, !!p.rects);
          if (image) {
            p.rgb = true;
            return image;
          }
        }
        return this.bitmap(new Blob([p.data], { type: png ? 'image/png' : 'image/jpeg' }));
      }));
      let committed = false;
      try {
        if (!this.current() || gen !== this.tileGeneration) return;
        meta.decoded = performance.now();
        for (const [i, result] of results.entries()) {
          if (result.status !== 'fulfilled' || result.value.width !== parts[i].width ||
              result.value.height !== parts[i].height) throw Error('tile decode failed');
        }
        if (staged) {
          // Commit a complete native repaint in one draw. A new video frame or
          // small patch cancels a partial update without blanking the old surface.
          // A Code base may span several full-width strips on UHD. Keep
          // the previous surface visible and release credit per strip.
          if ((hybrid && (!png || w * h > 2500000)) || copying || parts.length !== 1 ||
              (!hybrid && full === !!(flags & 0x10))) throw Error('invalid repaint');
          const p = parts[0];
          if (full) {
            const surface = document.createElement('canvas');
            surface.width = w;
            surface.height = h;
            this.codeFragment = null;
            this.stage = { surface, nextRow: 0, updated: performance.now(), handoff, codeSurface, png, geometry };
          }
          const s = this.stage;
          if (!s || s.handoff !== handoff || s.codeSurface !== codeSurface || s.png !== png ||
              s.surface.width !== w || s.surface.height !== h ||
              p.x !== 0 || p.width !== w || p.y !== s.nextRow || more !== (p.y + p.height < h)) {
            throw Error('incomplete repaint');
          }
          s.surface.getContext('2d', {alpha: false}).drawImage(results[0].value, 0, p.y);
          s.nextRow += p.height;
          s.updated = performance.now();
          if (more) {
            this.release(meta.seq);
            return;
          }
        } else if (editing) {
          if (!this.stage) throw Error('repaint expired');
          const ctx = this.stage.surface.getContext('2d', {alpha: false});
          for (const [i, result] of results.entries()) {
            ctx.drawImage(result.value, parts[i].x, parts[i].y);
          }
          // Only the next strip refreshes the deadline. A caret may keep
          // blinking after the sender abandons an over-budget repaint.
        } else {
          this.stage = null;
        }
        this.codeFragment = codeSurface && more && !staged ? { geometry, updated: performance.now() } : null;
        if (resized && !editing) {
          tvCanvas.width = w;
          tvCanvas.height = h;
          refreshStageMetrics();
        }
        liveRect = {
          left: dv.getInt16(8), top: dv.getInt16(10),
          width: Math.max(1, dv.getUint16(12)), height: Math.max(1, dv.getUint16(14)),
        };
        updateMonitorOptions(dv.getUint8(20));
        if (Date.now() - lastLocalInputTs >= 500) {
          cursorX = dv.getInt16(16); cursorY = dv.getInt16(18);
          cursorDirty = true;
          scheduleRaf();
        }
        if (copying || full || staged) {
          if (roiActive) clearRetinaOverlay();
          else roiPaintRevision++;
        }
        for (const copy of copies) {
          // drawImage takes a snapshot of its source before an overlapping copy.
          const {sx, sy, x, y, width, height} = copy;
          tvCtx.drawImage(tvCanvas, sx, sy, width, height, x, y, width, height);
          this.copies++;
        }
        if (repeatedEdge) this.repeatedEdges++;
        if (staged) {
          tvCtx.drawImage(this.stage.surface, 0, 0);
          this.stage = null;
        } else if (parts[0].rects) {
          const atlas = results[0].value;
          for (const {x, y, w, h, sx, sy} of parts[0].rects) {
            tvCtx.drawImage(atlas, sx, sy, w, h, x, y, w, h);
          }
          this.repairAtlases++;
          this.atlasRects += parts[0].rects.length;
        } else if (editing && resized) {
          const sx = tvCanvas.width / w, sy = tvCanvas.height / h;
          for (const [i, result] of results.entries()) {
            const p = parts[i];
            tvCtx.drawImage(result.value, p.x * sx, p.y * sy, p.width * sx, p.height * sy);
          }
        } else {
          for (const [i, result] of results.entries()) {
            tvCtx.drawImage(result.value, parts[i].x, parts[i].y);
          }
        }
        if (handoff) {
          // A damaged or delayed PNG must never hide the last WebGL frame.
          // Only an acknowledged Code transition can later resume video.
          if (!this.modeRequest?.confirmed || !this.modeRequest.code) {
            this.canSwitch = false;
            this.modeRequest = null;
          }
          closeH264Decoder();
          liveMode = 'ws';
          glActive = glHasFrame = false;
          tvGlCanvas.classList.add('hidden');
          tvCanvas.classList.remove('hidden');
          this.hostLevel = null;
          this.desktopBase = false;
          refreshStageMetrics();
          syncToolbarLabels();
        }
        this.needFull = false;
        if (initial) {
          if (returning) closeH264Decoder();
          this.desktopProfiles = true;
          if (glActive) {
            glActive = glHasFrame = false;
            tvGlCanvas.classList.add('hidden');
            tvCanvas.classList.remove('hidden');
            refreshStageMetrics();
          }
          this.desktopBase = true;
          this.hostLevel = 0;
        }
        if (full || staged) this.inRepaint = true;
        if (!png || full) this.exact = false;
        if (!more && this.inRepaint) {
          this.exact = png && w === liveRect.width && h === liveRect.height;
          this.inRepaint = false;
        }
        if (hybrid && png && !more && !staged && (flags & 0x80) &&
            w === liveRect.width && h === liveRect.height) {
          // All rows of the original video base have moved off screen.
          this.exact = true;
        }
        tileLosslessActive = this.exact;
        lastFrameKb = ab.byteLength;
        const label = this.exact ? 'PNG 1:1' : (hybrid ? 'H.264 + PNG' : (png ? 'PNG vùng' : 'JPEG'));
        this.presented(meta, tvCanvas.width, tvCanvas.height, label, more);
        committed = this.current() && gen === this.tileGeneration;
      } finally {
        // No eviction until all parts have been validated and drawn. A
        // rejected sibling never closes an image borrowed by another frame.
        if (committed && full) this.tileCache.clear();
        for (const [i, r] of results.entries()) {
          if (r.status !== 'fulfilled' || !r.value.close) continue;
          const p = parts[i];
          if (committed && p.rgb) this.rgbPatches++;
          if (p.cached) {
            if (committed) this.tileCache.hits++;
          } else if (!committed || !p.small || !this.tileCache.retain(p.small, r.value)) {
            r.value.close();
          }
        }
      }
    }
  }
"""
