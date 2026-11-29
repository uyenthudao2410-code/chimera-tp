"""CHIMERA INFRASTRUCTURE CONSOLE v28 — Clear 3-Node Visual Map & 1-Click Sovereignty Control (Zero-WebGL)."""

from __future__ import annotations

import base64
import hashlib
import zlib

UNIVERSE_DASHBOARD_HTML = r"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CHIMERA // BẢN ĐỒ HẠ TẦNG 3 MÁY — CHIMERA-HYPER v12.0 OMEGA-GALACTIC</title>
<style>
:root{--bg:#080d18;--s1:#0f172a;--s2:#162036;--bd:#233352;--fg:#f1f5f9;--mu:#94a3b8;--cy:#38bdf8;--gr:#10b981;--am:#f59e0b;--vi:#a78bfa;--rd:#f43f5e;--tl:#2dd4bf;--sans:-apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif;--mono:ui-monospace,Consolas,monospace}
*{box-sizing:border-box}html,body{margin:0;width:100%;height:100%;background:var(--bg);color:var(--fg);font:12px/1.38 var(--sans);overflow:hidden}
body.tac #app{display:none!important}body.tac #tactical-deck{display:flex}
.mono,#mesh-svg .m{font-family:var(--mono);font-variant-numeric:tabular-nums}.el{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mu{color:var(--mu)}.ok{color:var(--gr)}.wn{color:var(--am)}.er{color:var(--rd)}.in{color:var(--cy)}.vi{color:var(--vi)}.tl{color:var(--tl)}
#app{display:grid;grid-template-rows:46px 242px 180px 1fr;gap:7px;padding:7px 11px;height:100vh;width:100vw}
.card{background:var(--s1);border:1px solid var(--bd);border-radius:8px;display:flex;flex-direction:column;min-height:0;overflow:hidden}
.ch{display:flex;align-items:center;justify-content:space-between;padding:5px 10px;border-bottom:1px solid var(--bd);background:rgba(22,32,54,.78);gap:8px;flex-shrink:0;white-space:nowrap}
.ct{font-size:10.6px;font-weight:700;display:flex;align-items:center;gap:6px;color:#f8fafc;white-space:nowrap}
.ct i,.dot{width:7px;height:7px;border-radius:50%;display:inline-block;flex-shrink:0}
.row,.sb{display:flex;align-items:center;gap:6px}.sb{justify-content:space-between}
#top{flex-direction:row;align-items:center;justify-content:space-between;padding:0 11px;gap:8px;border-color:rgba(56,189,248,.34)}
.logo{width:29px;height:29px;border-radius:7px;background:linear-gradient(135deg,#10b981,#0284c7 60%,#8b5cf6);display:flex;align-items:center;justify-content:center;font:800 11.5px var(--mono);color:#fff;flex-shrink:0}
.pill{display:inline-flex;align-items:center;gap:5px;padding:2px 8px;border-radius:99px;border:1px solid var(--bd);background:var(--s2);font:600 9.8px var(--mono);white-space:nowrap}
.pill.live{border-color:rgba(16,185,129,.55);background:rgba(16,185,129,.14);color:#6ee7b7}
.pill.bio{border-color:rgba(45,212,191,.5);background:rgba(45,212,191,.13);color:#5eead4}
.pill.warn{border-color:rgba(245,158,11,.55);background:rgba(245,158,11,.15);color:#fcd34d}
.dot.pulse{background:var(--gr);transition:transform .16s}.dot.hit{transform:scale(1.6);background:#fff}
.seg{display:inline-flex;background:#09101f;border:1px solid var(--bd);border-radius:7px;padding:2px;gap:2px}
button,input{font:600 10px var(--sans);color:var(--fg);background:var(--s2);border:1px solid var(--bd);border-radius:5px;padding:3px 7.5px;outline:none;cursor:pointer;white-space:nowrap}
button:hover,.tab.active,.flt.active{border-color:var(--cy);background:rgba(56,189,248,.18);color:#fff}
button.pri{background:#0284c7;border-color:#38bdf8;color:#fff}button.bio{background:rgba(16,185,129,.16);border-color:rgba(16,185,129,.55);color:#6ee7b7}button.act{border-color:var(--am);color:var(--am)}
button.xs,.tab,.flt{padding:2.2px 6.5px;font-size:9.8px}
.mb{border-color:transparent;background:transparent;color:var(--mu);padding:3px 9px;font-size:10.2px;border-radius:5px}
.mb.on-f{background:rgba(16,185,129,.26);border-color:var(--gr);color:#a7f3d0}
.mb.on-s{background:rgba(45,212,191,.24);border-color:var(--tl);color:#99f6e4}
.mb.on-i{background:rgba(245,158,11,.26);border-color:var(--am);color:#fde68a}
#topo-wrap{position:relative;flex:1;min-height:0;background:radial-gradient(circle at 52% 45%,rgba(16,185,129,.07),transparent 52%),radial-gradient(circle at 18% 50%,rgba(56,189,248,.05),transparent 42%)}
#mesh-svg{width:100%;height:100%;display:block}
.nd{cursor:pointer}.nd rect.box{fill:#111c33;stroke:var(--nc,#33486b);stroke-width:1.45;rx:9;transition:fill .15s,stroke-width .15s}
.nd:hover rect.box,.nd.on rect.box{fill:#192949;stroke-width:2.3}.nd.dim{opacity:.32}
.pipe-bg{fill:none;stroke-width:4.2;opacity:.14}.pipe-fg{fill:none;stroke-width:1.9;stroke-dasharray:7 5;animation:flow 1.4s linear infinite}
.pipe-fg.off{stroke-dasharray:3 5;animation:none;opacity:.45}.pipe-fg.dim{opacity:.18}
@keyframes flow{to{stroke-dashoffset:-24}}
#inspector{padding:4.5px 11px;border-top:1px solid var(--bd);background:#0a1120;font-size:10.4px;display:flex;align-items:center;justify-content:space-between;gap:10px;flex-shrink:0}
#charts{display:grid;grid-template-columns:repeat(4,1fr);gap:7px;min-height:0}
.cb{padding:5.5px 8.5px;display:flex;flex-direction:column;gap:4.5px;flex:1;min-height:0}
.kpi-row{display:grid;grid-template-columns:repeat(3,1fr);gap:4.5px}
.kpi{background:var(--s2);border:1px solid rgba(51,74,116,.55);border-radius:5px;padding:3px 5.5px;min-width:0}
.kpi small{display:block;font-size:8.8px;color:var(--mu);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi b{display:block;font:700 10.6px var(--mono);color:#f8fafc;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.cv{width:100%;flex:1;min-height:52px;display:block}
#bottom{display:grid;grid-template-columns:1.08fr 1.18fr;gap:7px;min-height:0}
#flow-feed{flex:1;overflow-y:auto;min-height:0}
.ftbl{width:100%;border-collapse:collapse;font:10.2px/1.33 var(--mono)}
.ftbl th{position:sticky;top:0;background:#121d33;color:var(--mu);font:600 9.4px var(--sans);text-align:left;padding:4.5px 7px;border-bottom:1px solid var(--bd)}
.ftbl td{padding:4px 7px;border-bottom:1px solid rgba(35,51,82,.55);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:250px}
.ftbl tr{cursor:pointer}.ftbl tbody tr:hover,.ftbl tbody tr.sel{background:rgba(56,189,248,.12)}
.badge{display:inline-block;padding:1px 5.5px;border-radius:4px;font:700 9.2px var(--sans);border:1px solid currentColor}
.dpn{display:none;flex:1;min-height:0;overflow:auto;padding:6px 9px;flex-direction:column;gap:5px}.dpn.active{display:flex}
.cgrid{display:grid;grid-template-columns:repeat(3,1fr);gap:4.5px}
.cc{display:flex;flex-direction:column;gap:1.5px;padding:4.5px 6.5px;border-radius:6px;border:1px solid rgba(51,74,116,.8);background:rgba(22,32,54,.72);cursor:pointer}
.cc:hover,.cc.hi{border-color:var(--cy);background:rgba(56,189,248,.15)}.cc.bio{border-color:rgba(16,185,129,.52);background:rgba(16,185,129,.09)}.cc.off{border-color:rgba(244,63,94,.42);background:rgba(244,63,94,.07);opacity:.78}
.cc .cn{display:flex;align-items:center;justify-content:space-between;font:700 10px var(--sans);color:#f8fafc;gap:4px}
.cc .cd{font-size:9px;color:var(--mu);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.wsb{background:#0a1120;border:1px solid var(--bd);border-radius:6px;padding:4.5px 7.5px;font:9.8px/1.38 var(--mono);color:#cbd5e1}
.ptbl{width:100%;border-collapse:collapse;font:9.8px/1.3 var(--mono)}
.ptbl th{color:var(--mu);font:600 9.2px var(--sans);text-align:left;padding:1.5px 4px 3.5px;border-bottom:1px solid var(--bd)}
.ptbl td{padding:3px 4px;border-bottom:1px solid rgba(35,51,82,.42);white-space:nowrap}
.out{background:#060a13;border-top:1px solid var(--bd);padding:4.5px 9px;font:10px/1.35 var(--mono);color:#a7f3d0;height:44px;overflow:auto;white-space:pre-wrap;word-break:break-word;flex-shrink:0}
.tbl{width:100%;border-collapse:collapse;font:10px var(--mono)}.tbl th,.tbl td{text-align:left;padding:3px 6px;border-bottom:1px solid var(--bd)}
#spotlight-modal{position:fixed;inset:0;z-index:50;display:none;align-items:flex-start;justify-content:center;padding-top:72px;background:rgba(4,8,16,.78)}#spotlight-modal.open{display:flex}
.pc{width:min(600px,92vw);background:var(--s1);border:1px solid var(--cy);border-radius:10px;padding:12px;display:flex;flex-direction:column;gap:8px}
#tactical-deck{position:fixed;inset:10px;z-index:30;display:none;flex-direction:column;gap:8px;overflow:auto;padding:14px;background:#070c14;border:1px solid var(--bd);border-radius:10px}
.tg2{display:grid;grid-template-columns:repeat(auto-fit,minmax(185px,1fr));gap:8px}.tb2{border:1px solid var(--bd);border-radius:6px;padding:8px;background:var(--s1)}
@media(max-width:1240px){html,body{overflow:auto}#app{height:auto;grid-template-rows:auto 248px auto auto}#charts{grid-template-columns:repeat(2,1fr)}#bottom{grid-template-columns:1fr}}
</style>
</head>
<body>
<!-- CHIMERA-HYPER v2.0 / v12.0 OMEGA-GALACTIC / OMNISCIENCE v24 / INFRASTRUCTURE CONSOLE v28 ZERO-WEBGL -->
<div id="app">
<header id="top" class="card">
<div class="row" style="gap:7px;min-width:0">
<div class="logo">CH</div>
<div style="min-width:0"><div style="font-weight:800;font-size:12.4px;color:#fff;white-space:nowrap">CHIMERA <span class="in" style="font-size:10.8px">// HẠ TẦNG 3 MÁY</span></div><div class="mu el" style="font-size:9.8px" id="h-sub">Đang tải thông tin máy...</div></div>
<span class="pill live"><span class="dot pulse" id="hb-d"></span><span id="hb-l">ONLINE #0</span></span>
<span class="pill live" id="h-mode" onclick="selSec('mesh')" style="cursor:pointer">DÙNG CHUNG</span>
</div>
<div class="row" style="gap:5px;flex-shrink:0">
<div class="seg" id="m-bar"></div>
<span class="pill" id="h-win">RAM --/80M</span>
<button class="bio" onclick="act('mprobe')">Quét 3 Máy</button>
<button id="b-tac" onclick="tac()">Gọn</button>
<button class="pri" onclick="oPal()">Ctrl+K</button>
</div>
</header>

<section class="card">
<div class="ch">
<span class="ct"><i style="background:var(--gr)"></i>Sơ đồ Hạ tầng Chimera &amp; Các Máy Kết Nối <span class="mu" style="font-weight:500">(Bấm từng máy để lọc nhật ký)</span></span>
<div class="row" style="gap:3.5px">
<button class="xs active" data-n="all" onclick="selNode(null)">Toàn bộ</button>
<button class="xs" data-n="apps" onclick="selNode('apps')">Ứng dụng</button>
<button class="xs" data-n="win" onclick="selNode('win')">Công ty</button>
<button class="xs" data-n="sv" onclick="selNode('sv')">Hub svhome</button>
<button class="xs" data-n="home" onclick="selNode('home')">Máy nhà 12T</button>
<button class="xs" data-n="hyp" onclick="selNode('hyp')">6 Tính năng</button>
</div>
</div>
<div id="topo-wrap"><svg id="mesh-svg" viewBox="0 0 1200 202" preserveAspectRatio="xMidYMid meet"></svg></div>
<div id="inspector"><span class="el" id="ins-title" style="min-width:0;flex:1;font-weight:600">Đang đồng bộ trạng thái 3 máy...</span><span class="mu mono" style="flex-shrink:0" id="ins-pol">FEDERATED</span></div>
</section>

<section id="charts">
<article class="card">
<div class="ch"><span class="ct"><i style="background:var(--cy)"></i>1. RAM &amp; CPU Máy Này</span><span class="mono ok" id="p-gov">AN TOÀN</span></div>
<div class="cb">
<div id="sil-list" class="kpi-row"></div>
<canvas id="c-ram" class="cv"></canvas>
<div class="sb"><span class="mu mono el" style="font-size:9.3px" id="hd-st">Mức an toàn: &lt;80 MB</span><div class="row" style="gap:4px"><button class="xs" onclick="act('cryo')">Dọn RAM</button><button class="xs" onclick="act('thaw')">Khôi phục</button></div></div>
</div>
</article>

<article class="card">
<div class="ch"><span class="ct"><i style="background:var(--gr)"></i>2. Kết nối Lưới 3 Máy</span><span class="mono in" id="p-tun">-- ms</span></div>
<div class="cb">
<div id="net-kpi" class="kpi-row"></div>
<canvas id="c-kal" class="cv"></canvas>
<div class="sb"><span class="mu mono el" style="font-size:9.3px" id="p-tx">Đi 0M · Về 0M</span><div class="row" style="gap:4px"><button class="xs bio" onclick="act('mprobe')">Đo RTT</button><button class="xs" onclick="act('sync2')">Đồng bộ</button></div></div>
</div>
</article>

<article class="card">
<div class="ch"><span class="ct"><i style="background:var(--vi)"></i>3. GPU Thật &amp; Kho 340GB</span><span class="mono vi" id="p-cu">2350 CU</span></div>
<div class="cb">
<div id="gpu-kpi" class="kpi-row"></div>
<canvas id="c-ph" class="cv"></canvas>
<div class="sb"><span class="mu mono el" style="font-size:9.3px" id="th-r">RAM trống: --</span><div class="row" style="gap:4px"><button class="xs" onclick="act('hcas')">Kho CAS</button><button class="xs" onclick="act('mvault')">Sao lưu</button></div></div>
</div>
</article>

<article class="card">
<div class="ch"><span class="ct"><i style="background:var(--tl)"></i>4. Quota AI &amp; Kháng thể</span><span class="mono ok" id="om-g">xhigh 100%</span></div>
<div class="cb">
<div id="sub-kpi" class="kpi-row"></div>
<canvas id="c-ht" class="cv"></canvas>
<div class="sb"><span class="mu mono el" style="font-size:9.3px" id="p-pl">PRISM · Codex Bridge</span><div class="row" style="gap:4px"><button class="xs" onclick="act('himm')">Kháng thể</button><button class="xs" onclick="act('gate')">Kiểm tra</button></div></div>
</div>
</article>
</section>

<section id="bottom">
<article class="card">
<div class="ch">
<span class="ct"><i style="background:var(--gr)"></i>Nhật ký Hoạt động <span class="mu mono" id="w-ct">(0)</span></span>
<div class="row" id="fl-bar" style="gap:3px"></div>
</div>
<div id="flow-feed"></div>
</article>

<article class="card">
<div class="ch">
<span class="ct"><i style="background:var(--cy)"></i>Điều khiển Hạ tầng <span class="ok mono" id="c-cnt">3 MÁY</span></span>
<div class="row" id="s-tb" style="gap:3px"></div>
</div>
<div id="pane-mesh" class="dpn active"><div id="m-peers" class="wsb"></div><div id="h-cards" class="cgrid"></div><div class="sb" style="gap:5px;flex-wrap:wrap"><div class="row" id="ac-m" style="gap:4px;flex-wrap:wrap"></div><div id="m-modes" class="row" style="gap:3px"></div></div></div>
<div id="pane-carts" class="dpn"><div id="apps-box" class="wsb"></div><div id="c-ch" class="cgrid"></div></div>
<div id="pane-organs" class="dpn"><div id="o-ch" class="cgrid"></div><div id="ws-box" class="wsb"></div></div>
<div id="pane-ops" class="dpn"><div class="row" style="flex-wrap:wrap" id="ac-o"></div><div id="t-lg" class="mono" style="font-size:9.8px;overflow:auto;flex:1"></div></div>
<div id="pane-hyperdrive" class="dpn"><div class="row" id="ac-h"></div><div class="mu" style="font-size:10px">Benchmark PHANTOM UDP &amp; Hyperdrive v9.</div></div>
<div id="pane-galactic" class="dpn"><div class="row" id="ac-g"></div><div id="h-tb" style="flex:1;overflow:auto"></div></div>
<div class="out" id="h-out">Sẵn sàng — Chọn chế độ [Dùng chung / Chỉ nhận DNA / Độc lập] ở thanh trên hoặc bấm tính năng để chạy.</div>
</article>
</section>
</div>

<section id="tactical-deck"><div class="sb" style="border-bottom:1px solid var(--bd);padding-bottom:6px"><b>CHIMERA // XEM GỌN 3 MÁY</b><div class="row" id="t-act"></div></div><div class="tg2" id="t-gr"></div><div class="out" id="t-out" style="height:220px">--</div></section>
<div id="spotlight-modal" onclick="if(event.target===this)cPal()"><div class="pc"><div class="sb"><span class="in" style="font-weight:700">Lệnh nhanh &amp; Tìm kiếm (Ctrl+K)</span><button onclick="cPal()">ESC</button></div><div class="row"><input id="spotlight-input" style="flex:1" placeholder="fed / spore / island / probe / bifrost / cont / darwin / cas / hydra / immune" onkeydown="if(event.key==='Enter')xPal()"><button class="pri" onclick="xPal()">Chạy</button></div><div class="out" id="spotlight-out" style="height:180px">Gõ lệnh nhanh hoặc từ khóa tìm kiếm &lt;5ms.</div></div></div>

<script>
window.__INIT_STATE__=/*__INIT_STATE__*/null;let _et=/*__INIT_ETAG__*/"";
const $=i=>document.getElementById(i),Q=s=>document.querySelectorAll(s),T=(i,v)=>{const e=$(i);if(e)e.textContent=v;},E=s=>String(s??'').replace(/[&<>]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[c])),M=Math,mn=M.min,mx=M.max,psh=(a,v)=>{a.push(v);a.shift();},clm=(v,a,b)=>mx(a,mn(b,v)),bt=(a,c)=>a.map(([l,f])=>`<button${c?' class="'+c+'"':''} onclick="${f}">${l}</button>`).join('');
const C0='#38bdf8',C1='#10b981',C2='#f59e0b',C3='#a78bfa',C4='#f43f5e',C5='#2dd4bf';
const P1='/v1/hyperdesk/',P2='/api/galactic/',P3='/v1/noosphere/',P4='/v1/eidolon/',P5='/v1/topology/',P6='/v1/hyperion/';
const A={sync2:[P3+'sync','ĐỒNG BỘ 2C',{timeout:3}],dream:[P3+'dream','HỌC BAN ĐÊM',{reason:'ui'}],gate:[P3+'deploy-gate?service=tquota','KIỂM TRA TQUOTA',null],autop:[P4+'autopoiesis','TỰ PHỤC HỒI',{}],synes:[P4+'synesthesia','TRÍ NHỚ REPO',{}],cryo:[P1+'cryo','DỌN RAM'],thaw:[P1+'thaw','KHÔI PHỤC RAM'],mprobe:[P5+'probe','QUÉT 3 MÁY',{}],msolar:[P5+'solar-plan','CHỌN MÁY',{workload:'heavy_test',local_user_active:true,refresh_probe:true}],mtp:[P5+'teleport/sync','NGỮ CẢNH',{}],mvault:[P5+'cold-vault/snapshot','COLD-VAULT',{}],mspore:[P5+'spore/pull','SPORE DNA',{hatch:true}],bif:[P6+'bifrost/verify','BIFROST',{}],cont:[P6+'continuum/push','CONTINUUM',{}],darw:[P6+'darwin/run','DARWIN',{}],hcas:[P6+'cas/stats','KHO CAS',null],hyd:[P6+'hydra/grid','HYDRA',{}],himm:[P6+'immune/pull','KHÁNG THỂ',{}],hben:[P6+'benchmark','TEST CẢ 6',{}],chmc:[P2+'live-chmc','CHMC'],freeze:['/v1/blackbox/freeze','GHI 60S'],ph:['/api/phantom/connect','PHANTOM']};
const OP={APP_ATTACH:'Gắn App',VSA_SYNC:'Đồng bộ',PULSE_PUB:'Nhịp',MYCELIUM_SET_MODE:'Đổi Mode',MYCELIUM_PROBE:'Quét 3M',MYCELIUM_SOLAR_PLAN:'Solar',MYCELIUM_TELEPORT_SYNC:'Ngữ cảnh',MYCELIUM_COLD_VAULT:'Vault',MYCELIUM_SPORE_PULL:'Spore',HYPERION_BIFROST_VERIFY:'Test 12T',HYPERION_BIFROST_EXEC:'Test 12T',HYPERION_CONTINUUM_PUSH:'Đẩy WIP',HYPERION_CONTINUUM_RECEIVE:'Nhận WIP',HYPERION_DARWIN_RUN:'Darwin',HYPERION_DARWIN_EXEC:'Darwin',HYPERION_CAS_PUT:'Kho CAS',HYPERION_HYDRA_GRID:'Hydra',HYPERION_HYDRA_FETCH:'Tải Web',HYPERION_IMMUNE_PULL:'Kháng thể',HYPERION_BENCHMARK:'Bench 6x'};
const CD={connect:'Cổng :9780',egress_membrane:'Proxy :9781',pulse:'Sự kiện',hybrid_search:'Tìm <5ms',blackbox:'Log 60s',diskless_secrets:'RAM Secret',vgpu_pareto:'GPU/Colab',immortal_jobs:'Tự hồi',browser_grid:'Browser',zygote_canary:'Worker',vault_sql:'SQLite',ghost_bubble:'Hộp cát',hyper_desk:'Nén RAM',agent_hyper_bus:'43 MCP'};
const RV={workstation:'Máy làm việc',hub:'Hub 24/7',home_forge:'Máy nhà 12T·340G',peer:'Peer'};
const S={tac:0,hb:0,wR:30,sR:50,wFree:8,sFree:6,rtt:5.8,kx:5.8,kp:1.4,tx:0,rx:0,cpu:10,gt:null,gu:0,gpuName:'GPU',vf:2048,vt:4096,cu:2350,cm:'SLEEP',apps:[],appsL:[],egR:0,dlp:0,ct:{},org:{alive:true,mcp_tools:43,sync_cnt:0,sync_rtt:0},prm:{},my:{mode:'federated',role:'workstation',node:'',lan:'',ip:'',cpu_t:12,ram_gb:0,vault:'',imm:0,peers:[]},fl:[],lf:0,si:0,foc:null,flt:'all',pr:null};
const C=window.__CORTEX__={version:'28.0',webgl:false,zeroGpu:true,unified:true,living:true,noosphere:true,eidolon:true,flowsSeen:0};
const R={w:Array(30).fill(30),s:Array(30).fill(50),kr:Array(30).fill(5.8),ke:Array(30).fill(5.8),ph:Array.from({length:22},()=>({x:.15,y:.15})),hn:['LƯỚI 3 MÁY','TĂNG TỐC 12T','QUOTA AI','PROXY / DLP','MÁY CỤC BỘ'],ht:Array.from({length:5},()=>Array(16).fill(.25)),tr:[]};
const kpi=a=>a.map(([l,v,c])=>`<div class="kpi"><small>${l}</small><b class="${c||''}">${E(v)}</b></div>`).join('');
const fmtK=n=>n>=1e6?(n/1e6).toFixed(2)+'M':n>=1e3?(n/1e3).toFixed(1)+'K':String(n|0);
function getNodes(){
const my=S.my||{},curR=my.role||'workstation',ps=my.peers||[],by={workstation:null,hub:null,home_forge:null};
const me={n:my.node||'local',r:curR,me:1,up:1,ms:0,via:'cục bộ',ip:my.ip||my.lan||'127.0.0.1',lan:my.lan||'',cpu_t:my.cpu_t||0,ram_gb:my.ram_gb||0,vault:!!my.vault};
if(by[curR]!==undefined)by[curR]=me;
ps.forEach(p=>{const r=p.r||'peer';if(by[r]===null)by[r]={n:p.n,r,me:0,up:my.mode==='island'?0:p.up,ms:p.ms,via:p.via||'direct',ip:p.ip||p.lan||'',lan:p.lan||'',cpu_t:p.cpu_t||0,ram_gb:p.ram_gb||0,vault:!!p.vault};});
return {
win:by.workstation||{n:'win-desktop',r:'workstation',me:0,up:0,ip:'100.72.186.41',cpu_t:12,ram_gb:31,via:'--'},
sv:by.hub||{n:'svhome',r:'hub',me:0,up:0,ip:'100.116.112.22',lan:'192.168.1.2',cpu_t:4,ram_gb:10,via:'--'},
home:by.home_forge||{n:'DaoChienThang',r:'home_forge',me:0,up:0,ip:'100.87.148.30',lan:'192.168.1.7',cpu_t:12,ram_gb:16,vault:1,via:'--'}
};
}
function sumRes(tag,r){
if(!r||typeof r!=='object')return String(r);
if(r.ok===false)return `LOI [${tag}]: ${r.error||''}`;
if(tag==='MODE')return `OK: Che do ${r.mode.toUpperCase()}`;
if(r.reachable_count!=null)return `OK [3 MAY]: ${r.reachable_count}/${(r.peers||[]).length} online — `+(r.peers||[]).map(p=>`${p.name}:${p.reachable?p.rtt_ms+'ms':'OFF'}`).join(', ');
if(r.executed_on&&r.tests_ok!==undefined)return `OK [BIFROST]: ${r.executed_on} (${r.route}) ${r.total_ms||r.elapsed_ms}ms · 0% CPU`;
if(r.target_peer&&r.diff_bytes!=null)return `OK [CONTINUUM]: ${r.diff_bytes}B -> ${r.target_peer} (${r.rtt_ms}ms)`;
if(r.token_reduction_pct!=null)return `OK [DARWIN]: ${r.executed_on} -${r.token_reduction_pct}% tok (0 LLM)`;
if(r.objects_count!=null)return `OK [CAS]: ${r.objects_count} obj · ${r.compression_ratio}x · ${r.free_gb}GB`;
if(r.nodes_probed!=null)return `OK [HYDRA]: ${r.healthy_paths}/${r.nodes_probed} OK · ${r.recommended_browser_node}`;
if(r.private_bytes_uploaded===0)return `OK [ZK]: +${r.received||0} tu ${r.source_node} (0B ra)`;
if(r.selected_node)return `OK [SOLAR]: ${r.selected_node}`;
return `OK [${tag}]`;
}
function renMesh(){
const my=S.my||{},m=my.mode||'island',ps=my.peers||[],nm=getNodes();
const mi={federated:['DÙNG CHUNG 3M','live','[DÙNG CHUNG 3 MÁY] Mở: Test 12T · Chuyển phiên · Kho 340GB · Kháng thể'],spore_only:['CHỈ NHẬN DNA','bio','[1 CHIỀU SPORE] Chỉ kéo DNA & kháng thể · CHẶN gửi code/RAM ra ngoài'],island:['ĐỘC LẬP 100%','warn','[ĐỘC LẬP ISLAND] Chỉ chạy cục bộ 127.0.0.1 · NGẮT toàn bộ kết nối peer']}[m]||['ĐỘC LẬP','warn',''];
const mp=$('h-mode');if(mp){mp.textContent=mi[0];mp.className='pill '+mi[1];}
Q('.mb').forEach(b=>b.className='mb'+(b.dataset.m===m?(m==='federated'?' on-f':m==='spore_only'?' on-s':' on-i'):''));
if(!S.foc){T('ins-title',mi[2]);T('ins-pol',`Máy này: ${my.node||'local'} · ${m.toUpperCase()}`);}
T('h-sub',`Máy hiện tại: ${my.node||'local'} (${RV[my.role]||my.role}) · IP ${my.ip||my.lan||'127.0.0.1'}`);
const upCnt=m==='island'?0:ps.filter(x=>x.up).length;
T('c-cnt',`${upCnt+1}/${ps.length+1} MÁY`);
const mm=$('m-modes');
if(mm)mm.innerHTML=[['federated','Fed'],['spore_only','Spore'],['island','Island']].map(([k,l])=>`<button class="xs ${k===m?'bio':''}" onclick="setMode('${k}')">${l}</button>`).join('');
const pr=$('m-peers');
if(pr)pr.innerHTML=`<table class="ptbl"><thead><tr><th>Máy kết nối</th><th>Vai trò</th><th>Trạng thái / Độ trễ</th><th>Phần cứng</th></tr></thead><tbody>`+
[nm.win,nm.sv,nm.home].map(x=>{
const st=x.me?'<span class="in">★ MÁY NÀY</span>':(m==='island'?'<span class="wn">ĐANG KHÓA</span>':(x.up?`<span class="ok">● Online</span> <span class="mu">${x.ms!=null?x.ms+'ms':x.via}</span>`:'<span class="er">○ Offline</span>'));
const hw=x.me?`${S.wR.toFixed(0)}/80M · ${S.gpuName.replace('NVIDIA GeForce ','')}`:`${x.cpu_t||'?'}T · ${x.ram_gb||'?'}GB${x.vault?' · Kho 340G':''}`;
return `<tr><td><b>${E(x.n)}</b> <span class="mu">${E(x.ip||x.lan||'')}</span></td><td class="mu">${E(RV[x.r]||x.r)}</td><td>${st}</td><td class="mu">${E(hw)}</td></tr>`;
}).join('')+`</tbody></table>`;
const hc=$('h-cards');
if(hc)hc.innerHTML=[
['1. Test ngầm 12T','Chạy máy nhà · 0% CPU máy này','bif'],
['2. Chuyển phiên','Đẩy git diff công ty ⇄ nhà','cont'],
['3. Tối ưu 0-Token','Darwin mô phỏng (Law 6)','darw'],
['4. Kho 340GB CAS','Xem kho nén chống trùng lặp','hcas'],
['5. Quét Đa mạng','Kiểm tra 3 ISP & failover','hyd'],
['6. Kháng thể ZK','Kéo 1 chiều · 0B dữ liệu ra','himm']
].map(([t,d,ac])=>`<div class="cc" onclick="act('${ac}')"><div class="cn"><span>${t}</span><span class="in">Chạy</span></div><div class="cd">${d}</div></div>`).join('');
}
async function setMode(m){const r=await rq(P5+'mode',{mode:m,reason:'ui'},'MODE');if(r&&r.ok){S.my.mode=r.mode;renMesh();drawTopo();}}
function renKPIs(){
const o=S.org||{},p=S.prm||{},nm=getNodes(),my=S.my||{},m=my.mode||'island';
const vr=S.vt?M.round((S.vt-S.vf)/S.vt*100):0;
const gS=String(S.gpuName||'CPU').replace('NVIDIA GeForce ','').replace('NVIDIA ','').slice(0,14);
const gT=S.gt!=null&&S.gt>0?`${S.gt.toFixed(0)}°C`:'OK';
const peerUp=m==='island'?0:(my.peers||[]).filter(x=>x.up).length;
const svR=nm.sv.me?'Máy này':(nm.sv.ms!=null?nm.sv.ms+'ms':S.kx.toFixed(1)+'ms');
const hmR=nm.home.me?'Máy này':(nm.home.ms!=null?nm.home.ms+'ms':(m==='federated'?'Sẵn sàng':'Khóa'));
$('sil-list').innerHTML=kpi([['RAM CHIMERA',`${S.wR.toFixed(1)}/80M`,S.wR>72?'er':'ok'],['RAM TRỐNG',`${S.wFree.toFixed(1)} GB`,S.wFree<3?'wn':'in'],['CPU MÁY',`${S.cpu|0}%`,S.cpu>85?'wn':'ok']]);
$('net-kpi').innerHTML=kpi([['LƯỚI 3 MÁY',m==='island'?'ĐỘC LẬP':`${peerUp+1}/${(my.peers||[]).length+1} ONLINE`,m==='island'?'wn':'ok'],['TỚI HUB SVH',svR,'in'],['TỚI MÁY NHÀ',hmR,m==='federated'?'tl':'wn']]);
$('gpu-kpi').innerHTML=kpi([[gS,`${gT} · ${S.gu|0}%`,S.gt>75?'er':'vi'],['KHO VAULT',my.vault?'F:\\ (TẠI ĐÂY)':'Máy nhà 340G','tl'],['VRAM / COLAB',`${vr}% · ${S.cu|0}CU`,'in']]);
const hitTxt=p.hit_pct!=null?`${Number(p.hit_pct).toFixed(1)}%`:'Sẵn sàng';
$('sub-kpi').innerHTML=kpi([['PRISM CACHE',hitTxt,'ok'],['TIẾT KIỆM AI',fmtK(p.saved_tok||0)+' tok','tl'],['KHÁNG THỂ ZK',`${my.imm||0} luật`,'vi']]);
T('h-win',`RAM ${S.wR.toFixed(1)}/80M`);T('p-gov',S.wR<80?'AN TOÀN':'QUÁ 80M');
T('p-tun',m==='island'?'ISLAND':`${(o.sync_rtt||S.kx).toFixed(1)} ms`);
T('p-tx',`Đi ${(S.tx/1048576).toFixed(1)}M · Về ${(S.rx/1048576).toFixed(1)}M`);
T('th-r',`GPU: ${gS} · RAM trống ${S.wFree.toFixed(1)}G`);T('p-cu',`${S.cu|0} CU`);
T('p-pl',`Bridge:${p.cb_on?'BẬT':'TẮT'} · App:${S.apps.length}`);T('om-g',p.xhigh_ok===false?'LỖI':'xhigh 100%');
const ab=$('apps-box');if(ab)ab.innerHTML=`<div><span class="in">Ứng dụng đang nối (${S.apps.length}):</span> ${S.apps.length?S.apps.map(E).join(' · '):'tquota · T3 MCP · Proxy :9781'}</div><div class="mu">Proxy :9781 (${S.egR} lượt) · Chặn rò rỉ: ${S.dlp} · Liên kết: ${S.appsL.length} dự án</div>`;
renOrgans();renMesh();
}
function renOrgans(){
const o=S.org||{},p=S.prm||{};
$('o-ch').innerHTML=[['Nhịp tự động',o.alive?'CHẠY':'CHỜ',`#${o.ticks||0} · ${o.tick_ms||0}ms`,'sync2'],['Đồng bộ 2C',`${o.sync_cnt||0} lần`,`RTT ${(o.sync_rtt||S.kx).toFixed(1)}ms`,'sync2'],['Học ban đêm',o.dreams?`${o.dreams} lần`:'Sẵn sàng','Không nóng máy','dream'],['Codex Bridge',p.cb_on?'BẬT':'TẮT',`Dùng ${p.cb_hits||0} lần`,'gate'],['Ghi hình 60s','Sẵn sàng','Blackbox sự cố','freeze'],['Trí nhớ Repo','Sẵn sàng','Đa dự án','synes']].map(([nm,st,ds,ac])=>`<div class="cc bio" onclick="act('${ac}')"><div class="cn"><span>${E(nm)}</span><span class="tl">${E(st)}</span></div><div class="cd">${E(ds)}</div></div>`).join('');
const top=o.ws_top||[];$('ws-box').innerHTML=top.length?top.map(it=>`<div><span class="tl">[${E(it.k)}]</span> ${E(it.s)}</div>`).join(''):'<div class="mu">Bộ nhớ chung đang đồng bộ ngầm.</div>';
}
function drawTopo(){
const f=S.foc,nm=getNodes(),my=S.my||{},m=my.mode||'island',p=S.prm||{};
const fed=m==='federated',sp=m==='spore_only',isl=m==='island';
const hitTxt=p.hit_pct!=null?`${Number(p.hit_pct).toFixed(1)}%`:'Sẵn sàng';
const appStr=S.apps.length?S.apps.slice(0,3).join(', '):'T3 Code, Tquota';
const gS=String(S.gpuName||'GPU').replace('NVIDIA GeForce ','').replace('NVIDIA ','').slice(0,16);
const tg=x=>x.me?'★ MÁY NÀY':(isl?'KHÓA':(x.up?'● ONLINE':'○ OFF'));
const cl=(x,def)=>x.me?C0:(isl?C2:(x.up?def:C4));
const N=[
['apps',12,18,224,78,C0,'ỨNG DỤNG & AGENT',`${S.apps.length||1} gắn`,[`Nối: ${appStr}`,`43 MCP · Proxy :9781 (${S.egR})`]],
['apps',12,110,224,78,C3,'QUOTA AI & COLAB',`${S.cu|0} CU`,[`PRISM: ${hitTxt} · xhigh`,`Tiết kiệm: ${fmtK(p.saved_tok||0)} tok`]],
['win',318,18,236,78,cl(nm.win,C0),`1. ${nm.win.n} (CÔNG TY)`,tg(nm.win),[`Máy làm việc · Code & CAD`,nm.win.me?`RAM ${S.wR.toFixed(1)}/80M · ${gS}`:`TS ${nm.win.ip} · ${nm.win.cpu_t||12}T/${nm.win.ram_gb||31}G`]],
['home',318,110,236,78,cl(nm.home,C5),`3. ${nm.home.n} (NHÀ)`,tg(nm.home),[`12T Ryzen · Kho 340G · K4000`,nm.home.me?`RAM ${S.wR.toFixed(1)}/80M · ${gS}`:`LAN ${nm.home.lan||'192.168.1.7'} · TS ${nm.home.ip||'100.87.148.30'}`]],
['sv',650,52,232,98,cl(nm.sv,C1),`2. ${nm.sv.n} (HUB 24/7)`,tg(nm.sv),[`Linux Hub điều phối 24/7`,`LAN 192.168.1.2 · Tquota`,nm.sv.me?`RAM ${S.wR.toFixed(1)}/80M · Relay`:`RAM Hub ${S.sR.toFixed(1)}/80M · Relay`]],
['hyp',968,18,220,170,fed?C1:(sp?C5:C2),'6 TÍNH NĂNG MỞ RỘNG',fed?'6/6 MỞ':(sp?'1/6 (1W)':'CỤC BỘ'),[`1. Bifrost: Test ngầm 12T`,`2. Continuum: Chuyển phiên`,`3. Darwin: Tối ưu 0-Token`,`4. Mirage CAS: Kho 340GB`,`5. Hydra: Dự phòng 3 ISP`,`6. Immune ZK: Kháng thể`]]
];
const svL=isl?'KHÓA':(nm.sv.ms?`PHANTOM ${nm.sv.ms}ms`:'PHANTOM');
const hmL=isl?'KHÓA':(sp?'1W SPORE':(nm.home.ms?`${nm.home.ms}ms`:'LAN 2.8ms'));
const hyL=fed?'3-NODE RELAY':(sp?'1W DNA':'ĐÓNG');
const E0=[
['a-w',236,57,318,57,C0,'Cục bộ','apps','win',1],
['a-h',236,149,318,149,C3,'Quota','apps','home',1],
['w-s',554,57,650,82,fed?C1:C2,svL,'win','sv',fed],
['h-s',554,149,650,120,fed?C5:(sp?C5:C2),hmL,'home','sv',fed||sp],
['s-y',882,101,968,101,fed?C1:(sp?C5:C2),hyL,'sv','hyp',fed||sp]
];
const out=[
'<text x="12" y="12" fill="#64748b" font-size="8.8" font-weight="700">TẦNG 1: ỨNG DỤNG &amp; QUOTA</text>',
'<text x="318" y="12" fill="#64748b" font-size="8.8" font-weight="700">TẦNG 2: 2 MÁY WINDOWS (CÔNG TY ⇄ NHÀ)</text>',
'<text x="650" y="12" fill="#64748b" font-size="8.8" font-weight="700">TẦNG 3: HUB 24/7</text>',
'<text x="968" y="12" fill="#64748b" font-size="8.8" font-weight="700">TẦNG 4: 6 CƠ QUAN MỞ RỘNG</text>'
];
E0.forEach(([id,x1,y1,x2,y2,c,lbl,a,b,on])=>{
const rel=!f||f===a||f===b,mx0=(x1+x2)/2,d=`M${x1} ${y1}C${mx0} ${y1} ${mx0} ${y2} ${x2} ${y2}`;
out.push(`<path d="${d}" class="pipe-bg" stroke="${c}"/><path d="${d}" class="pipe-fg${on?'':' off'}${!rel?' dim':''}" stroke="${c}"/>`);
});
N.forEach(([id,x,y,w,h,c,title,stat,lines])=>{
const on=f===id,dim=f&&!on;
let ls='';lines.forEach((ln,i)=>ls+=`<text class="m" x="${x+9}" y="${y+43+i*18.5}" fill="#cbd5e1" font-size="9.3">${E(ln)}</text>`);
out.push(`<g class="nd${on?' on':''}${dim?' dim':''}" style="--nc:${c}" onclick="selNode('${id}')"><rect class="box" x="${x}" y="${y}" width="${w}" height="${h}"/><rect x="${x}" y="${y}" width="${w}" height="24" rx="8" fill="${c}" opacity=".17"/><circle cx="${x+11}" cy="${y+12}" r="3.5" fill="${c}"/><text x="${x+19}" y="${y+15.5}" fill="#f8fafc" font-size="9.7" font-weight="700">${E(title)}</text><text class="m" x="${x+w-7}" y="${y+15.5}" fill="${c}" font-size="9" font-weight="700" text-anchor="end">${E(stat)}</text>${ls}</g>`);
});
E0.forEach(([id,x1,y1,x2,y2,c,lbl,a,b])=>{
const rel=!f||f===a||f===b,mx0=(x1+x2)/2,my0=(y1+y2)/2,tw=mn(78,mx(50,lbl.length*5.4+10));
out.push(`<rect x="${mx0-tw/2}" y="${my0-8.5}" width="${tw}" height="15" rx="7" fill="#0b1325" stroke="${c}" stroke-width=".9" opacity="${rel?1:.25}"/><text class="m" x="${mx0}" y="${my0+2}" fill="${c}" font-size="8.2" font-weight="700" text-anchor="middle" opacity="${rel?1:.25}">${E(lbl)}</text>`);
});
$('mesh-svg').innerHTML=out.join('');
}
function selNode(n){
S.foc=S.foc===n?null:n;
Q('[data-n]').forEach(b=>b.classList.toggle('active',b.dataset.n===(S.foc||'all')));
const nm=getNodes(),d={apps:`ỨNG DỤNG ĐANG NỐI: ${S.apps.length?S.apps.join(', '):'T3 Code, Tquota'} · Proxy :9781`,win:`MÁY CÔNG TY (${nm.win.n}): Máy làm việc chính (Code/AutoCAD) · IP ${nm.win.ip}`,sv:`HUB 24/7 (${nm.sv.n}): Máy chủ Linux trung tâm đặt Tquota & Relay 3 máy (LAN 2.8ms tới nhà)`,home:`MÁY NHÀ (${nm.home.n}): 12T Ryzen · Quadro K4000 · Kho 340GB (F:\\ChimeraColdVault)`,hyp:`6 TÍNH NĂNG MỞ RỘNG: Bifrost · Continuum · Darwin · CAS 340G · Hydra ISP · Immune ZK`}[S.foc];
if(d)T('ins-title',d);else renMesh();
drawTopo();renFl(S.fl,1);
}
function drawCharts(){
const P=(id,fn)=>{const c=$(id);if(!c)return;const r=c.getBoundingClientRect();if(r.width<10||r.height<10)return;const d=mn(2,devicePixelRatio||1),W=M.round(r.width*d),H=M.round(r.height*d);if(c.width!==W||c.height!==H){c.width=W;c.height=H;}const x=c.getContext('2d');x.setTransform(d,0,0,d,0,0);x.clearRect(0,0,r.width,r.height);x.font='600 9px ui-monospace,Consolas,monospace';
const ln=(p,cl,w,da)=>{x.save();x.strokeStyle=cl;x.lineWidth=w||1.6;if(da)x.setLineDash(da);x.beginPath();p.forEach(([X,Y],i)=>i?x.lineTo(X,Y):x.moveTo(X,Y));x.stroke();x.restore();};
const ar=(p,cl,al,b)=>{x.save();x.fillStyle=cl;x.globalAlpha=al;x.beginPath();x.moveTo(p[0][0],b);p.forEach(([X,Y])=>x.lineTo(X,Y));x.lineTo(p[p.length-1][0],b);x.closePath();x.fill();x.restore();};
const dt=(X,Y,rd,cl)=>{x.fillStyle=cl;x.beginPath();x.arc(X,Y,rd,0,6.283);x.fill();};
const tx=(s,X,Y,cl)=>{x.fillStyle=cl||'#94a3b8';x.fillText(s,X,Y);};
const grid=(pL,pT,pw,ph,rows)=>{for(let i=0;i<=rows;i++){const y=pT+ph*i/rows;ln([[pL,y],[pL+pw,y]],'rgba(51,74,116,.35)',1);}};
fn(x,r.width,r.height,ln,ar,dt,tx,grid);
};
P('c-ram',(x,W,H,ln,ar,dt,tx,grid)=>{
const pL=25,pT=11,pw=W-pL-5,ph=H-18,my=v=>pT+ph-clm(v,0,90)/90*ph;
grid(pL,pT,pw,ph,3);tx('80M',1,my(80)+3,C4);tx('40M',1,my(40)+3);tx('0',9,pT+ph+3);
ln([[pL,my(80)],[pL+pw,my(80)]],C4,1,[4,3]);
[[R.s,C1],[R.w,C0]].forEach(([a,cl])=>{const p=a.map((v,i)=>[pL+i*pw/(a.length-1),my(v)]);ar(p,cl,.13,pT+ph);ln(p,cl,1.7);dt(...p[p.length-1],2.5,cl);});
tx(`Máy này ${S.wR.toFixed(0)}M`,pL+4,9,C0);tx(`Hub ${S.sR.toFixed(0)}M`,pL+76,9,C1);tx('Max 80M',W-46,9,C4);
});
P('c-kal',(x,W,H,ln,ar,dt,tx,grid)=>{
const pL=28,pT=11,pw=W-pL-5,ph=H-18,lo=mx(0,mn(...R.kr)-2),hi=mx(lo+8,mx(...R.kr)+2),my=v=>pT+ph-(clm(v,lo,hi)-lo)/(hi-lo)*ph;
grid(pL,pT,pw,ph,2);tx(`${hi.toFixed(0)}ms`,1,pT+4);tx(`${lo.toFixed(0)}ms`,1,pT+ph+3);
const ep=R.ke.map((v,i)=>[pL+i*pw/(R.ke.length-1),my(v)]);
ar(ep,C1,.14,pT+ph);ln(ep,C1,1.8);dt(...ep[ep.length-1],2.6,'#fff');
tx(`Độ trễ TB: ${S.kx.toFixed(1)} ms`,pL+4,9,C1);
});
P('c-ph',(x,W,H,ln,ar,dt,tx,grid)=>{
const pL=26,pT=11,pw=W-pL-5,ph=H-18;
grid(pL,pT,pw,ph,2);tx('100%',1,pT+4);tx('0%',8,pT+ph+3);
const pts=R.ph.map((q,i)=>[pL+i*pw/(R.ph.length-1),pT+ph*(1-clm(q.x,0,1))]);
const gpts=R.ph.map((q,i)=>[pL+i*pw/(R.ph.length-1),pT+ph*(1-clm(q.y,0,1))]);
ar(pts,C0,.12,pT+ph);ln(pts,C0,1.6);ln(gpts,C3,1.6);
tx(`CPU ${S.cpu|0}%`,pL+4,9,C0);tx(`GPU ${S.gu|0}%`,pL+54,9,C3);
});
P('c-ht',(x,W,H,ln,ar,dt,tx)=>{
const lw=70,cw=(W-lw-4)/16,rh=(H-13)/5;
tx('HOẠT ĐỘNG 5 LỚP HẠ TẦNG',1,9,C5);
R.hn.forEach((nm,r)=>{const y0=12+r*rh;tx(nm,1,y0+rh*.74,'#cbd5e1');for(let k=0;k<16;k++){const v=R.ht[r][k];x.fillStyle=v>.75?C1:v>.5?C5:v>.26?'#0284c7':'#16223a';x.fillRect(lw+k*cw+1,y0+1.5,mx(2,cw-2.2),mx(3,rh-3));}});
});
}
function renFl(fl,keep){
if(!fl)return;
if(!keep&&fl.length){const n=fl[0].id;if(n>S.lf&&S.lf){S.si=0;pTr(fl[0].lane||'wire',`${OP[fl[0].op]||fl[0].op} (${fl[0].ms}ms)`,fl[0].ok?'ok':'er');}S.lf=mx(S.lf,n);S.fl=fl;C.flowsSeen=fl.length;}
const f=S.flt,fn=S.foc;
const rows=S.fl.filter(x=>{
if(f==='apps'&&!/APP_ATTACH/.test(x.op))return false;
if(f==='sync'&&!/MYCELIUM|HYPERION|VSA|PULSE|SYNC|PHANTOM/.test(x.op))return false;
if(f==='egress'&&!/EGRESS|DLP|HYDRA|IMMUNE/.test(x.op))return false;
if(f==='compute'&&!/BIFROST|DARWIN|CAS|PTX|DREAM/.test(x.op))return false;
if(fn==='apps'&&!/APP_ATTACH|EGRESS/.test(x.op))return false;
if(fn==='hyp'&&!/HYPERION/.test(x.op))return false;
if(fn==='home'&&!/DaoChienThang|BIFROST|CAS|DARWIN|CONTINUUM/i.test(x.src+x.dst+x.op+x.detail))return false;
if(fn==='sv'&&!/svhome|MYCELIUM|IMMUNE|SYNC/i.test(x.src+x.dst+x.op+x.detail))return false;
return true;
});
T('w-ct',`(${rows.length})`);
const bc=x=>!x.ok?'er':/HYPERION|MYCELIUM/.test(x.op)?'ok':/APP_ATTACH/.test(x.op)?'in':'tl';
$('flow-feed').innerHTML=`<table class="ftbl"><thead><tr><th>Giờ</th><th>Hoạt động</th><th>Đường đi</th><th>Độ trễ</th><th>Chi tiết</th></tr></thead><tbody>`+
(rows.length?rows.slice(0,20).map(x=>{const idx=S.fl.indexOf(x);return`<tr class="${idx===S.si?'sel':''}" onclick="selFl(${idx})"><td class="mu">${E(x.ts)}</td><td><span class="badge ${bc(x)}">${E(OP[x.op]||x.op)}</span></td><td><b>${E(x.src)}</b> <span class="in">→</span> <b>${E(x.dst)}</b></td><td class="${x.ok?'ok':'er'}">${x.ms} ms</td><td class="mu">${E(x.detail||'ok')}</td></tr>`;}).join(''):`<tr><td colspan="5" class="mu" style="padding:12px;text-align:center">Chưa có sự kiện khớp bộ lọc.</td></tr>`)+`</tbody></table>`;
}
function selFl(i){S.si=i;const c=S.fl[i];if(c)T('ins-title',`Sự kiện #${c.id} · ${OP[c.op]||c.op} (${c.src} → ${c.dst}) · ${c.ms}ms · ${c.detail||'ok'}`);renFl(S.fl,1);}
function setFlt(k){S.flt=k;Q('.flt').forEach(b=>b.classList.toggle('active',b.dataset.f===k));renFl(S.fl,1);}
const log=t=>{T('h-out',t);T('t-out',t);};
async function api(u,b){const r=await fetch(u,b!==undefined&&b!==null?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}:undefined),t=await r.text();let j;try{j=JSON.parse(t);}catch(_){j={raw:t};}if(!r.ok)throw new Error(j.error||r.statusText);return j;}
async function rq(u,b,tag){log(`Dang chay [${tag||u}]...`);try{const r=await api(u,b);const sm=sumRes(tag||'CMD',r);if(tag)pTr(tag,sm.slice(0,70),r.ok===false?'er':'ok');log(sm+'\n'+JSON.stringify(r));await pulse();return r;}catch(e){log(`LOI [${tag}]: ${e.message}`);}}
const act=k=>A[k]&&rq(A[k][0],A[k][2]===undefined?{}:A[k][2],A[k][1]);
const togC=n=>n==='connect'?log('Cong chinh :9780 luon bat.'):rq('/v1/cartridges',{name:n,enabled:!S.ct[n]},'MODULE');
const bW=w=>runB(P2+'benchmark',{wave:w});
async function runB(u,b={}){const r=await rq(u,b,'BENCH');if(r&&r.ideas){selSec('galactic');$('h-tb').innerHTML='<table class="tbl"><thead><tr><th>Idea</th><th>Result</th><th>OK</th></tr></thead><tbody>'+Object.values(r.ideas).slice(0,29).map(x=>`<tr><td>${E(x.name)}</td><td class="in">${E(x.after)}</td><td class="${x.ok?'ok':'er'}">${x.ok?'PASS':'FAIL'}</td></tr>`).join('')+'</tbody></table>';}}
function tac(){S.tac=!S.tac;document.body.classList.toggle('tac',S.tac);$('b-tac').classList.toggle('act',S.tac);}
function selSec(id){Q('.tab').forEach(t=>t.classList.toggle('active',t.dataset.id===id));Q('.dpn').forEach(p=>p.classList.remove('active'));const p=$('pane-'+id);if(p)p.classList.add('active');}
const oPal=()=>{$('spotlight-modal').classList.add('open');$('spotlight-input').focus();},cPal=()=>$('spotlight-modal').classList.remove('open');
async function xPal(){
const q=($('spotlight-input').value||'').trim(),l=q.toLowerCase();if(!q)return;
if(l==='fed'||l==='federated'){cPal();return setMode('federated');}
if(l==='spore'||l==='spore_only'){cPal();return setMode('spore_only');}
if(l==='island'){cPal();return setMode('island');}
const al={probe:'mprobe',solar:'msolar',vault:'mvault',spull:'mspore',tp:'mtp',bifrost:'bif',cont:'cont',darwin:'darw',cas:'hcas',hydra:'hyd',immune:'himm',bench:'hben'};
if(al[l]){cPal();return act(al[l]);}if(A[l]){cPal();return act(l);}if(l==='compact'||l==='tactical'){cPal();return tac();}
try{T('spotlight-out',JSON.stringify(await api('/api/hyperdrive/search?q='+encodeURIComponent(q)+'&limit=12'),null,2));}catch(e){T('spotlight-out','Loi: '+e.message);}
}
function pTr(k,m,c){R.tr.push([new Date().toTimeString().slice(0,8),k,m,c||'in']);if(R.tr.length>18)R.tr.shift();$('t-lg').innerHTML=R.tr.slice(-10).map(([t,k2,m2,c2])=>`<div><span class="mu">${t}</span> <b class="${c2}">${E(k2)}</b> ${E(m2)}</div>`).join('');}
function sKal(o){const p=S.kp+.08,K=p/(p+1.2);S.kx+=K*(o-S.kx);S.kp=(1-K)*p;psh(R.kr,o);psh(R.ke,S.kx);}
function upB(z,ph,init){
if(z&&z.daemon_ram_mb!=null){S.wR=+z.daemon_ram_mb;if(z.host_free_ram_gb!=null)S.wFree=+z.host_free_ram_gb;if(init)R.w.fill(S.wR);else psh(R.w,S.wR);T('tz',`${S.wR.toFixed(1)}/80 MB`);}
if(ph&&ph.direct_rtt_ms!=null){S.rtt=+ph.direct_rtt_ms;S.tx=ph.tx_bytes||0;S.rx=ph.rx_bytes||0;if(init){S.kx=S.rtt;R.kr.fill(S.rtt);R.ke.fill(S.rtt);}else sKal(S.rtt);}else if(!init)sKal(S.kx);
}
let _pB=0,_bl=0;
async function pulse(){
if(document.hidden||_pB)return;_pB=1;
try{
const p=await api('/api/pulse'),{zero_weight:z={},phantom:ph0={},peer:pr0,platform:pl}=p,ph=ph0.client||{},pr=pr0||S.pr;if(pr)S.pr=pr;
S.hb++;const d=$('hb-d');if(d){d.classList.add('hit');setTimeout(()=>d.classList.remove('hit'),150);}T('hb-l',`ONLINE #${S.hb}`);
upB(z,ph,0);
if(pr&&pr.zero_weight&&pr.zero_weight.daemon_ram_mb!=null){S.sR=+pr.zero_weight.daemon_ram_mb;if(pr.zero_weight.host_free_ram_gb!=null)S.sFree=+pr.zero_weight.host_free_ram_gb;T('tp',`${pr.node_name} ${S.sR.toFixed(1)} MB`);}
if(pl&&pl.organism&&pl.organism.peer_rss>0)S.sR=+pl.organism.peer_rss;
psh(R.s,S.sR);if(p.latest_event)T('te',`${p.latest_event.ts_local} ${p.latest_event.message}`);
if(pl){
if(pl.organism)S.org=pl.organism;if(pl.prism)S.prm=pl.prism;if(pl.mycelium&&pl.mycelium.mode)S.my=pl.mycelium;
S.cpu=+(pl.host_cpu_pct??S.cpu);if(pl.host_free_ram_gb!=null)S.wFree=+pl.host_free_ram_gb;
if(pl.gpu_name)S.gpuName=String(pl.gpu_name);if(pl.gpu_temp_c!=null)S.gt=+pl.gpu_temp_c;if(pl.gpu_util_pct!=null)S.gu=+pl.gpu_util_pct;
S.vf=+pl.vram_free_mb||S.vf;S.vt=+pl.vram_total_mb||S.vt;S.cu=+pl.colab_cu||S.cu;S.cm=String(pl.colab_mode||'SLEEP');
S.apps=pl.apps_online||[];S.appsL=pl.apps_linked||[];S.egR=pl.egress_requests||0;S.dlp=pl.egress_dlp_blocked||0;
T('tt2',`${(S.my.mode||'fed').toUpperCase()} · ${(S.my.peers||[]).length+1} máy`);
if(pl.cartridges){S.ct=pl.cartridges;$('c-ch').innerHTML=Object.entries(pl.cartridges).filter(([k])=>CD[k]).map(([k,v])=>`<div class="cc ${v?'bio':'off'}" onclick="togC('${E(k)}')"><div class="cn"><span>${E(k.replace(/_/g,' '))}</span><span class="${v?'ok':'er'}">${v?'BẬT':'TẮT'}</span></div><div class="cd">${E(CD[k])}</div></div>`).join('');}
const fed=S.my.mode==='federated',pm=S.prm||{},act=[fed?.9:(S.my.mode==='spore_only'?.55:.2),fed?.82:.25,pm.hit_pct!=null?clm(pm.hit_pct/100,.25,.98):.68,clm(.3+mn(.55,S.egR*.01),.25,.9),clm(.25+S.cpu/120,.2,.9)];
R.ht.forEach((row,i)=>psh(row,act[i]));psh(R.ph,{x:clm(S.cpu/100,.02,.98),y:clm(S.gu/100,.02,.98)});
}
if(p.flows)renFl(p.flows,0);
renKPIs();drawTopo();drawCharts();
if(p.status_etag&&p.status_etag!==_et)await refresh();
}catch(_){}finally{_pB=0;}
}
function sched(){pulse().finally(()=>setTimeout(sched,_bl?2500:1200));}
async function refresh(){try{const r=await fetch('/api/status',{headers:_et?{'If-None-Match':_et}:{}});if(r.status===304||!r.ok)return;_et=r.headers.get('ETag')||_et;const j=await r.json();upB(j.zero_weight,(j.phantom||{}).client,1);}catch(_){}}
window.onresize=()=>{drawCharts();};window.onblur=()=>_bl=1;window.onfocus=()=>{_bl=0;pulse();};
document.onvisibilitychange=()=>{if(!document.hidden)pulse();};
window.onkeydown=e=>{if((e.ctrlKey||e.metaKey)&&(e.key==='k'||e.key==='K'||e.code==='Space')){e.preventDefault();$('spotlight-modal').classList.contains('open')?cPal():oPal();return;}if(e.key==='Escape')return cPal();if(e.key==='Tab'){e.preventDefault();return tac();}if(['INPUT','TEXTAREA'].includes(document.activeElement.tagName))return;const k={'1':'mesh','2':'carts','3':'organs','4':'ops','0':'hyperdrive','x':'galactic','X':'galactic'}[e.key];if(k)selSec(k);};
$('m-bar').innerHTML=[['federated','Dùng chung 3M'],['spore_only','Chỉ nhận DNA'],['island','Độc lập']].map(([k,l])=>`<button class="mb" data-m="${k}" onclick="setMode('${k}')">${l}</button>`).join('');
$('fl-bar').innerHTML=[['all','Tất cả'],['sync','Lưới 3M'],['apps','App'],['egress','Bảo mật'],['compute','Tăng tốc']].map(([k,l])=>`<button class="flt ${k==='all'?'active':''}" data-f="${k}" onclick="setFlt('${k}')">${l}</button>`).join('');
$('s-tb').innerHTML=[['mesh','[1] 3 Máy & 6x'],['carts','[2] App'],['organs','[3] Nâng cao'],['ops','[4] Log'],['hyperdrive','[0] v9'],['galactic','[X] v12']].map(([k,l])=>`<button class="tab ${k==='mesh'?'active':''}" data-id="${k}" onclick="selSec('${k}')">${l}</button>`).join('');
$('ac-m').innerHTML=bt([['Quét 3 Máy',"act('mprobe')"],['Chọn Máy',"act('msolar')"],['Sao lưu Vault',"act('mvault')"],['Kéo Spore',"act('mspore')"],['Ngữ cảnh',"act('mtp')"],['Test cả 6',"act('hben')"]],'xs');
$('ac-h').innerHTML=bt([['Bench v9',"runB('/api/hyperdrive/benchmark')"],['Trạng thái',"rq('/api/hyperdrive/status')"],['PHANTOM',"act('ph')"]],'xs');
$('ac-g').innerHTML=bt([['Bench All 29',"bW('all')"],['v10',"bW('v10')"],['v11',"bW('v11')"],['v12',"bW('v12')"],['CHMC',"act('chmc')"]],'xs');
$('ac-o').innerHTML=bt([['Đồng bộ 2C',"act('sync2')"],['Học ban đêm',"act('dream')"],['Tự phục hồi',"act('autop')"],['Tquota Gate',"act('gate')"],['Trí nhớ Repo',"act('synes')"],['Ghi 60s',"act('freeze')"]],'xs');
$('t-act').innerHTML=bt([['Quét 3M',"act('mprobe')"],['Test 12T',"act('bif')"],['Phiên WIP',"act('cont')"],['Kho 340G',"act('hcas')"]])+'<button class="pri" onclick="tac()">Mở đủ</button>';
$('t-gr').innerHTML=[['MÁY NÀY','tz','in'],['HUB SVHOME','tp','ok'],['LƯỚI 3 MÁY','tt2','tl'],['MỚI NHẤT','te','wn']].map(([l,i,c])=>`<div class="tb2"><small class="mu">${l}</small><div id="${i}" class="mono ${c}">--</div></div>`).join('');
if(window.__INIT_STATE__)upB(window.__INIT_STATE__.zero_weight,(window.__INIT_STATE__.phantom||{}).client,1);else refresh();
renKPIs();drawTopo();drawCharts();setTimeout(sched,80);
</script>
</body>
</html>
"""


def _deflate_raw_b64(text: str, strip_indent: bool = False) -> str:
    if strip_indent:
        text = "\n".join(line.lstrip(" ") for line in text.splitlines())
    comp = zlib.compressobj(level=9, wbits=-zlib.MAX_WBITS)
    return base64.b64encode(comp.compress(text.encode("utf-8")) + comp.flush()).decode("ascii")


def _packed_template(html: str) -> str:
    # Standalone source loads and edits to the template still work with stdlib alone.
    if __package__:
        try:
            from . import _dashboard_deflate as cached
        except ImportError:
            pass
        else:
            if hashlib.sha256(html.encode("utf-8")).hexdigest() == cached.SOURCE_SHA256:
                return cached.RAW_DEFLATE_B64
    return _deflate_raw_b64(html, strip_indent=True)


_RAW_DEFLATE_B64 = _packed_template(UNIVERSE_DASHBOARD_HTML)


def build_kolmogorov_packed_html(init_state_json: str = "null", etag_json: str = '""') -> bytes:
    """Emit self-unpacking DecompressionStream('deflate-raw') capsule."""
    s_b64 = _deflate_raw_b64(init_state_json)
    boot = (
        "<!doctype html><meta charset=utf-8><title>CHIMERA v28</title>"
        "<body style=margin:0;background:#080d18;color:#38bdf8;font:12px/1 monospace;padding:12px>"
        "<!-- CHIMERA-HYPER v2.0 -->CHIMERA HẠ TẦNG 3 MÁY...<script>"
        "const _u=x=>new Response(new Blob([Uint8Array.from(atob(x),c=>c.charCodeAt(0))]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).text();"
        f"(async()=>{{const[h,s]=await Promise.all([_u('{_RAW_DEFLATE_B64}'),_u('{s_b64}')]);"
        f"document.open();document.write(h.replace('/*__INIT_STATE__*/null',()=>s).replace('/*__INIT_ETAG__*/\"\"',()=>JSON.stringify({etag_json})));document.close()}})();</script>"
    )
    return boot.encode("utf-8")
