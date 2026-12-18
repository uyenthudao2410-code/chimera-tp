"""Mobile Live layout and per-gesture timing for the WebSocket Lab.

The page embeds these fragments only when rendering the viewer. All gesture
state stays local to the tab. No polling or worker is needed when idle.
"""
from __future__ import annotations


TOUCH_LAYOUT_CSS = r"""
body.video-lab-touch.tab-live {
  overscroll-behavior: none;
  overflow: hidden;
}
body.video-lab-touch.tab-live::before,
body.video-lab-touch.tab-live::after {
  display: none;
}
body.video-lab-touch.tab-live #pane-live.active {
  animation: none;
}
body.video-lab-touch.tab-live :is(.topbar-row, .hdr, .tabbar, .tv-inline-bar, .tv-ctx-bar,
                                 .tv-float-bar, .tv-mouse-capsule, .tv-ime-badge, .tv-viewonly-pill) {
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  box-shadow: none;
}
/* Keep the stationary controls cheap to composite over a moving canvas.
   A pressed button still changes colour and the wheel retains its grooves. */
body.video-lab-touch.tab-live :is(.topbar-row, .tv-inline-bar, .tv-mouse-capsule, .tv-float-bar, .tv-ctx-bar) *,
body.video-lab-touch.tab-live #toast,
body.video-lab-touch.tab-live #tvCursor * {
  filter: none;
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  text-shadow: none;
  box-shadow: none;
  transition: none;
}
body.video-lab-touch.tab-live :is(.topbar-row, .tv-inline-bar, .tv-mouse-capsule, .tv-float-bar, .tv-ctx-bar)
  :is(button, a, .tv-cap-wheel, .tbtn) {
  background-image: none;
}
body.video-lab-touch.tab-live .tabbar .tbtn.active {
  background-color: #11493f;
  color: #a7f3d0;
}
body.video-lab-touch.tab-live #tvCapWheel:not(.active) {
  background-color: #192f45;
}
body.video-lab-touch.tab-live #tvStage.kb-armed {
  outline: 2px solid rgba(34, 211, 238, .7);
  outline-offset: -2px;
  box-shadow: none;
}
/* The top and side layouts use different transform origins. Switch
   their hit boxes in the same layout pass, without crossing the image. */
body.video-lab-touch.tab-live #tvFloatBar {
  transition-property: opacity;
}
body.video-lab-touch.tab-live #tvCursor {
  will-change: transform;
  filter: none;
}
body.video-lab-touch.tab-live #tvStage {
  /* The contain rectangle used for hit tests includes the stage box.
     An inset outline keeps the canvas and that box the same size. */
  border-width: 0;
  outline: 1px solid rgba(34, 211, 238, .24);
  outline-offset: -1px;
  overscroll-behavior: contain;
  touch-action: none;
  -webkit-touch-callout: none;
}
body.video-lab-touch.tab-live #tvZoomLayer {
  backface-visibility: hidden;
}
body.video-lab-touch.tab-live #tvPopover {
  max-height: calc(100% - 58px);
  overscroll-behavior: contain;
  touch-action: pan-y;
}
body.video-lab-touch.tab-live #tvPopover > * {
  flex-shrink: 0;
}

/* The standalone controller has navigation and a keyboard bar. The read-only
   preview owns its own safe areas and has neither of those controls. */
body.touch-controls.tab-live:not(.live-full) .wrap {
  width: 100%;
  max-width: none;
  height: 100vh;
  height: 100dvh;
  min-height: 0;
  padding: max(6px, env(safe-area-inset-top)) max(6px, env(safe-area-inset-right))
    calc(72px + env(safe-area-inset-bottom)) max(6px, env(safe-area-inset-left));
  overflow: hidden;
  gap: 6px;
}
body.touch-controls.tab-live:not(.live-full) :is(.hdr, .tv-ctx-bar, .tv-inline-bar) {
  flex: none;
  max-width: 100%;
  min-width: 0;
}
body.touch-controls.tab-live:not(.live-full) .hdr {
  padding: 6px 10px;
}
body.touch-controls.tab-live:not(.live-full) #pane-live.active {
  min-width: 0;
  min-height: 0;
  flex: 1 1 auto;
  gap: 5px;
}
body.touch-controls.tab-live:not(.live-full) #tvStage {
  flex: 1 1 auto;
  min-height: 0;
  height: auto;
  box-shadow: none;
  border-radius: 12px;
}
/* The containing box consumes each safe inset exactly once. Image sizing,
   hit testing, the edge rail and saved control positions share this box. */
body.touch-controls.tab-live.live-full:not(.kb-fit) #tvStage {
  --safe-width: calc(100vw - env(safe-area-inset-left, 0px) - env(safe-area-inset-right, 0px));
  --safe-height: calc(100dvh - env(safe-area-inset-top, 0px) - env(safe-area-inset-bottom, 0px));
  inset: env(safe-area-inset-top, 0px) env(safe-area-inset-right, 0px)
    env(safe-area-inset-bottom, 0px) env(safe-area-inset-left, 0px);
  width: auto;
  height: var(--safe-height);
  min-height: 0;
  margin-block: auto;
}
@media (orientation: landscape) and (min-aspect-ratio: 2/1) and (min-height: 320px) {
  /* On a wide, cut-out display a few pixels of height can leave both
     44px controls entirely outside the 1x picture. Limit the adjustment
     to 5% and fall back to horizontal controls on narrower displays. */
  body.touch-controls.tab-live.live-full:not(.kb-fit) #tvStage {
    max-height: max(calc(var(--safe-height) * .95),
      calc((var(--safe-width) - 99px) * var(--touch-source-aspect, 1)));
  }
}
body.touch-controls.tab-live #tvStage:not(.touch-flanks) #tvFloatBar {
  top: 6px;
}
body.touch-controls.tab-live #tvStage:not(.touch-flanks) #tvMouseCapsule {
  bottom: 10px;
}
body.touch-controls.tab-live #tvStage #tvPopover {
  top: 54px;
  right: 8px;
  max-width: calc(100% - 16px);
  max-height: calc(100% - 60px);
}
body.touch-controls.tab-live #tvStage.touch-flanks #tvPopover {
  top: 6px;
  right: 52px;
  max-width: calc(100% - 104px);
  max-height: calc(100% - 12px);
}
body.touch-controls.tab-live:not(.live-full) #tvHint {
  display: none;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar {
  flex-wrap: nowrap;
  overflow-x: auto;
  overscroll-behavior-x: contain;
  scrollbar-width: none;
  padding: 4px;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar > div {
  flex: none;
  flex-wrap: nowrap !important;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar :is(.mini-btn,.peer-sel) {
  min-height: 34px;
}
body.touch-controls.tab-live:not(.live-full) #toast {
  bottom: calc(74px + env(safe-area-inset-bottom));
}
body.touch-controls.tab-live #tvMouseCapsule {
  max-width: calc(100% - 10px);
  touch-action: none;
}
body.touch-controls.tab-live :is(.tv-pill-btn, .tv-cap-btn, .tv-ctx-btn) {
  min-height: 34px;
  touch-action: manipulation;
}
body.touch-controls.tab-live #tvFloatBar .tv-pill-btn {
  min-width: 34px;
}
body.touch-controls.tab-live #tvFloatBar .tv-pill-stat {
  flex: 0 1 auto;
  min-width: 40px;
  overflow: hidden;
  text-overflow: ellipsis;
}
body.touch-controls.tab-live #tvFloatBar #btnFloatMode {
  font-size: 11px;
}
body.touch-controls.tab-live :is(.tv-cap-btn, .tv-cap-wheel) {
  touch-action: none;
}
body.touch-controls.tab-live .tv-cap-btn.held-scroll {
  border-color: #29c6ec;
  background: #103c55;
  box-shadow: none;
}
body.touch-controls.tab-live #btnCapScrollMode {
  min-width: 41px;
  font-size: 11px;
}
body.touch-controls.tab-live .tv-cursor .cur-halo {
  box-shadow: none;
}
@media (min-width: 360px) and (orientation: portrait) {
  body.touch-controls.tab-live :is(.tv-cap-btn, .tv-cap-wheel, .tv-cap-grip, .tv-cap-fold) {
    min-width: 37px;
    height: 40px;
  }
  body.touch-controls.tab-live #btnCapScrollMode {
    min-width: 48px;
  }
}
@media (max-width: 359px) {
  body.touch-controls.tab-live #btnCapScrollMode {
    min-width: 36px;
    padding-inline: 3px;
  }
}
@media (orientation: landscape) and (max-height: 540px) {
  body.touch-controls.tab-live:not(.live-full) .wrap {
    display: grid;
    grid-template-columns: minmax(100px, 16%) minmax(0, 1fr);
    grid-template-rows: minmax(0, 1fr);
    padding-bottom: max(5px, env(safe-area-inset-bottom));
  }
  body.touch-controls.tab-live:not(.live-full) .topbar-row {
    display: flex;
    flex-direction: column;
    min-height: 0;
    min-width: 0;
    gap: 5px;
    background: none;
    padding: 0;
    border: 0;
    overflow-y: auto;
    scrollbar-width: none;
  }
  body.touch-controls.tab-live:not(.live-full) .hdr {
    display: flex;
    flex-direction: column;
    align-items: stretch;
    gap: 5px;
    width: 100%;
    padding: 6px;
    border-radius: 12px;
  }
  body.touch-controls.tab-live:not(.live-full) .brand {
    flex: none;
    max-width: 100%;
    gap: 5px;
  }
  body.touch-controls.tab-live:not(.live-full) :is(.brand .sub, .hub-link span, #peerPills) {
    display: none;
  }
  body.touch-controls.tab-live:not(.live-full) .hdr-acts {
    display: flex;
    gap: 4px;
    min-width: 0;
  }
  body.touch-controls.tab-live:not(.live-full) #peerSelect {
    display: block;
    min-width: 0;
    flex: 1;
    padding: 5px 3px;
  }
  body.touch-controls.tab-live:not(.live-full) #btnBackHub {
    padding: 6px;
  }
  body.touch-controls.tab-live:not(.live-full) .tabbar {
    position: static;
    inset: auto;
    display: flex;
    flex-direction: column;
    align-items: stretch;
    transform: none;
    margin: 0;
    padding: 4px;
    flex: 1 0 auto;
    gap: 3px;
    width: 100%;
    border-radius: 12px;
  }
  body.touch-controls.tab-live:not(.live-full) .tabbar .tbtn {
    flex: 1 0 36px;
    flex-direction: row;
    justify-content: flex-start;
    gap: 6px;
    padding: 6px;
    font-size: 11px;
  }
  body.touch-controls.tab-live:not(.live-full) #toast {
    bottom: max(7px, env(safe-area-inset-bottom));
  }
  body.touch-controls.tab-live:not(.live-full) #pane-live.active {
    display: grid;
    grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr);
    grid-template-rows: auto minmax(0, 1fr);
    grid-auto-rows: 0;
    gap: 5px;
  }
  body.touch-controls.tab-live:not(.live-full) #tvStage {
    grid-column: 1 / -1;
    grid-row: 2;
    height: 100%;
    min-width: 0;
  }
  body.touch-controls.tab-live:not(.live-full) #tvContextBar {
    padding: 3px 5px;
  }
}

/* Leave whole actions in view at rest. Within each row, a horizontal
   swipe reveals the next controls without dragging the remote desktop. */
body.touch-controls.tab-live:not(.live-full) #tvContextBar {
  display: grid;
  grid-template-rows: auto;
  grid-auto-flow: column;
  grid-auto-columns: calc((100% - 10px) / 3);
  align-items: center;
  gap: 5px;
  overscroll-behavior-x: contain;
  scroll-snap-type: x mandatory;
  scroll-padding-inline: 4px;
  padding-inline: 4px;
}
body.touch-controls.tab-live:not(.live-full) #tvCtxBtns {
  display: contents !important;
}
body.touch-controls.tab-live:not(.live-full) #tvContextBar :is(.tv-ctx-tag, .tv-ctx-btn) {
  min-width: 0;
  width: 100%;
  padding-inline: 4px;
  text-align: center;
  overflow: hidden;
  text-overflow: ellipsis;
  scroll-snap-align: start;
}
@media (min-width: 382px) and (orientation: portrait), (min-width: 948px) {
  body.touch-controls.tab-live:not(.live-full) #tvContextBar {
    grid-auto-columns: calc((100% - 15px) / 4);
  }
}
@media (min-width: 390px) and (orientation: portrait) {
  body.touch-controls.tab-live #tvMouseCapsule :is(.tv-cap-btn, .tv-cap-wheel, .tv-cap-grip, .tv-cap-fold) {
    min-width: 40px;
    height: 42px;
  }
  body.touch-controls.tab-live #tvMouseCapsule #btnCapScrollMode {
    min-width: 48px;
  }
  body.touch-controls.tab-live #tvFloatBar .tv-pill-btn {
    min-width: 36px;
    min-height: 36px;
  }
}
/* WebKit's native picker may paint white without changing our text
   colour. Keep the system picker and draw only the collapsed control. */
body.touch-controls.tab-live select.peer-sel {
  -webkit-appearance: none;
  appearance: none;
  color-scheme: dark;
  background-color: #131f31;
  color: #eef6ff;
  background-image: linear-gradient(45deg, transparent 50%, #9edbea 50%),
                    linear-gradient(135deg, #9edbea 50%, transparent 50%);
  background-position: right 10px center, right 6px center;
  background-size: 4px 4px;
  background-repeat: no-repeat;
  padding-right: 17px !important;
  min-height: 34px;
  text-overflow: ellipsis;
}
body.touch-controls.tab-live select.peer-sel:focus-visible {
  outline: 2px solid #67e8f9;
  outline-offset: -2px;
}
body.touch-controls.tab-live:not(.live-full) :is(.tv-inline-bar, #tvContextBar) {
  touch-action: pan-x;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar {
  display: grid;
  grid-template-rows: auto;
  grid-auto-flow: column;
  grid-auto-columns: calc((100% - 12px) / 4);
  gap: 4px !important;
  align-items: center;
  scroll-snap-type: x mandatory;
  padding-inline: 3px;
  scroll-padding-inline: 3px;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar > div {
  display: contents !important;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar :is(.mini-btn, .peer-sel) {
  min-width: 0;
  width: 100%;
  max-width: none;
  padding-inline: 3px !important;
  scroll-snap-align: start;
  text-overflow: ellipsis;
  overflow: hidden;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar select.peer-sel {
  padding-right: 16px !important;
}
body.touch-controls.tab-live:not(.live-full) .tv-inline-bar :is(#liveQuality, #liveInputMode,
                                                                #btnFitApp, #btnLiveStreamMode) {
  grid-column: span 2;
}
@media (max-width: 520px) {
  body.touch-controls.tab-live:not(.live-full) .tv-inline-bar {
    grid-template-columns: .96fr 1.12fr 1.12fr 1.04fr .94fr;
    gap: 3px !important;
  }
}
@media (min-width: 382px) and (max-width: 520px) {
  body.touch-controls.tab-live:not(.live-full) .tv-inline-bar {
    grid-template-columns: .96fr 1.12fr 1.95fr 1.04fr .94fr;
  }
}
@media (orientation: landscape) and (max-height: 540px) and (max-width: 700px) {
  body.touch-controls.tab-live:not(.live-full) #tvContextBar {
    grid-auto-columns: calc((100% - 5px) / 2);
  }
  body.touch-controls.tab-live:not(.live-full) .tv-inline-bar {
    grid-auto-columns: calc((100% - 8px) / 3);
  }
}
@media (orientation: landscape) and (max-width: 620px) {
  body.touch-controls.tab-live #tvStage:not(.touch-flanks) #tvFloatBar {
    gap: 3px;
    padding-inline: 4px;
  }
  body.touch-controls.tab-live #tvStage:not(.touch-flanks) #tvFloatBar .tv-pill-btn {
    padding-inline: 4px;
  }
  body.touch-controls.tab-live #tvStage:not(.touch-flanks) #tvFloatStat {
    display: none;
  }
}

/* Wide phones can put both toolbars in the unused side margins at 1x.
   Keep the original movable controls on screens without enough room. */
body.touch-controls.tab-live .touch-flanks #tvFloatBar {
  flex-direction: column;
  top: 50%;
  left: auto;
  right: 3px;
  transform: translateY(-50%);
  width: 44px;
  max-height: calc(100% - 10px);
  padding: 3px;
  gap: 3px;
  overflow-x: hidden;
  overflow-y: auto;
  overscroll-behavior: contain;
  touch-action: pan-y;
  border-radius: 22px;
}
body.touch-controls.tab-live .touch-flanks #tvFloatBar :is(.tv-pill-btn, #btnFloatMode) {
  flex: none;
  width: 36px;
  min-height: 36px;
  padding: 3px 0;
  font-size: 10.5px;
}
body.touch-controls.tab-live .touch-flanks #tvFloatBar .tv-pill-stat {
  display: none;
}
body.touch-controls.tab-live .touch-flanks #tvFloatBar :is(#btnFloatFull, #btnFloatMode, #btnFloatZoom, #btnFloatGear) {
  order: -2;
}
body.touch-controls.tab-live .touch-flanks #tvFloatBar #btnFloatCollapse {
  order: -1;
}
body.touch-controls.tab-live .touch-flanks #tvMouseCapsule {
  left: 3px;
  top: 50%;
  bottom: auto;
  transform: translateY(-50%);
  width: 44px;
  border-radius: 22px;
  padding: 3px;
  gap: 3px;
  flex-direction: column;
}
body.touch-controls.tab-live .touch-flanks #tvMouseCapsule .tv-cap-body {
  flex-direction: column;
  gap: 3px;
}
body.touch-controls.tab-live .touch-flanks #tvMouseCapsule :is(.tv-cap-btn, .tv-cap-wheel, #btnCapScrollMode) {
  min-width: 36px;
  width: 36px;
  height: 34px;
  padding: 0;
}
body.touch-controls.tab-live .touch-flanks #tvMouseCapsule :is(.tv-cap-grip, .tv-cap-fold) {
  width: 36px;
  height: 23px;
  min-height: 23px;
}
body.touch-controls.tab-live .touch-flanks #tvMouseCapsule :is(#btnCapScrUp, #btnCapScrDn) {
  display: none;
}

/* Reserve the visible part of the screen for the desktop while the system
   keyboard is shown. Neither the stage nor its pointer hit box may extend
   under the input row, even with an offset visual viewport. */
body.touch-controls.tab-live.kb-fit #pane-live #tvStage {
  position: fixed;
  z-index: 149;
  --kb-safe-top: max(var(--kb-top), env(safe-area-inset-top, 0px));
  inset: var(--kb-safe-top) env(safe-area-inset-right, 0px) auto env(safe-area-inset-left, 0px);
  width: auto;
  height: calc(var(--kb-height) + var(--kb-top) - var(--kb-safe-top));
  min-height: 0;
  border-radius: 0;
  margin: 0;
}
body.touch-controls.tab-live.kb-fit :is(#tvFloatBar, #tvEdgeNotch, #tvPopover, #tvKbHintChip) {
  display: none;
}
body.touch-controls.tab-live #tvKeyDrawer {
  padding: 5px max(5px, env(safe-area-inset-right)) 5px max(5px, env(safe-area-inset-left));
  background: #101d2e;
  backdrop-filter: none;
  -webkit-backdrop-filter: none;
  box-shadow: none;
}
body.touch-controls.tab-live #tvKeyDrawer .mini-btn {
  min-height: 36px;
  min-width: 36px;
  flex-shrink: 0;
  padding: 4px 7px;
  touch-action: manipulation;
  white-space: nowrap;
}
body.touch-controls.tab-live #tvKeyDrawer .tv-kb-strip {
  overscroll-behavior-x: contain;
  touch-action: pan-x;
}
body.touch-controls.tab-live #tvKeyDrawer #tvKeyInp {
  width: 0;
  min-width: 68px;
  padding: 7px;
}
body.touch-controls.tab-live #tvKeyDrawer.kb-wide {
  display: grid;
  width: 100vw;
  grid-template-columns: minmax(0, 3fr) minmax(0, 2fr);
  align-items: center;
}
body.touch-controls.tab-live #tvKeyDrawer.kb-wide .tv-photo-tray {
  grid-column: 1 / -1;
}
body.touch-controls.tab-live #tvKeyDrawer.kb-wide .tv-kb-strip {
  mask-image: linear-gradient(to right, black 95%, transparent);
}
@media (max-width: 370px) {
  body.touch-controls.tab-live #tvKeyDrawer .mini-btn {
    padding-inline: 4px;
  }
}
"""

