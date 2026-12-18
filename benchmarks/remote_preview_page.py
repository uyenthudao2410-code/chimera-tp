"""View-only wrapper around the real Remote page for loopback acceptance testing."""
from __future__ import annotations

from chimera_tp.platform.remote_mobile_ui import render_remote_html

# The server enforces the restrictions too. These are presentation preferences
# for this origin only. No change to the installed app or the main dashboard.
HEAD = """
<style>
  .tabbar, .hdr-acts, .telemetry, #tvContextBar,
  #tvCursor, #tvSpotlight, #tvKeyDrawer, #tvImeBadge,
  #tvCapsule, #tvDock, #btnPopDoctor, #tvViewOnlyPill,
  #pane-live > :not(.tv-inline-bar, #tvStage),
  #tvStage > :is(.tv-dock, .tv-bottom-dock),
  .tv-inline-bar :is(select,button):not(#btnLiveToggle, #btnAutoPilot,
      #btnCodeLossless, #liveQuality, #btnLiveFull, #btnInlineGear),
  #tvFloatBar button:not(#btnFloatZoom, #btnFloatGear, #btnFloatFull,
      #btnFloatPin, #btnFloatCollapse),
  #tvPopover .tv-pop-row:not(:has(#btnPopAutoPilot, #tvPopQuality,
      #btnPopChroma444, #btnPopCas, #btnPopClose)) {
    display: none !important;
  }
  .wrap .topbar-row { grid-template-columns: 1fr; }
  .hdr { justify-content: space-between; }
  .hdr::after {
    content: 'LAB  ·  CHỈ XEM';
    order: 3;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: .06em;
    color: #93e3cc;
    white-space: nowrap;
    margin-left: 8px;
  }
  body.tab-live:not(.live-full) .wrap {
    max-width: 100vw;
    min-height: 0;
    height: 100dvh;
    gap: 6px;
    padding: max(6px, env(safe-area-inset-top)) max(8px, env(safe-area-inset-right))
      max(6px, env(safe-area-inset-bottom)) max(8px, env(safe-area-inset-left));
    overflow: hidden;
  }
  body.tab-live:not(.live-full) #pane-live.active {
    min-height: 0;
    flex: 1 1 auto;
    gap: 6px;
  }
  body.tab-live:not(.live-full) #tvStage {
    min-height: 0;
    flex: 1 1 auto;
    height: auto;
  }
  .tv-inline-bar { flex-shrink: 0; }
  #tvPopover {
    max-height: calc(100% - 58px - env(safe-area-inset-top, 0px));
    width: min(340px, calc(100% - 24px));
    right: 12px;
    overscroll-behavior: contain;
    touch-action: pan-y;
  }
  #tvPopover > * { flex: none; }
  #tvPopover .tv-pop-adv[open] .tv-pop-row { margin: 6px 0; }
  #tvPopover .tv-pop-row:has(#btnPopClose) {
    position: sticky;
    bottom: -12px;
    margin: -4px -12px -12px;
    padding: 8px 12px;
    background: #0e1521;
    border-top: 1px solid #253044;
  }
  #tvWsMetrics { white-space: pre-wrap; overflow-wrap: anywhere; }
  #tvPopover #tvPopQuality { max-width: 60%; }
  #statusDot, #statusText { display: none; }
  body.tab-live #toast { bottom: max(16px, env(safe-area-inset-bottom)); }
  @media (max-height: 520px) and (orientation: landscape) {
    body.tab-live:not(.live-full) .wrap {
      padding-top: max(4px, env(safe-area-inset-top));
      padding-bottom: max(4px, env(safe-area-inset-bottom));
    }
    body.tab-live:not(.live-full) .topbar-row { display: none; }
    body.tab-live:not(.live-full) #pane-live .tv-inline-bar::before {
      content: "CHỈ XEM";
      color: #93e3cc;
      font-weight: 700;
      font-size: 11px;
      margin-right: 8px;
    }
    body.tab-live:not(.live-full) #tvFloatBar { display: none; }
    body.tab-live:not(.live-full) #tvPopover {
      top: 7px;
      max-height: calc(100% - 14px);
    }
  }
  @media(max-width: 520px) {
    .tv-inline-bar #btnCodeLossless, .tv-inline-bar #btnInlineGear {
      display: inline-flex !important;
      align-items: center;
      justify-content: center;
    }
    #btnAutoPilot, #btnCodeLossless {
      max-width: calc((100vw - 178px) / 2);
      text-overflow: ellipsis;
      overflow: hidden;
      white-space: nowrap;
    }
    #btnInlineGear { min-width: 30px; }
    #btnLiveFull { flex: none; }
    #tvPopover .mini-btn, #tvPopover select { min-height: 34px; }
    #tvPopover .tv-pop-row { gap: 5px; }
  }
  @media (max-width: 520px) and (orientation: landscape) {
    body.tab-live:not(.live-full) #pane-live .tv-inline-bar::before { display: none; }
  }
</style>
<script>
  document.documentElement.setAttribute('data-view-preview', '');
  localStorage.setItem('ch_tv_clipsync', '0');
  localStorage.setItem('ch_tv_crystal1x', '0');
  localStorage.setItem('ch_tv_retina', '0');
  localStorage.setItem('ch_tv_capsule', '0');
  document.addEventListener('DOMContentLoaded', () => {
    document.title = 'CHIMERA Live · Chỉ xem';
    const get = id => document.getElementById(id);
    const view = get('btnLiveViewOnly');
    if (!view.classList.contains('on')) view.click();
    for (const id of ['btnLiveViewOnly', 'btnPopViewOnly', 'btnClipQuick',
                      'btnPopClipSync', 'btnClipSyncToggle', 'btnLiveStreamMode']) {
      if (get(id)) get(id).disabled = true;
    }
    get('btnAutoPilot').setAttribute('aria-label', 'Đổi giữa tự động và tiết kiệm dữ liệu');
    get('btnInlineGear').setAttribute('aria-label', 'Cài đặt hình ảnh');
    get('btnFloatGear').setAttribute('aria-label', 'Cài đặt hình ảnh');
    document.querySelector('#tvPopover summary span').textContent = 'Chất lượng và thống kê';
    // Offer only rates supported by the loopback preview.
    for (const select of [get('liveQuality'), get('tvPopQuality')]) {
      for (const option of Array.from(select.options)) {
        if (Number(option.value.split(':')[1]) > 60) option.remove();
      }
    }
    const dot = get('statusDot').cloneNode(false);
    const label = get('statusText').cloneNode(false);
    dot.id = 'previewDot';
    label.id = 'previewText';
    get('statusDot').after(dot);
    get('statusText').after(label);
    // Power and session status aren't provided by the video-only relay.
    // A successfully drawn frame is the source of the display status.
    const refresh = () => {
      const stats = window.__chimeraWSStats;
      const running = get('btnLiveToggle').classList.contains('on');
      const live = running && stats && stats.drawn > 0;
      dot.className = 'dot ' + (live ? 'online' : running ? 'waking' : 'offline');
      label.textContent = live
        ? stats.codec + ' · ' + stats.width + '×' + stats.height
        : running ? 'Đang nhận hình…' : 'Đã tạm dừng';
    };
    refresh();
    setInterval(refresh, 500);
    get('btnLiveToggle').addEventListener('click', refresh);
  });
</script>
"""


def preview_html(peer: str) -> bytes:
    html = render_remote_html(default_peer=peer, peers=[peer], hub_name=peer, ssh_target="", rdp_target="")
    if html.count(b"</head>") != 1:
        raise ValueError("missing Remote page head")
    return html.replace(b"</head>", HEAD.encode("utf-8") + b"</head>", 1)