TOUCH_MOTION_JS = r"""
  const touchLab = videoLab && isTouchDevice;
  document.body.classList.toggle('video-lab-touch', touchLab);
  const touchControlPage = touchLab && !document.documentElement.hasAttribute('data-view-preview');
  document.body.classList.toggle('touch-controls', touchControlPage);

  // Reserve the first-use default for Lab on a touch device. Existing
  // direct-drag and trackpad choices stay exactly as the operator left them.
  if (touchControlPage) {
    if (savedMode === null) $('liveInputMode').value = 'touch';
    const single = localStorage.getItem('ch_tv_finger_scroll');
    touchScrollMode = $('liveInputMode').value === 'touch' &&
      (single === '1' || (single === null && savedMode === null));
  }

  function rememberFingerScroll() {
    if (touchControlPage && $('liveInputMode').value === 'touch') {
      localStorage.setItem('ch_tv_finger_scroll', touchScrollMode ? '1' : '0');
    }
  }

  // Normalize velocities to CSS pixels per nominal 60 Hz interval. Mixing
  // raw deltas with that unit causes short flicks to vary with sample rate.
  const touchFrameMs = 1000 / 60;
  function touchTime(event) {
    const now = performance.now();
    const ts = event?.timeStamp;
    return Number.isFinite(ts) && ts > 0 && ts <= now + 2 && now - ts < 1000 ? ts : now;
  }

  function newGesture(x, y, ts) {
    return {x, y, originX: x, originY: y, ts, vx: 0, vy: 0, axis: null,
            trail: [{ts, x: 0, y: 0}]};
  }

  const touchFitTolerance = 1;  // CSS px per axis, including integer WebKit coordinates.
  function confirmsGlide(state, dx, dy, dt, maxGap = 180, tolerance = touchFitTolerance) {
    const path = state.trail;
    const previous = path[path.length - 1];
    if (dt <= 0 || dt > maxGap || path.length < 4 || previous.ts - path[0].ts < 60) return false;
    const matches = (axis, v, delta) => {
      if (!v && !delta) return true;
      if (v * delta <= 0) return false;
      // Compare the measured trajectory to the final point. A short release
      // interval amplifies WebKit's whole-pixel rounding, so fit across the
      // entire known segment. A fractional lift requires a tighter fit.
      const front = path[0];
      const slope = (previous[axis] - front[axis] + delta) / (previous.ts - front.ts + dt);
      return path.every(p => Math.abs(p[axis] - front[axis] - slope * (p.ts - front.ts)) <= tolerance);
    };
    return matches('x', state.vx, dx) && matches('y', state.vy, dy);
  }

  function releaseMotion(prior, dx, dy, ts) {
    const age = ts - prior.ts;
    const pending = prior.pendingGlide;
    if (pending) {
      // A long gap alone is a stop. Only an independent lift sample that
      // continues the measured speed and direction can disambiguate it.
      if (age <= 0 || age >= 72 || Math.hypot(dx, dy) < 2) return prior;
      const {vx, vy} = pending;
      const moving = (dx * vx + dy * vy) * touchFrameMs / (vx * vx + vy * vy);
      if (moving > 0 && moving >= age - 18 && moving <= age + 2 &&
          confirmsGlide(pending, dx, dy, moving)) {
        return {...prior, vx, vy, ts: prior.ts + Math.min(age, moving), pendingGlide: null};
      }
      return prior;
    }
    if (dx * prior.vx + dy * prior.vy < 0) return newGesture(prior.x + dx, prior.y + dy, ts);
    // A coalesced endpoint may confirm existing speed. It cannot create
    // momentum, accelerate the measured velocity or undo a deliberate hold.
    if (age <= 18 || age > 180) return prior;
    const track = prior.coalesced ? {...prior, trail: prior.coalesced} : prior;
    if (age < 72 && confirmsGlide(track, dx, dy, age)) return {...prior, ts};
    // A short lift (up to two 60 Hz ticks) can contain both travel and
    // rest. Longer lifts need a preceding merged event or a backlog
    // that delivered the last move and lift together. Use device time
    // for speed and braking in either case. Count only projected motion,
    // preserving the rest of the interval as the user's braking time.
    // Some WebViews retain fractional coordinates at lift. Accept more
    // than half a pixel only on a straight, precisely sampled axis. Do not
    // reinterpret integer rounding, small jitter or two diagonal deltas.
    const distance = Math.max(Math.abs(dx), Math.abs(dy));
    const resolved = distance > touchFitTolerance;
    const fractional = !resolved && distance > .5 && !Number.isInteger(distance) &&
      (dx === 0 || dy === 0) && age <= 2 * touchFrameMs &&
      track.trail.some(p => !Number.isInteger(dx ? p.x : p.y));
    // A delayed WebView can batch two handlers one tick apart even
    // though the device recorded several ticks of motion. The previous
    // move must still have been waiting at the time of lift. Never
    // infer a backlog from a small displacement or a slow release alone.
    const dispatchGap = performance.now() - prior.dispatchedAt;
    const batched = distance >= 2 && age > 2 * touchFrameMs &&
      prior.dispatchedAt >= ts - 2 && dispatchGap >= 0 && dispatchGap <= touchFrameMs;
    if (age >= 72) {
      // A long interval is a stop unless delivery overlapped the lift
      // and there is enough measured motion for a full velocity fit.
      // Use only the extra distance actually reported at lift. The
      // remaining device time still attenuates or cancels the fling.
      if (!batched || !prior.glideTrail || Math.hypot(dx, dy) < 12) return prior;
      const speed2 = prior.vx * prior.vx + prior.vy * prior.vy;
      if (!speed2) return prior;
      const moving = (dx * prior.vx + dy * prior.vy) * touchFrameMs / speed2;
      if (moving < 60 || moving > age + 2 || age - moving >= 72) return prior;
      const history = {...prior, trail: prior.glideTrail};
      return confirmsGlide(history, dx, dy, moving)
        ? {...prior, ts: prior.ts + Math.min(moving, age)} : prior;
    }
    if (fractional || (resolved && (age <= 2 * touchFrameMs || prior.coalesced || batched))) {
      const speed2 = prior.vx * prior.vx + prior.vy * prior.vy;
      if (!speed2) return prior;
      const moving = (dx * prior.vx + dy * prior.vy) * touchFrameMs / speed2;
      // Limit fractional compensation to a quarter-frame. A slow stop
      // cannot turn this correction into an extra fling.
      const tolerance = fractional ? .125 : touchFitTolerance;
      if (moving > 0 && moving < age && (!fractional || moving <= touchFrameMs / 4) &&
          confirmsGlide(track, dx, dy, moving, 180, tolerance)) {
        return {...prior, ts: prior.ts + moving};
      }
    }
    return prior;
  }

  function sampleGesture(state, x, y, ts, scroll = false) {
    let dx = x - state.x, dy = y - state.y;
    if (dx === 0 && dy === 0) return null;
    const dt = Math.max(2, ts - state.ts);
    // A deliberate diagonal stays diagonal. For a nearly vertical flick,
    // reject finger wobble, unlocking when the other direction dominates.
    if (scroll) {
      const ax = Math.abs(x - state.originX), ay = Math.abs(y - state.originY);
      if (!state.axis && Math.max(ax, ay) >= 4) {
        state.axis = ay > 3 * ax ? 'y' : ax > 3 * ay ? 'x' : 'both';
      }
      if ((state.axis === 'y' && Math.abs(dx) > Math.max(3, 1.6 * Math.abs(dy))) ||
          (state.axis === 'x' && Math.abs(dy) > Math.max(3, 1.6 * Math.abs(dx)))) state.axis = 'both';
      if (state.axis === 'x') dy = 0;
      if (state.axis === 'y') dx = 0;
    }
    // Keep only the recent, axis-filtered drag. Dwell, direction changes
    // and duplicate timestamps must not donate old speed to the release.
    const path = state.trail;
    // Android can coalesce the last several touchmoves. A large time
    // gap is normally a hold. Carry speed across it only if the measured
    // displacement confirms the previous straight, steady trajectory.
    const verified = scroll && dt > 42 && confirmsGlide(state, dx, dy, dt);
    // Sparse WebView input may leave fewer than four points in the
    // velocity window. Keep a separate, bounded sequence of actual
    // displacements for checking a gap. Never synthesize points or use
    // this longer history to calculate the release velocity.
    const proof = state.glideTrail;
    const short = path.length < 4 || state.ts - path[0].ts < 60;
    const bridged = !verified && scroll && path.length && short && proof &&
      dt > 42 && dt <= 180 && Math.hypot(dx, dy) >= 12 &&
      confirmsGlide({...state, trail: proof}, dx, dy, dt);
    const confirmed = verified || bridged;
    const restart = ts <= state.ts || dx * state.vx < 0 || dy * state.vy < 0;
    // A release is projected on a shallow copy with an empty trail. It
    // must never append a synthetic move to the original evidence.
    if (scroll && path.length) {
      const samples = proof || [path[path.length - 1]];
      state.glideTrail = samples;
      if (restart || dt > 180) samples.length = 0;
      const last = samples[samples.length - 1];
      samples.push({ts, x: (last?.x || 0) + dx, y: (last?.y || 0) + dy});
      while (samples.length > 24 || ts - samples[0].ts > 240) samples.shift();
    }
    state.pendingGlide = null;
    if (scroll && dt > 180 && dt <= 240 && Math.hypot(dx, dy) >= 12 &&
        confirmsGlide(state, dx, dy, dt, 240)) {
      // Android can merge several moves even while the finger is down.
      // Keep the evidence for one lift, never as an active velocity.
      const last = path[path.length - 1];
      const trail = path.slice(-23);
      trail.push({ts, x: last.x + dx, y: last.y + dy});
      state.pendingGlide = {trail, vx: dx * touchFrameMs / dt, vy: dy * touchFrameMs / dt};
    }
    if (restart || (dt > 42 && !confirmed)) {
      path.length = 0;
      if (ts > state.ts && dt <= 42) path.push({ts: state.ts, x: 0, y: 0});
    }
    const end = path[path.length - 1];
    path.push({ts, x: (end?.x || 0) + dx, y: (end?.y || 0) + dy});
    // A verified gap can use up the 100 ms window. Keep its evidence for
    // the next lift only. Never fit velocity across older, rounded samples.
    state.coalesced = confirmed ? path.slice(-24) : null;
    while (path.length > 24 || ts - path[0].ts > 100.01) path.shift();
    state.x = x;
    state.y = y;
    const mix = Math.exp(-dt / 23);
    const velocity = (previous, delta) => {
      const instant = delta * touchFrameMs / dt;
      if (dt > 84) return confirmed ? instant : 0;
      if (instant * previous < 0) previous = 0;
      return previous * mix + instant * (1 - mix);
    };
    state.vx = velocity(state.vx, dx);
    state.vy = velocity(state.vy, dy);
    if (scroll) state.dispatchedAt = performance.now();
    state.ts = ts;
    return {dx, dy};
  }

  function steadySpeed(path, axis, recent) {
    // Integer touch coordinates alternate between e.g. 7 and 8 CSS px.
    // Fit displacement over time once, at release. Keep the responsive
    // exponential estimate for short, curved or accelerating movements.
    if (!recent || path.length < 4 || path[path.length - 1].ts - path[0].ts < 60) return recent;
    let time = 0, position = 0;
    for (const p of path) {
      time += p.ts - path[0].ts;
      position += p[axis];
    }
    time /= path.length;
    position /= path.length;
    let covariance = 0, variance = 0;
    for (const p of path) {
      const dt = p.ts - path[0].ts - time;
      covariance += dt * (p[axis] - position);
      variance += dt * dt;
    }
    if (!variance) return recent;
    const slope = covariance / variance;
    const speed = slope * touchFrameMs;
    if (speed * recent <= 0 || Math.abs(speed - recent) > .5) return recent;
    for (const p of path) {
      const expected = position + slope * (p.ts - path[0].ts - time);
      if (Math.abs(p[axis] - expected) > .85) return recent;
    }
    return speed;
  }

  function releaseVelocity(state, ts) {
    const age = Math.max(0, ts - state.ts);
    const remaining = Math.max(0, Math.min(1, (72 - age) / 54));
    const value = (axis, recent) => {
      if (Math.abs(recent * remaining) < .8) return 0;
      const v = steadySpeed(state.trail, axis, recent) * remaining;
      return Math.abs(v) < .8 ? 0 : Math.max(-38, Math.min(38, v));
    };
    return {vx: value('x', state.vx), vy: value('y', state.vy)};
  }

  function stagePan(offset, viewport, origin, extent, zoom) {
    if (extent * zoom <= viewport) return (viewport - extent * zoom) / 2 - origin * zoom;
    return Math.max(viewport - (origin + extent) * zoom, Math.min(-origin * zoom, offset));
  }

  function currentViewportFocus() {
    if (!touchLab || viewZoom <= 1 || mBaseW <= 1 || mBaseH <= 1) return null;
    // Keep the same normalized desktop location under the viewport center.
    return {
      width: mBaseW, height: mBaseH, left: mBaseLeft, top: mBaseTop,
      rx: ((mStageW * .5 - viewPanX) / viewZoom - mBaseLeft) / mBaseW,
      ry: ((mStageH * .5 - viewPanY) / viewZoom - mBaseTop) / mBaseH,
    };
  }

  function restoreViewportFocus(focus) {
    if (!focus) return;
    if (focus.width === mBaseW && focus.height === mBaseH &&
        focus.left === mBaseLeft && focus.top === mBaseTop) return;
    animTarget = null;
    const x = mStageW * .5 - (mBaseLeft + mBaseW * focus.rx) * viewZoom;
    const y = mStageH * .5 - (mBaseTop + mBaseH * focus.ry) * viewZoom;
    const c = clampPanFor(viewZoom, x, y);
    viewPanX = c.px;
    viewPanY = c.py;
    velPanX = velPanY = 0;
  }

  function clampCapsule(x, y, width, height, stageWidth, stageHeight) {
    // Leave the full handle and the settings/exit buttons accessible
    // after a drag, a fold, a rotation or a keyboard resize.
    const flank = tvStage.classList.contains('touch-flanks');
    const bar = $('tvFloatBar');
    const top = flank ? 5 : Math.max(52, (bar?.offsetHeight || 0) + 10);
    const right = flank ? Math.max(50, (bar?.offsetWidth || 0) + 6) : 5;
    return {
      x: Math.max(5, Math.min(stageWidth - width - right, x)),
      y: Math.max(top, Math.min(stageHeight - height - 5, y)),
    };
  }

  function keepControlsOnScreen() {
    const cap = $('tvMouseCapsule');
    if (!cap || !cap.style.left || cap.classList.contains('hidden')) return;
    const width = cap.offsetWidth, height = cap.offsetHeight;
    if (!width || !height) return;
    const {x, y} = clampCapsule(parseFloat(cap.style.left), parseFloat(cap.style.top),
      width, height, mStageW, mStageH);
    cap.style.left = x + 'px';
    cap.style.top = y + 'px';
  }

  let lastTouchRelease = null;
  if (touchLab) {
    // A touch can generate a delayed compatibility mouse hover after the
    // tapped overlay disappears. WebKit retargets it to the desktop beneath
    // the overlay. Match the exact release position, never real mouse drags.
    window.addEventListener('touchend', (event) => {
      const finger = event.changedTouches[0];
      if (finger) lastTouchRelease = {
        x: finger.clientX, y: finger.clientY, at: performance.now(),
      };
    }, {capture: true, passive: true});
    window.addEventListener('pointerdown', (event) => {
      if (event.pointerType === 'mouse') lastTouchRelease = null;
    }, {capture: true, passive: true});
  }

  function isTouchHover(event) {
    const release = lastTouchRelease;
    if (!release || event.pointerType !== 'mouse' || event.buttons) return false;
    if (performance.now() - release.at < 800 &&
        Math.abs(event.clientX - release.x) <= 1 && Math.abs(event.clientY - release.y) <= 1) return true;
    lastTouchRelease = null;
    return false;
  }

  let keyboardView = null;

  function positionKeyTools(wide) {
    const strip = tvKeyDrawer.querySelector('.tv-kb-strip');
    const tools = [$('btnTvCam'), $('btnTvPaste')];
    const compact = window.innerWidth < 450 || wide;
    if (compact && !strip.contains(tools[0])) strip.prepend(...tools);
    if (!compact && strip.contains(tools[0])) $('btnTvSendEnter').before(...tools);
    tvKeyDrawer.classList.toggle('kb-wide', wide);
  }

  function captureKeyboardView() {
    // Android may change the layout viewport before the first resize
    // callback. Capture the text scale and focal point before focusing.
    syncStageBoxFast();
    return {
      focus: currentViewportFocus(), z: viewZoom, px: viewPanX, py: viewPanY,
      width: mBaseW * viewZoom,
    };
  }

  function visibleKeyboardHeight(height, offset) {
    const rect = navigator.virtualKeyboard?.boundingRect;
    if (!rect || rect.height < 90 || rect.width < window.innerWidth * .7 ||
        rect.bottom < window.innerHeight - 2 || rect.top < offset + 90) return height;
    // A browser might publish both the keyboard rect and a reduced
    // visual viewport. Intersect the two instead of subtracting twice.
    return Math.min(height, rect.top - offset);
  }

  function fitKeyboardStage(top, bottom) {
    const style = document.body.style;
    const height = Math.floor(bottom - top);
    if (height < 10) return;
    const stamp = [window.innerWidth, top, height].join('/');
    if (keyboardView?.stamp === stamp) return;
    if (!keyboardView) {
      const original = kbSession && Math.abs(kbSession.width - window.innerWidth) < 40
        ? kbSession.view : null;
      keyboardView = original ? {...original} : captureKeyboardView();
      stopTouchSession();
    }
    keyboardView.stamp = stamp;
    style.setProperty('--kb-top', top + 'px');
    style.setProperty('--kb-height', height + 'px');
    document.body.classList.add('kb-fit');
    refreshStageMetrics();
    // Keep the text at its previous size where possible, centring the
    // current target on small landscape screens instead of shrinking it.
    const z = Math.max(1, keyboardView.width / Math.max(1, mBaseW));
    const rx = (cursorX - liveRect.left) / Math.max(1, liveRect.width);
    const ry = (cursorY - liveRect.top) / Math.max(1, liveRect.height);
    const zoom = Math.min(5, z);
    const c = clampPanFor(zoom, mStageW * .5 - (mBaseLeft + mBaseW * rx) * zoom,
      mStageH * .5 - (mBaseTop + mBaseH * ry) * zoom);
    animTarget = null;
    viewZoom = c.z;
    viewPanX = c.px;
    viewPanY = c.py;
  }

  function restoreKeyboardStage() {
    if (!touchLab) return;
    tvKeyDrawer.classList.remove('kb-wide');
    if (!keyboardView) return;
    const previous = keyboardView;
    keyboardView = null;
    document.body.classList.remove('kb-fit');
    document.body.style.removeProperty('--kb-top');
    document.body.style.removeProperty('--kb-height');
    stopTouchMotion();
    refreshStageMetrics();
    viewZoom = previous.z;
    viewPanX = previous.px;
    viewPanY = previous.py;
    animTarget = null;
    restoreViewportFocus(previous.focus);
    keepControlsOnScreen();
  }

  function watchTouchViewport() {
    if (!touchLab) return;
    const media = window.matchMedia('(orientation: landscape)');
    const rotate = () => {
      // A finger that started in the old coordinate system must lift before
      // it can drag, click, or start momentum in the new one.
      stopTouchSession();
      if (document.body.classList.contains('live-full')) wakeFloatBar();
      syncToolbarLabels();
      if (isKeyDrawerOpen()) syncKeyboardViewport();
      refreshStageMetrics();
      keepControlsOnScreen();
    };
    if (media.addEventListener) media.addEventListener('change', rotate);
    else media.addListener(rotate);
    if (typeof ResizeObserver === 'function') {
      const observer = new ResizeObserver(() => {
        if (activeTab !== 'live') return;
        syncStageBoxFast();
        keepControlsOnScreen();
      });
      observer.observe(tvStage);
      const cap = $('tvMouseCapsule');
      if (cap) observer.observe(cap);
    }
  }

  function beginLocalPan(finger, stamp) {
    tStart = null;
    twoState = {
      moved: true, mode: 'pan',
      motion: newGesture(finger.clientX, finger.clientY, stamp),
      remaining: {id: finger.identifier},
    };
    trackContacts(twoState, [finger]);
  }

  function touchPointInImage(x, y) {
    const bx = (x - mStageLeft - viewPanX) / viewZoom;
    const by = (y - mStageTop - viewPanY) / viewZoom;
    return bx >= mBaseLeft && bx < mBaseLeft + mBaseW && by >= mBaseTop && by < mBaseTop + mBaseH;
  }

  function cancelMoveTail() {
    if (wsMoveTailTimer) clearTimeout(wsMoveTailTimer);
    wsMoveTailTimer = null;
    pendingMove = null;
  }

  // One direction and one scale for drag and kinetic motion. The negotiated
  // Wayland packet carries display distances; the legacy packet carries
  // wheel units. A reconnect must never reinterpret an old accumulator.
  let smoothPixelMode = -1;
  let axisSocket = null;
  const axisPreference = new Map();
  const axisOption = $('tvScrollUnits');
  const axisPacket = new DataView(new ArrayBuffer(10));

  function setAxisSocket(socket) {
    axisSocket = socket;
    const enabled = Boolean(socket && touchLab && !viewOnlyMode);
    $('tvScrollUnitsRow').classList.toggle('hidden', !enabled);
    axisOption.disabled = !enabled;
    if (enabled) axisOption.value = axisPreference.get(currentPeer) || 'text';
  }

  axisOption.addEventListener('change', () => {
    if (!axisSocket || axisSocket !== liveWs || viewOnlyMode || !touchLab) return;
    if (!['text', 'gtk4', 'pixels', 'legacy'].includes(axisOption.value)) return;
    stopTouchSession();
    axisPreference.set(currentPeer, axisOption.value);
  });

  function queueFingerScroll(dy, dx, target) {
    if (touchLab && axisSocket && axisSocket === liveWs && axisOption.value !== 'legacy') {
      // Project each axis independently. At high zoom a finger may move
      // less than a monitor pixel. Keep the remainder through the gesture.
      const sx = liveRect.width / Math.max(1, mBaseW * viewZoom);
      const sy = liveRect.height / Math.max(1, mBaseH * viewZoom);
      // GTK 4.22 GtkScrolledWindow multiplies SURFACE input by 2.5
      // (MAGIC_SCROLL_FACTOR). Correct before rounding so small movements
      // and the tail of a fling retain exactly the same physical scale.
      const profile = axisOption.value;
      const units = profile === 'gtk4' ? 16 / 2.5 : 16;
      const surface = profile === 'pixels' || profile === 'gtk4';
      queueSmoothScroll(dy * sy * units, -dx * sx * units, target, surface ? 1 : 0);
      return;
    }
    const gain = _scrollGain();
    queueSmoothScroll(dy * gain, -dx * gain * .85, target);
  }

  function sendPixelScroll(dx, dy, point, mode) {
    const ws = axisSocket;
    if (!ws || ws !== liveWs || ws.readyState !== WebSocket.OPEN ||
        (mode !== 0 && mode !== 1) || !canSendTouchPointer()) return;
    const coord = value => Math.max(-32767, Math.min(32767, Math.round(value)));
    axisPacket.setUint8(0, 0x05);
    axisPacket.setUint8(1, mode);
    axisPacket.setInt16(2, dx);
    axisPacket.setInt16(4, dy);
    axisPacket.setInt16(6, point ? coord(point.x) : -32768);
    axisPacket.setInt16(8, point ? coord(point.y) : -32768);
    ws.send(axisPacket.buffer);
  }

  let momentumTarget = null;
  let momentumSession = null;

  function endTouchFling() {
    if (momentumSession) clearTimeout(momentumSession.timer);
    momentumTarget = momentumSession = null;
    scrollVelV = scrollVelH = 0;
  }

  function advanceTouchFling(frameStamp) {
    const session = momentumSession;
    const now = performance.now();
    // A responsive page can miss a compositor callback. A suspended page
    // cannot run either callback. Never replay motion across suspension.
    if (!session || session.generation !== wsSessionGen || session.peer !== currentPeer ||
        !canSendTouchPointer() || heldTouchButtons.size || dragLocked ||
        now < session.lastDispatch - 2 || now - session.lastDispatch > 180 ||
        now - session.lastFrame > 240) {
      stopTouchMotion();
      return false;
    }
    session.lastDispatch = now;
    if (frameStamp !== null) session.lastFrame = now;
    // Timer time can overtake the timestamp of a delayed presentation.
    // Only advance the unseen portion, never integrate an interval twice.
    const stamp = frameStamp === null ? now : Math.min(now, frameStamp);
    const dt = stamp - session.integratedTo;
    if (dt <= 0) return true;
    session.integratedTo = stamp;
    if (advanceScroll(Math.min(2, dt / touchFrameMs))) return true;
    endTouchFling();
    return false;
  }

  function watchTouchFling(session) {
    if (momentumSession !== session) return;
    const wait = 40 - (performance.now() - session.lastFrame);
    // A single timer per glide, independent of refresh rate. It never
    // draws video, changes rAF ownership or sends an extra gesture.
    if (wait <= 0 && !advanceTouchFling(null)) return;
    session.timer = setTimeout(watchTouchFling, Math.ceil(wait > 0 ? wait : touchFrameMs), session);
  }

  function stopTouchMotion() {
    endTouchFling();
    velPanX = velPanY = 0;
    scrollTickAcc = 0;
    scrollPredY = 0;
    if (smoothScrTimer) clearTimeout(smoothScrTimer);
    smoothScrTimer = null;
    smoothScrAccV = smoothScrAccH = 0;
    smoothPixelMode = -1;
    smoothScrPt = null;
    lastSmoothScrTs = -Infinity;
  }

  function startTouchFling(state, ts, target, direction = 1) {
    if (!state || !liveRunning || viewOnlyMode || document.hidden) return;
    const {vx, vy} = releaseVelocity(state, ts);
    if (!vx && !vy) return;
    // The device timestamps the lift, but a busy WebView may deliver it
    // considerably later. Reject a stale lift on its own. Measure the
    // first rendering pause from this handler, just like later callbacks.
    const dispatched = performance.now();
    if (dispatched - ts > 180) return;
    endTouchFling();
    momentumTarget = target;
    momentumSession = {
      peer: currentPeer, generation: wsSessionGen, lastDispatch: dispatched,
      lastFrame: dispatched, integratedTo: dispatched, timer: null,
    };
    watchTouchFling(momentumSession);
    scrollVelV = direction * vy;
    scrollVelH = direction * vx;
    lastPhysicsTs = dispatched;
    scheduleRaf();
  }

  function applyScrollMotion(state, x, y, ts, target, direction = 1) {
    const delta = sampleGesture(state, x, y, ts, true);
    if (!delta) return;
    queueFingerScroll(delta.dy * direction, delta.dx * direction, target);
  }

  function localPan(dx, dy) {
    if (roiActive) clearRetinaOverlay();
    const c = clampPanFor(viewZoom, viewPanX + dx, viewPanY + dy);
    viewPanX = c.px;
    viewPanY = c.py;
    viewDirty = cursorDirty = true;
    scheduleRaf();
  }

  // State for the two-finger context-menu shortcut belongs to this document
  // and session. A second quick tap zooms without clicking the remote host.
  let pendingContextTap = null;
  let suppressUntilLift = false;
  const extraTouchStops = new Set();
  const heldTouchButtons = new Set();

  function canSendTouchPointer(releasing = false) {
    if (viewOnlyMode || !liveRunning || (!releasing && (document.hidden || activeTab !== 'live'))) return false;
    // Allow an explicit release on blur before the old connection closes.
    // A stopped/reconnecting socket must not turn input into independent POSTs.
    return liveMode === 'turbo' || liveMode === 'mjpeg' || _wsReady();
  }

  function beginButtonMove(button) {
    if (!canSendTouchPointer() || dragLocked || tDirectDragging || tDoubleHoldDragging) return false;
    stopTouchMotion();
    cancelContextTap();
    if (stageTap) stageTap.eligible = false;
    lastTapTs = 0;
    tPendingDoubleDrag = false;
    if (tStart) {
      if (tStart.scrollOnly) {
        // A second thumb can take over while a swipe is in progress.
        // Start dragging at the last measured point, without replaying it.
        const last = tStart.motion;
        tStart.scrollOnly = false;
        tStart.x = tStart.curX = last.x;
        tStart.y = tStart.curY = last.y;
        trackPrev = {x: last.x, y: last.y};
        trackPrevTs = last.ts;
        trackSmoothV = 0;
        tMoved = false;
      }
      tStart.buttonMove = true;
      for (const key of ['ringTid', 'loupeTid', 'holdDragTid']) {
        if (tStart[key]) clearTimeout(tStart[key]);
        tStart[key] = null;
      }
      if (tLongTimer) clearTimeout(tLongTimer);
      tLongTimer = null;
      hideLongRing();
      hideTouchLoupe();
    }
    heldTouchButtons.add(button);
    return true;
  }

  function finishTouchButton(owner, event, release) {
    event.preventDefault();
    event.stopPropagation();
    if (touchLab && (owner === 'mouse' ||
        Array.from(event.touches).some(t => t.identifier === owner))) return;
    release();
  }

  function samePointerSession(state) {
    return state.generation === wsSessionGen && state.peer === currentPeer &&
           state.mode === $('liveInputMode').value;
  }

  function acceptPointerContact(state, contact, stamp) {
    if (!contact || contact.identifier !== state.id || !Number.isFinite(contact.clientX) ||
        !Number.isFinite(contact.clientY) || !samePointerSession(state) ||
        !canSendTouchPointer() || stamp < state.pointerTs) return false;
    state.pointerTs = stamp;
    return true;
  }

  function finishPointerContact(state, event) {
    // The last coordinate can arrive only on touchend. Feed it through
    // exactly the same dead zone, zoom and acceleration as a touchmove.
    const lifted = getStageTouches(event.changedTouches);
    const stamp = touchTime(event);
    if (lifted.length !== 1 || !acceptPointerContact(state, lifted[0], stamp)) return false;
    if (tLongFired) return true;
    const t = lifted[0];
    const x = state.mode === 'trackpad' ? trackPrev?.x : state.curX;
    const y = state.mode === 'trackpad' ? trackPrev?.y : state.curY;
    if (t.clientX !== x || t.clientY !== y) {
      moveTouchPointer(t, stamp, Math.hypot(t.clientX - state.x, t.clientY - state.y));
    }
    return true;
  }

  function cancelContextTap() {
    if (pendingContextTap) clearTimeout(pendingContextTap.timer);
    pendingContextTap = null;
  }

  function touchTarget(x, y) {
    if ($('liveInputMode').value !== 'touch') return null;
    const cx = x + mStageLeft, cy = y + mStageTop;
    return touchPointInImage(cx, cy) ? clientToDesktop(cx, cy) : null;
  }

  // The wheel and the edge rail scroll in the opposite direction from
  // a gesture on the image. Use the same end-only displacement rule.
  function finishScrollControl(state, event, finish, verticalOnly = false) {
    if (!state || state.tid === null) return;
    const lifted = Array.from(event.changedTouches).filter(t => t.identifier === state.tid);
    const stamp = touchTime(event);
    if (!touchLab) {
      if (lifted.length) finish(false, stamp);
      return;
    }
    const active = Array.from(event.touches).some(t => t.identifier === state.tid);
    if (active && !lifted.length) return;
    const last = lifted[0];
    const motion = state.motion;
    if (active || lifted.length !== 1 || !canSendTouchPointer() ||
        state.peer !== currentPeer || state.generation !== wsSessionGen ||
        !Number.isFinite(last.clientX) || !Number.isFinite(last.clientY) || stamp < motion.ts) {
      finish(true);
      return;
    }
    const x = verticalOnly ? 0 : last.clientX;
    const y = last.clientY;
    if (verticalOnly || state.moved || Math.hypot(x - motion.originX, y - motion.originY) >= 4) {
      state.moved = true;
      const delta = sampleGesture({...motion, trail: []}, x, y, stamp, true);
      if (delta) {
        queueFingerScroll(-delta.dy, -delta.dx, null);
        state.motion = releaseMotion(motion, delta.dx, delta.dy, stamp);
      }
    }
    finish(false, stamp);
  }

  function finishFingerScroll(state, event, moved) {
    // Some taps and short swipes deliver the last position only at lift.
    // There is no longer an active touch, so match the removed contact.
    if (!canSendTouchPointer() || !state.motion || dragLocked || heldTouchButtons.size ||
        state.generation !== wsSessionGen || state.peer !== currentPeer ||
        event.changedTouches.length !== 1) return false;
    const release = event.changedTouches[0];
    const {clientX: x, clientY: y} = release;
    const ts = touchTime(event);
    const motion = state.motion;
    const age = ts - motion.ts;
    if (release.identifier !== state.id || !Number.isFinite(x) || !Number.isFinite(y) ||
        age < 0) return false;

    if (!moved && Math.hypot(x - state.x, y - state.y) < 3) {
      // A tap to brake must never select. Recheck the original point because
      // the image can rotate, zoom or change monitors during the contact.
      if (!state.selectable || !state.target || !touchScrollMode || age > 350 ||
          $('liveInputMode').value !== 'touch' || !touchPointInImage(x, y)) return false;
      const point = touchTarget(state.x - mStageLeft, state.y - mStageTop);
      return Boolean(point && point.x === state.target.x && point.y === state.target.y);
    }

    // Preserve the measured displacement once, including the part that
    // missed touchmove. A single lift sample cannot establish velocity or
    // restart momentum after a hold. Use the existing filtered trajectory.
    const dx = x - motion.x, dy = y - motion.y;
    let releaseState = motion;
    if (dx || dy) {
      if (!moved && (!state.target && $('liveInputMode').value === 'touch' ||
                     !touchPointInImage(x, y))) return false;
      const last = {...motion, trail: []};
      const delta = sampleGesture(last, x, y, ts, true);
      queueFingerScroll(delta.dy, delta.dx, state.target);
      releaseState = releaseMotion(motion, delta.dx, delta.dy, ts);
    }
    if (moved) startTouchFling(releaseState, ts, state.target);
    return false;
  }

  function queueContextTap(state, stamp) {
    const x = state.startMx, y = state.startMy;
    const earlier = state.tap.earlier;
    cancelContextTap();
    // Compare the first lift and the next pair's landing on the
    // device clock. The second lift only decides whether the contact
    // was a tap. A slower release must not turn zoom into a right click.
    const interval = earlier ? state.tap.pairedAt - earlier.time : Infinity;
    if (interval >= 0 && interval < 300 &&
        earlier.generation === wsSessionGen && earlier.peer === currentPeer &&
        Math.hypot(earlier.x - x, earlier.y - y) < 46) {
      zoomAroundStagePoint(viewZoom > 1.2 ? 1 : 2.4, x, y, true);
      return;
    }
    if (viewOnlyMode || document.hidden) {
      // Retain the local double-tap shortcut in a view-only session.
      if (!document.hidden) pendingContextTap = {time: stamp, x, y, generation: wsSessionGen, peer: currentPeer};
      return;
    }
    const point = touchTarget(x, y);
    if (!point && $('liveInputMode').value === 'touch') return;
    const p = point || {x: cursorX, y: cursorY};
    const tap = {time: stamp, x, y, generation: wsSessionGen, peer: currentPeer};
    pendingContextTap = tap;
    tap.timer = setTimeout(() => {
      if (pendingContextTap !== tap) return;
      pendingContextTap = null;
      if (!canSendTouchPointer() || dragLocked || heldTouchButtons.size || stageTap ||
          wsSessionGen !== tap.generation || currentPeer !== tap.peer || twoState || threeState) return;
      pulseCursorTap(10);
      const where = desktopToStageFast(p.x, p.y);
      showRipple(where.x, where.y, true);
      sendInputFast({op: 'click', x: p.x, y: p.y, button: 'right'});
    }, 300);
  }

  function handlePairMotion(state, x, y, dist, ts) {
    const separation = Math.abs(dist - state.dist);
    const travel = Math.hypot(x - state.startMx, y - state.startMy);
    const pinchThreshold = Math.min(10, Math.max(4, state.dist * .055));
    if (state.mode === 'detect') {
      if (separation >= pinchThreshold && separation > travel * .55) {
        state.mode = 'pinch';
      } else if (travel >= 4) {
        state.mode = viewZoom > 1.06 || viewOnlyMode ? 'pan' : 'scroll';
      } else {
        return;
      }
    } else if (state.mode !== 'pinch' && separation > Math.max(pinchThreshold * 2, travel * .65)) {
      // Re-anchor a pinch that began as a parallel translation. Applying the
      // original pan a second time would make the image jump under the hands.
      state.mode = 'pinch';
      state.startMx = state.motion.x;
      state.startMy = state.motion.y;
      state.panX0 = viewPanX;
      state.panY0 = viewPanY;
      state.zoom0 = viewZoom;
      state.motion = newGesture(x, y, ts);
      stopTouchMotion();
    }
    state.moved = true;
    cancelContextTap();
    if (state.mode === 'scroll') {
      applyScrollMotion(state.motion, x, y, ts, state.target);
      return;
    }
    const delta = sampleGesture(state.motion, x, y, ts);
    if (state.mode === 'pan') {
      if (delta) localPan(delta.dx, delta.dy);
      return;
    }
    if (roiActive) clearRetinaOverlay();
    const scale = Math.max(1, Math.min(5, state.zoom0 * dist / state.dist));
    const ratio = scale / state.zoom0;
    const bound = clampPanFor(scale,
      x - (state.startMx - state.panX0) * ratio,
      y - (state.startMy - state.panY0) * ratio);
    viewZoom = bound.z;
    viewPanX = bound.px;
    viewPanY = bound.py;
    viewDirty = cursorDirty = true;
    scheduleRaf();
  }

  // The click decision spans the whole contact sequence, including the
  // time before the second finger lands. Motion can switch from scrolling
  // to pinching or panning without re-arming a context or middle click.
  let stageTap = null;

  function watchTapPositions(touches) {
    if (!stageTap?.eligible) return;
    for (const t of touches) {
      const start = stageTap.origins.get(t.identifier);
      if (!start || !Number.isFinite(t.clientX) || !Number.isFinite(t.clientY) ||
          Math.hypot(t.clientX - start.x, t.clientY - start.y) >= 4) {
        stageTap.eligible = false;
        return;
      }
    }
  }

  function beginStageTap(touches, stamp, braking) {
    if (!touches.length) return;
    if (!stageTap) {
      // Stop the delayed click on the first down, even when only one
      // finger has arrived. Only a second complete pair can consume it.
      const earlier = pendingContextTap;
      cancelContextTap();
      stageTap = {
        origins: new Map(), started: stamp, generation: wsSessionGen, peer: currentPeer,
        eligible: !braking && !dragLocked && !heldTouchButtons.size, earlier,
      };
    } else if (!stageTap.eligible || stageTap.lifted ||
               touches.length <= stageTap.origins.size ||
               (tStart && (tMoved || tLongFired || tStart.buttonMove || tStart.loupeActive)) ||
               tDirectDragging || tDoubleHoldDragging || heldTouchButtons.size || dragLocked ||
               (twoState?.moved && !twoState.remaining)) {
      stageTap.eligible = false;
      return;
    }
    for (const t of touches) {
      if (!stageTap.origins.has(t.identifier)) {
        stageTap.origins.set(t.identifier, {x: t.clientX, y: t.clientY});
      }
    }
    if (stageTap.origins.size !== touches.length) stageTap.eligible = false;
    if (touches.length === 2) stageTap.pairedAt = stamp;
    watchTapPositions(touches);
  }

  function endStageTap(active, event) {
    if (!stageTap) return;
    watchTapPositions(active);
    watchTapPositions(getStageTouches(event.changedTouches));
    stageTap.lifted = true;
    if (!active.length) stageTap = null;
  }

  function isGroupTap(state, stamp) {
    const tap = state.tap;
    return tap?.eligible && tap.generation === wsSessionGen && tap.peer === currentPeer &&
      stamp >= tap.started && stamp - tap.started < 280 && !heldTouchButtons.size && !dragLocked;
  }

  function trackContacts(state, touches) {
    state.tap = stageTap;
    state.contacts = touches.map(t => t.identifier);
    state.peer = currentPeer;
    state.generation = wsSessionGen;
  }

  function matchingContacts(state, touches) {
    if (state.generation !== wsSessionGen || state.peer !== currentPeer ||
        document.hidden || (!viewOnlyMode && !canSendTouchPointer()) ||
        touches.length !== state.contacts.length) return false;
    const seen = new Set();
    for (const t of touches) {
      if (!Number.isFinite(t.clientX) || !Number.isFinite(t.clientY) ||
          seen.has(t.identifier) || !state.contacts.includes(t.identifier)) return false;
      seen.add(t.identifier);
    }
    return true;
  }

  function shiftedAfterLift(state, touches) {
    return touches.some(t => {
      const p = state.lifted.find(r => r.id === t.identifier);
      return !p || Math.hypot(t.clientX - p.x, t.clientY - p.y) >= 4;
    });
  }

  // A multi-touch gesture ends at the first lift. changedTouches contains
  // only the removed fingers, so reconstruct this last sample from both
  // lists. A second lift may finish a local pan, never the original scroll.
  function finishContacts(state, active, event) {
    const changed = getStageTouches(event.changedTouches);
    const all = active.concat(changed);
    const stamp = touchTime(event);
    const prior = state.motion;
    if (!changed.length || !matchingContacts(state, all) || stamp < prior.ts) return false;
    if (state.lifted && !state.remaining && !state.moved && shiftedAfterLift(state, all)) return false;
    state.contacts = active.map(t => t.identifier);
    if (state.lifted && !state.remaining) return true;
    state.lifted = active.map(t => ({id: t.identifier, x: t.clientX, y: t.clientY}));

    // Preserve the last sampled velocity. An end-only displacement can
    // brake or reverse an existing fling, but cannot manufacture one.
    const last = {...prior, trail: []};
    state.motion = last;
    if (state.remaining) {
      const t = changed[0];
      if (active.length || t.identifier !== state.remaining.id) return false;
      const delta = sampleGesture(last, t.clientX, t.clientY, stamp);
      if (delta) {
        state.mode = 'pan';
        localPan(delta.dx, delta.dy);
      }
    } else if (all.length === 2) {
      const [a, b] = all;
      const x = (a.clientX + b.clientX) / 2 - mStageLeft;
      const y = (a.clientY + b.clientY) / 2 - mStageTop;
      const dist = Math.max(12, Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY));
      handlePairMotion(state, x, y, dist, stamp);
    } else if (all.length === 3) {
      const x = all.reduce((sum, t) => sum + t.clientX, 0) / 3 - mStageLeft;
      const y = all.reduce((sum, t) => sum + t.clientY, 0) / 3 - mStageTop;
      if (Math.hypot(x - state.startMx, y - state.startMy) >= 4) state.moved = true;
      if (state.moved) applyScrollMotion(last, x, y, stamp, state.target);
    } else {
      return false;
    }
    state.motion = releaseMotion(prior, last.x - prior.x, last.y - prior.y, stamp);
    return true;
  }

  function finishPair(state, stamp) {
    if (state.mode === 'scroll') {
      startTouchFling(state.motion, stamp, state.target);
    } else if (state.moved) {
      if (viewZoom > 1.04 && state.mode === 'pan') {
        const speed = releaseVelocity(state.motion, stamp);
        velPanX = speed.vx;
        velPanY = speed.vy;
        lastPhysicsTs = stamp;
        scheduleRaf();
      }
      if (!velPanX && !velPanY && viewZoom >= 1.38) scheduleRetinaRoi(140, true);
    } else if (isGroupTap(state, stamp)) {
      queueContextTap(state, stamp);
    }
    syncToolbarLabels();
  }

  function stopTouchSession(sendRelease = true) {
    if (!touchLab) return;
    const deliver = sendRelease && canSendTouchPointer(true);
    abortActiveTouch(deliver);
    for (const stop of extraTouchStops) stop(deliver);
    heldTouchButtons.clear();
    if (dragLocked) setDragLock(false, deliver);
    overlayTouchIds.clear();
    lastTapTs = lastTwoTapTs = 0;
    suppressUntilLift = false;
    animTarget = null;
  }
"""
