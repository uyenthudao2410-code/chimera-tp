"""CHIMERA infrastructure loop-set console inspired by Google Antigravity Loop Set."""

from __future__ import annotations

import base64
import hashlib
import zlib
from functools import cache

UNIVERSE_DASHBOARD_HTML = r"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CHIMERA v32 — CHIMERA-HYPER v12.0 OMEGA-GALACTIC</title>
<style>
:root{--bg:#f6f8fc;--s1:#fff;--s2:#f8fafd;--s3:#f1f5fb;--bd:#dde4f0;--d2:#c7d3e6;--fg:#111827;--f2:#374151;--mu:#64748b;--bl:#1a73e8;--gr:#188038;--am:#d97706;--rd:#d93025;--vi:#6d28d9;--tl:#0f766e;--sh:0 6px 22px #0f172a0d;--sn:'Segoe UI',system-ui,sans-serif;--mn:ui-monospace,Consolas,monospace}
body.dark{--bg:#090d18;--s1:#101627;--s2:#151d33;--s3:#0c1120;--bd:#263455;--d2:#354770;--fg:#eef2ff;--f2:#cbd5e1;--mu:#8a97b8;--bl:#60a5fa;--gr:#34d399;--am:#fbbf24;--rd:#fb7185;--vi:#a78bfa;--tl:#2dd4bf;--sh:0 10px 26px #02061780}
*{box-sizing:border-box}html,body{margin:0;width:100%;min-height:100%;background:var(--bg);color:var(--fg);font:12.5px/1.4 var(--sn);overflow-x:hidden}
body.tac #app{display:none!important}body.tac #tactical-deck{display:flex}
.m,#mesh-svg text,.pill,.ds b,.kpi b,.ft,.pt,.dsb,.bl,.tag,.wsb,.out,.sph,.srw i{font-family:var(--mn)}
#mesh-svg text.s,.ft th,.pt th,.bg{font-family:var(--sn)}#mesh-svg text.sr{font:italic 14.5px Georgia,serif}
#mesh-svg text.b,.ct,.dt,.cn,.bg,.ds b,.kpi b,.sph b{font-weight:700}#mesh-svg text.tc{text-anchor:middle}#mesh-svg text.te{text-anchor:end}
.mu{color:var(--mu)}.ok{color:var(--gr)}.wn{color:var(--am)}.er{color:var(--rd)}.in{color:var(--bl)}.vi{color:var(--vi)}.tl{color:var(--tl)}
.f1{flex:1}.g4{gap:4px}.fw,.tags{flex-wrap:wrap}.m0,.card,#tw,#node-detail,#charts,.cb,#bottom,#flow-feed,.dpn,.ct,.kpi,.sp{min-width:0;min-height:0}.fs0,.ct i,.dot,.out,.rul i{flex-shrink:0}.cp,.nd,.cc,.ft tr,.pt tr.prw,button{cursor:pointer}
.el,.ds b,.kpi b,.cd,.ft td,.ch,.pill,button,.pt td{white-space:nowrap}.el,.ds b,.kpi b,.cd,.ft td{overflow:hidden;text-overflow:ellipsis}
#mesh-svg,.cv,.ds small,.kpi small,.ds b,.kpi b{display:block}.ds small,.kpi small,.ft th,.pt th{text-transform:uppercase}
.card,.br,.cb,.dpn,.cc,.pc,#node-detail,#tactical-deck,#app,.sp{display:flex;flex-direction:column}
.ch,.dh,.sb,.row,.ct,.dt,.cn,.pill,#ins,.bl,#gen-proposals>div,.tags,.sph,.srw{display:flex;align-items:center}
.ch,.dh,.sb,.cn,#ins,#top,.bl,.sph,.srw{justify-content:space-between}.row,.ch,.dh,.sb,.ct,.dt{gap:8px}
#app{max-width:1440px;margin:0 auto;gap:12px;padding:12px 16px 22px}
.card,.pc,#tactical-deck{background:var(--s1);border:1px solid var(--bd);border-radius:16px;box-shadow:var(--sh);overflow:hidden}
.specbar{height:3px;background:linear-gradient(90deg,#4285f4 0 28%,#ea4335 28% 50%,#fbbc04 50% 74%,#34a853 74% 100%)}
.ch{padding:9px 14px;border-bottom:1px solid var(--bd);background:var(--s2)}.ct,.dt{font-size:12px}.ct i,.dot{width:8px;height:8px;border-radius:50%;display:inline-block}
#top{flex-direction:row;align-items:center;padding:8px 16px;border-radius:14px}
.pill,.bt,.bf{border-radius:99px}.pill{gap:6px;padding:3px 10px;border:1px solid var(--d2);background:var(--s2);color:var(--f2);font-size:10px;font-weight:600}
.pill.lv,.tag.gr,button.bio,.mb.on-f{border-color:#18803855;background:#18803814;color:var(--gr)}
.pill.bi,.tag{border:1px solid #1a73e84d;background:#1a73e812;color:var(--bl)}
.dot.p{background:var(--gr);box-shadow:0 0 8px #34a85388}.seg{display:inline-flex;background:var(--s3);border:1px solid var(--bd);border-radius:9px;padding:2px;gap:2px}
button,input,.ds,.kpi,.cc,.wsb,.sp,.srw{background:var(--s2);border:1px solid var(--bd);border-radius:9px;padding:6px 8px}
button,input{font:600 10.5px var(--sn);color:var(--fg);border-color:var(--d2);padding:4.5px 10px;outline:0}
button:hover,.tab.active,.flt.active,.cc:hover,.srw:hover{border-color:var(--bl);background:#1a73e814;color:var(--bl)}
button.pri{background:var(--bl);border-color:var(--bl);color:#fff}
a.rmt{display:inline-flex;align-items:center;gap:5px;text-decoration:none;font:700 10.5px var(--sn);color:#fff;padding:4.5px 11px;border-radius:9px;background:linear-gradient(135deg,#0ea5e9,#10b981);border:1px solid #22d3ee88;box-shadow:0 3px 12px #0ea5e938;transition:transform .14s,box-shadow .2s}
a.rmt:hover{transform:translateY(-1px);box-shadow:0 5px 16px #10b98155}
a.rmt i{width:6px;height:6px;border-radius:50%;background:#ecfeff;box-shadow:0 0 8px #fff;animation:rmp 2s infinite}
@keyframes rmp{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.45;transform:scale(1.35)}}
button.xs,.tab,.flt,.mb{padding:3.5px 8.5px;font-size:10px}.mb{border-color:transparent;background:0;color:var(--mu)}
.mb.on-s{background:#0f766e1a;border-color:#0f766e55;color:var(--tl)}.mb.on-i,.tag.am{background:#d9770618;border-color:#d9770655;color:var(--am)}
#tw{background:var(--s1);padding:4px 8px 0}#mesh-svg{width:100%;height:500px}
.nd:hover rect.box{stroke:var(--bl)!important;stroke-width:1.7}.nd.dim,.fp.dim{opacity:.25}
.fp,.fdot{fill:none;stroke-linecap:round}.fdot{stroke-dasharray:3 16;animation:flw 2.8s linear infinite}
@keyframes flw{to{stroke-dashoffset:-38}}.spin{animation:spn 24s linear infinite}@keyframes spn{to{transform:rotate(360deg)}}
#ins{padding:7px 14px;border-top:1px solid var(--bd);background:var(--s2);font-size:11px;gap:12px}
#specs{display:grid;grid-template-columns:1.15fr .9fr .95fr;gap:10px;padding:10px 14px 12px;border-top:1px solid var(--bd);background:var(--s2)}
.sp{background:var(--s1);border-radius:11px;padding:9px 11px;gap:5px}.sph{font-size:9.6px;border-bottom:1px solid var(--bd);padding-bottom:4px}.sph span{color:var(--mu)}
.srw{padding:3.5px 7px;border-radius:7px;font-size:10px}.srw i{font-style:normal;font-weight:600;font-size:9.3px;color:var(--mu)}
.rul{display:flex;gap:6px;font-size:10px;line-height:1.35;color:var(--f2)}.rul i{width:6px;height:6px;border-radius:50%;margin-top:4px}
#charts,.dg{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}.dg{gap:6px}
.cb{padding:10px 12px;gap:7px;flex:1}.kr,.cg{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}
.kpi{padding:5px 7px}.ds small,.kpi small{font-size:8.6px;color:var(--mu)}.ds b,.kpi b{font-size:11.2px;margin-top:2px}.cv{width:100%;height:66px}
#bottom{display:grid;grid-template-columns:1.05fr 1.25fr;gap:12px}#flow-feed{max-height:368px;overflow-y:auto}
.ft,.pt{width:100%;border-collapse:collapse;font-size:10.5px;line-height:1.38}.ft th,.pt th{color:var(--mu);font-size:9.5px;font-weight:600;text-align:left;border-bottom:1px solid var(--bd);padding:6px 8px}
.ft th{position:sticky;top:0;background:var(--s3);z-index:1}.ft td,.pt td{padding:5.5px 8px;border-bottom:1px solid var(--bd);max-width:220px}
.ft tbody tr:hover,.ft tbody tr.sel,.pt tr.prw:hover{background:#1a73e810}
.bg,.tag{padding:2px 6px;border-radius:6px;font-size:9.2px}.bg{display:inline-block;border:1px solid currentColor}
#node-detail{margin:10px 12px 2px;padding:10px 12px;gap:8px;border:1px solid var(--d2);border-radius:11px;background:var(--s2)}
.dh{border-bottom:1px solid var(--bd);padding-bottom:6px}.dsb,.bl{font-size:9.8px;color:var(--mu)}.bl{color:var(--f2)}.br{gap:3px}
.bt{height:6px;background:var(--bd);overflow:hidden}.bf{height:100%}.tags{gap:5px}
.dpn{display:none;flex:1;overflow:auto;padding:8px 12px;gap:8px}.dpn.active{display:flex}
.cc{gap:2px}.cc.bio{border-color:#18803855;background:#1880380e}.cc.off{opacity:.65}.cn{font-size:10.5px;gap:5px}.cd{font-size:9.3px;color:var(--mu)}.wsb{font-size:10px;line-height:1.4;color:var(--f2)}
.out{background:var(--s3);border-top:1px solid var(--bd);padding:7px 12px;font-size:10px;line-height:1.38;color:var(--tl);height:48px;overflow:auto;white-space:pre-wrap}
#gen-proposals>div{gap:6px;flex-wrap:wrap;margin-top:4px}
#spotlight-modal{position:fixed;inset:0;z-index:50;display:none;align-items:flex-start;justify-content:center;padding-top:78px;background:#0f172a66}#spotlight-modal.open{display:flex}
.pc,#tactical-deck{padding:14px;gap:9px;border-color:var(--bl)}.pc{width:min(540px,92vw)}#tactical-deck{position:fixed;inset:12px;z-index:30;display:none;overflow:auto;border-color:var(--d2)}
@media(max-width:1160px){#charts,.dg{grid-template-columns:repeat(2,minmax(0,1fr))}#bottom,#specs{grid-template-columns:1fr}}
@media(max-width:680px){#top{flex-direction:column;align-items:stretch;gap:7px;padding:9px 11px}#top>.row{flex-wrap:wrap;flex-shrink:1}#top>.row>.mu{display:none}#btn-remote-hub{order:-1;padding:6px 13px;font-size:12px}#charts{grid-template-columns:1fr}#mesh-svg{height:260px}}
</style>
</head>
<body>
<!-- CHIMERA-HYPER v2.0 OMNISCIENCE v24 -->
<div id="app">
<header id="top" class="card">
<div class="row m0"><span style="font:800 15px var(--sn);letter-spacing:-.02em"><b style="color:#4285f4">C</b><b style="color:#ea4335">H</b><b style="color:#fbbc04">I</b><b style="color:#4285f4">M</b><b style="color:#34a853">E</b><b style="color:#ea4335">R</b><b style="color:#4285f4">A</b></span><span class="mu m" style="font-size:10.5px">/ Infrastructure / Loop Set</span><span class="pill lv"><span class="dot p"></span><span id="hb-l">ONLINE #0</span></span><span class="pill bi cp" id="h-mode" onclick="sS('mesh')">Dùng chung</span><span class="mu el m" style="font-size:10px" id="h-sub">Đang đồng bộ...</span></div>
<div class="row fs0" style="gap:6px"><div class="seg" id="m-bar"></div><span class="pill" id="h-win">RAM --/80M</span><a class="rmt" id="btn-remote-hub" href="/remote"><i></i>Remote</a><button class="bio" onclick="act('mprobe')">Quét lưới</button><button id="th-b" onclick="togTh()">Tối</button><button onclick="tac()">Gọn</button><button class="pri" onclick="oP()">Ctrl+K</button></div>
</header>
<section id="hero" class="card">
<div class="specbar"></div>
<div id="tw"><svg id="mesh-svg" viewBox="0 0 1160 500" preserveAspectRatio="xMidYMid meet"></svg></div>
<div id="specs">
<div class="sp"><div class="sph"><b>OUTPUT</b><span>live telemetry · json</span></div><pre id="sp-out" class="m" style="margin:0;font-size:9.6px;line-height:1.45;color:var(--f2);white-space:pre-wrap"></pre></div>
<div class="sp"><div class="sph"><b>TOOLS</b><span id="sp-tl-h">6 MCP</span></div><div id="sp-tl" class="br g4"></div></div>
<div class="sp"><div class="sph"><b>RULES</b><span>7 invariant laws</span></div><div id="sp-rl" class="br" style="gap:5px"></div></div>
</div>
<div id="ins"><span class="el f1" id="i-ti">Đang đồng bộ...</span><span class="mu m fs0" id="i-po">—</span><button class="xs" onclick="sN(null)">Toàn thực thể</button></div>
</section>
<section id="charts"></section>
<section id="bottom">
<article class="card"><div class="ch"><span class="ct"><i style="background:var(--gr)"></i>Dòng chảy Thực thể Trực tiếp <span class="mu m" id="w-ct">(0)</span></span><div class="row g4" id="fl-bar"></div></div><div id="flow-feed"></div></article>
<article class="card">
<div class="ch"><span class="ct"><i style="background:var(--bl)"></i>Kiểm soát &amp; Quản trị Thực thể <span class="ok m" id="c-cnt">—</span></span><div class="row g4" id="s-tb"></div></div>
<aside id="node-detail"></aside>
<div id="pane-mesh" class="dpn active"><div id="m-peers" class="wsb"></div><details open style="font-size:10.5px"><summary class="tl cp" style="font-weight:700">Tiến hóa tự chủ GENESIS</summary><div id="gen-proposals"></div></details><div id="h-cards" class="cg"></div><div class="row g4 fw" id="ac-m"></div></div>
<div id="pane-carts" class="dpn"><div id="a-bx" class="wsb"></div><div id="c-ch" class="cg"></div></div>
<div id="pane-hyperdrive" class="dpn"><div class="row fw" id="ac-h"></div></div>
<div id="pane-galactic" class="dpn"><div class="row fw" id="ac-g"></div></div>
<div class="out" id="h-out">Sẵn sàng — Bấm thẻ Node để soi.</div>
</article>
</section>
</div>
<section id="tactical-deck"><div class="sb"><b>CHIMERA // GỌN</b><div class="row"><a class="rmt" href="/remote"><i></i>Remote</a><button onclick="act('mprobe')">Quét lưới</button><button class="pri" onclick="tac()">Mở đầy đủ</button></div></div><div class="out" id="t-out" style="height:280px">--</div></section>
<div id="spotlight-modal" onclick="if(event.target===this)cP()"><div class="pc"><div class="sb"><b class="in">Ctrl+K</b><button onclick="cP()">ESC</button></div><div class="row"><input id="spotlight-input" class="f1" placeholder="mprobe / over / sent / island" onkeydown="if(event.key==='Enter')xP()"><button class="pri" onclick="xP()">Chạy</button></div><div class="out" id="spotlight-out" style="height:180px">Gõ lệnh...</div></div></div>
<script>
window.__INIT_STATE__=/*__INIT_STATE__*/null;let _et=/*__INIT_ETAG__*/"";
(()=>{
const $=i=>document.getElementById(i),Q=s=>document.querySelectorAll(s),T=(i,v)=>{const e=$(i);if(e)e.textContent=v;},Ts=o=>{for(const[k,v]of Object.entries(o))T(k,v);},E=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),M=Math,mn=M.min,mx=M.max,F=(v,d=1)=>Number(v).toFixed(d),psh=(a,v)=>{a.push(v);a.shift();},clm=(v,a,b)=>mx(a,mn(b,v)),bt=a=>a.map(([l,k])=>`<button class="xs" onclick="act('${k}')">${l}</button>`).join(''),safe=fn=>{try{fn();}catch(e){console.error('[CHIMERA UI]',e);}};
const P7='/v1/',P5=P7+'topology/',GP=['noosphere/','hyperdesk/','topology/','hyperion/','omega/'],MS={federated:'Dùng chung',spore_only:'Chỉ nhận DNA',island:'Độc lập'},RV={workstation:'Workstation',hub:'Hub 24/7',home_forge:'Vault',peer:'Peer'},A={b9:['/api/hyperdrive/benchmark',{}],b29:['/api/galactic/benchmark',{wave:'all'}]};
'sync2|0sync|1,gate|0deploy-gate?service=tquota,cryo|1cryo|0,thaw|1thaw|0,mprobe|2probe|0,msolar|2solar-plan|2,mtp|2teleport/sync|0,mvault|2cold-vault/snapshot|0,mspore|2spore/pull|3,bif|3bifrost/verify|0,cont|3continuum/push|0,darw|3darwin/run|0,hcas|3cas/stats,himm|3immune/pull|0,hben|3benchmark|0,over|4overdrive/status,sent|4sentinel/status'.split(',').forEach(s=>{const[k,u,b]=s.split('|');A[k]=[P7+GP[+u[0]]+u.slice(1),b?[{},{timeout:3},{workload:'heavy_test'},{hatch:true}][+b]:null];});
const S={hb:0,w:30,s:0,fr:8,k:5.8,cp:10,gt:0,gu:0,gn:'CPU',cu:0,ap:[],eg:0,dl:0,ct:{},or:{},pm:{},my:{mode:'federated',peers:[]},g:null,ge:'',fl:[],lf:0,si:0,fo:null,ft:'all',pr:null,dk:0,hs:0};
const C=window.__CORTEX__={v:'32',webgl:false,flowsSeen:0};
const R={w:Array(30).fill(30),s:Array(30).fill(0),k:Array(30).fill(5.8),ph:Array.from({length:22},()=>({x:.1,y:.04})),hn:['LƯỚI','TÍNH TOÁN','QUOTA AI','PROXY','CỤC BỘ'],ht:Array.from({length:5},()=>Array(12).fill(.28))};
const hm=()=>S.dk?['#1a2240','#28416e','#38bdf8','#34d399','#fbbf24']:['#e6edf7','#93c5fd','#38bdf8','#34d399','#f59e0b'],hC=(H,v)=>H[v>.8?4:v>.62?3:v>.42?2:v>.22?1:0],gM=()=>S.g?.mode||S.my?.mode||'federated',onC=a=>a.filter(n=>n.online).length;
const V=k=>`var(--${k})`,gN=s=>String(s||'CPU').replace(/NVIDIA (GeForce )?/,'').slice(0,12),kpi=a=>a.map(([l,v,c])=>`<div class="kpi"><small>${l}</small><b class="${c||''}">${E(v)}</b></div>`).join(''),ds=(l,v,c)=>`<div class="ds"><small>${l}</small><b class="${c||''}">${E(v)}</b></div>`,rm=(n,l)=>`<a class="rmt" href="/remote?peer=${encodeURIComponent(n)}&amp;tab=live"><i></i>${l}</a>`,cc=(t,s,d,f,cl='',sc='tl')=>`<div class="cc ${cl}" onclick="${f}"><div class="cn"><span>${E(t)}</span><span class="${sc}">${E(s)}</span></div><div class="cd">${E(d)}</div></div>`,tbl=(cl,hs,bd)=>`<table class="${cl}"><thead><tr>${hs.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${bd}</tbody></table>`;
const sR=(x,y,w,h,r,f,ex='')=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${f}"${ex}/>`,sC=(x,y,r,f,ex='')=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${f}"${ex}/>`,sT=(x,y,t,f,sz,cl='')=>`<text x="${x}" y="${y}" fill="${f}" font-size="${sz}"${cl?' class="'+cl+'"':''}>${E(t)}</text>`,sSp=(x,y,r,c)=>`<path d="M${x},${y-r}Q${x},${y} ${x+r},${y}Q${x},${y} ${x},${y+r}Q${x},${y} ${x-r},${y}Q${x},${y} ${x},${y-r}Z" fill="${c}"/>`,sSt=a=>a.map(([o,c])=>`<stop offset="${o}%" stop-color="${c}"/>`).join('');
const fK=n=>n>=1e3?F(n/1e3)+'K':String(n|0),fOp=o=>o==='APP_ATTACH'?'Gắn App':String(o||'').replace(/^(HYPERION|MYCELIUM)_/,''),trm=(s,n)=>s.length>n?s.slice(0,n-1)+'…':s,fMs=v=>v>=1e3?F(v/1e3)+'s':M.round(v)+'ms';
const nSt=n=>{const cp=n.cp!=null?clm(M.round(n.cp),0,100):0,rp=n.rp!=null?clm(M.round(n.rp),0,100):(n.rt&&n.rf!=null?clm(M.round((1-n.rf/n.rt)*100),0,100):0);return[cp,rp,n.rf!=null?`${F(n.rf)}G`:n.rt?`${F(n.rt,0)}G`:'—'];};
const mkN=(id,name,o)=>({id,name,role:'peer',os:'',ip:'',lan:'',via:'direct',cpu_t:0,rt:0,gl:'',tools:[],caps:[],rtt:0,...o});
function gNod(){
const my=S.my||{},by=new Map(),add=(n,o)=>n&&by.set(n,mkN(n,n,o));
if(my.node)add(my.node,{local:1,role:my.role,os:my.os,ip:my.ip,lan:my.lan,cpu_t:my.cpu_t,rt:my.ram_gb,vault:!!my.vault});
for(const p of(my.peers||[]))add(p.n,{role:p.r,os:p.r==='hub'?'linux':'windows',ip:p.ip,lan:p.lan,via:p.via,cpu_t:p.cpu_t,rt:p.ram_gb,vault:p.vault,caps:p.caps||[],rtt:p.ms||0});
for(const g of(S.g?.nodes||[])){
const t=g.tensor||{},x=by.get(g.name)||mkN(g.id,g.name,{role:t.os==='linux'?'hub':'workstation'});
Object.assign(x,{id:g.id||x.id,local:!!g.local||x.local,online:!!g.online,gL:1,ring:g.ring,os:t.os||x.os,cpu_t:t.cpu_threads||x.cpu_t,cp:t.cpu_pct??x.cp,rf:t.free_ram_gb??x.rf,rp:t.ram_pct??x.rp,gt:t.gpu_tier||x.gt,vg:t.vram_gb||x.vg,sb:!!t.sandbox,tools:Array.isArray(t.tools)?t.tools:x.tools,rtt:g.rtt_ms??x.rtt});
if(!x.rt&&x.rf!=null&&x.rp!=null&&x.rp<99)x.rt=+F(x.rf/(1-x.rp/100));
by.set(g.name,x);
}
const arr=[...by.values()],ord={workstation:0,hub:1,home_forge:2,peer:3};
for(const n of arr){
if(n.local){n.online=1;n.cp??=S.cp;n.rf??=S.fr;if(S.gn!=='CPU')n.gl=gN(S.gn);}
n.gl||=n.caps.includes('quadro_k4000')?'Quadro K4000':n.gt==='cuda_modern'?(n.vg?`CUDA ${n.vg}G`:'CUDA'):n.role==='hub'?'Server 24/7':'CPU';
}
return arr.sort((a,b)=>(ord[a.role]??9)-(ord[b.role]??9)||a.name.localeCompare(b.name));
}
const nC=n=>V(!n.online?'am':n.role==='hub'?'gr':n.role==='home_forge'?'rd':'bl');
function dTop(){
const ns=gNod(),m=gM(),onN=onC(ns),foc=S.fo,actM=Object.values(S.ct||{}).filter(Boolean).length,stg=S.hb%6;
const[s1,s2,bd,d2,fg,mu,bl,gr,rd,am,vi,tl]='s1 s2 bd d2 fg mu bl gr rd am vi tl'.split(' ').map(V);
const bx=(x,y,w,h,r,ac,c=bl)=>sR(x,y,w,h,r,s1,` class="box" stroke="${ac?c:d2}" stroke-width="${ac?1.8:1}"`);
let o=`<defs><filter id="glw"><feDropShadow dx="0" dy="4" stdDeviation="9" flood-color="#1a73e8" flood-opacity="${S.dk?.36:.2}"/></filter><linearGradient id="swp" x1="0" y1="0" x2="1" y2="1">${sSt([[0,'#ec4899'],[55,'#8b5cf6'],[100,'#1a73e8']])}</linearGradient><linearGradient id="spg" x1="0" y1="0" x2="1" y2="1">${sSt([[0,'#4285f4'],[50,'#34a853'],[100,'#ea4335']])}</linearGradient></defs>${sSp(505,31,12,'url(#spg)')}${sT(595,40,'CHIMERA',fg,28,'s b tc')}<text x="580" y="64" class="sr tc"><tspan fill="${bl}">Loop Set. </tspan>${ns.slice(0,3).map((n,i)=>`<tspan fill="${i?i===1?gr:mu:bl}">${E(n.name)}${i<mn(ns.length,3)-1?' · ':''}</tspan>`).join('')}</text><text x="580" y="83" font-size="10.2" class="s tc"><tspan fill="${fg}" class="b">${ns.length} nút hạ tầng. 1 vòng lặp tự chủ. </tspan><tspan fill="${bl}" class="b">Xác thực Ed25519.</tspan></text>${sT(580,99,'NHỊP TIM · HỆ SINH THÁI · GPU/CAS · BẢO MẬT · KIỂM CHỨNG · LUẬT 7 <80M',mu,7.6,'tc')}`;
const cnt=mx(1,ns.length),cw=M.floor((1096-16*(cnt-1))/cnt),bw=(cw-40)/3;
ns.forEach((n,i)=>{
const x=32+i*(cw+16),c=nC(n),actN=foc?foc===n.id:!i,dm=foc&&foc!==n.id?' dim':'',[cp,,rT]=nSt(n),mxX=x+cw/2,toX=[364,580,796][i]||580,gx=(mxX+toX)/2;
o+=`<path class="fp${dm}" d="M${mxX},202 C${mxX},220 ${toX},218 ${toX},232" stroke="${c}" stroke-width="${actN?1.7:1.2}" ${actN?'':'stroke-dasharray="4 3"'} opacity="${actN?.85:.5}"/>${sC(gx,216,7.5,s1,` stroke="${c}" stroke-width="1.3" stroke-dasharray="2.5 1.8"`)}${sC(gx,216,2.4,c)}<g class="nd${dm}" onclick="sN('${E(n.id)}')"${actN?' filter="url(#glw)"':''}>${bx(x,112,cw,90,12,actN)}${sSp(x+17,131,5.5,c)}${sT(x+28,135,trm(n.name,18),fg,12.5,'s b')}${sR(x+cw-96,122,86,17,8.5,c,` fill-opacity=".11" stroke="${c}" stroke-opacity=".35"`)}${sT(x+cw-53,133.5,n.local?'controller':n.role==='hub'?'hub 24/7':'vault 340G',c,8.2,'b tc')}${sT(x+14,150,`${n.ip||'—'} · ${n.cpu_t||'?'}T · ${trm(n.gl,16)}`,mu,8.5)}`;
(n.local?[['RAM',F(S.w,0)+'M',1],['CPU',cp+'%',0],['GPU',S.gt>0?F(S.gt,0)+'°C':'OK',0]]:n.online?[['RAM',rT,1],['CPU',cp+'%',0],['RTT',n.rtt>0?fMs(n.rtt):'OK',0]]:[['RAM',rT,0],['LAN',trm(n.lan||'WOL',11),0],['NGỦ','WOL',1]]).forEach(([k,v,hi],ci)=>{const x0=x+14+ci*(bw+6);o+=`${sR(x0,158,bw,18,5,hi?(actN?bl:c):s2,` fill-opacity="${hi?(actN?.95:.16):1}" stroke="${hi?c:bd}"`)}${sT(x0+bw/2,170,`${k} ${v}`,hi&&actN?'#fff':hi?c:fg,8,'b tc')}`;});
o+=`<line x1="${x+12}" y1="183" x2="${x+cw-12}" y2="183" stroke="${bd}"/>${sT(x+14,195,`Trống ${rT} · ${n.os.toUpperCase()||'OS'}`,mu,8.3)}${sT(x+cw-14,195,n.local?'0ms · LOCAL':n.online?(n.rtt>0?fMs(n.rtt):'ONLINE'):'NGỦ · WOL',c,8.5,'b te')}</g>`;
});
if(!ns.length)o+=sT(580,156,S.ge||'Đang dò nút...',mu,12,'s tc');
const lp='M 290,256 L 870,256 A 94,94 0 0 1 870,444 L 290,444 A 94,94 0 0 1 290,256 Z';
o+=`<path class="fp" d="${lp}" stroke="${bd}" stroke-width="2.4"/><path class="fp" d="M 760,256 L 870,256 A 94,94 0 0 1 870,444 L 688,444" stroke="url(#swp)" stroke-width="2.8"/><path class="fdot" d="${lp}" stroke="${bl}" stroke-width="3"/>${sT(242,330,'TÍN HIỆU LÕI · LUẬT 7',mu,7.6,'b')}`;
[[242,344,bl,`RAM ${F(S.w)}M`],[324,344,gr,`Peer ${S.s>0?F(S.s,0)+'M':'—'}`],[242,361,tl,`RTT ${F(S.k)}ms`],[324,361,vi,`CPU ${S.cp|0}%`]].forEach(([mx,my,mc,mt])=>{o+=`${sC(mx+4,my-3,2.7,mc)}${sT(mx+11,my,mt,fg,8.6,'b')}`;});
o+=`${sC(580,350,60,'none',` stroke="${bd}" stroke-dasharray="3 4"`)}${sC(580,350,48,s2,` stroke="${d2}" stroke-width="1.2"`)}${sC(580,350,40,s1,` stroke="${bd}"`)}<g class="spin" style="transform-origin:580px 350px"><circle cx="580" cy="350" r="48" fill="none" stroke="url(#swp)" stroke-width="3" stroke-dasharray="78 224" stroke-linecap="round"/>${sC(580,296,3.2,bl)}${sC(634,350,2.8,gr)}${sC(580,404,2.8,'#c026d3')}${sC(526,350,2.6,am)}</g>${sSp(580,336,10,'url(#spg)')}${sT(580,354,'CHIMERA LOOP',mu,7.2,'b tc')}${sT(580,369,`nhịp #${S.hb}`,fg,10.5,'b tc')}${sT(580,381,`${F(S.w)}/80 MiB`,S.w>72?rd:gr,7.8,'b tc')}${sT(706,336,'HỆ SINH THÁI ĐANG CHẠY',mu,7.6,'b')}${sT(706,364,String(S.ap.length).padStart(2,'0'),fg,28,'b')}${sT(748,364,`/${actM} mô-đun`,mu,11,'s')}${sT(706,379,`${onN}/${ns.length} node · ${MS[m]||m} · ${S.eg} lượt`,mu,8.2)}`;
[[284,232,'1. Cảm biến & Nhịp',`RAM ${F(S.w,0)}M · CPU ${S.cp|0}%`,'LUẬT 7',bl,!stg,"act('cryo')"],[720,232,'3. Tải sâu GPU/CAS',`${gN(S.gn)} · ${S.cu|0} CU`,'PRISM',rd,stg===2,"act('hcas')"],[720,420,'4. Bảo mật & Mesh',`DLP ${S.dl} · ${S.eg} lượt`,'429 OK',bl,stg===3||stg===4,"act('sent')"],[502,420,'5. Kiểm chứng Lõi',`RTT ${F(S.k)}ms · xhigh`,'CHECK',gr,stg===5,"act('over')"],[284,420,'6. Tiến hóa GENESIS',`${(S.g?.topology?.shape||'p2p').toUpperCase()} · ${(S.g?.evolution?.proposals||[]).length} đề xuất`,'AUTO',vi,0,"sS('mesh')"]].forEach(([x,y,t,su,bg,c,aS,oc])=>{
o+=`<g class="nd" onclick="${oc}"${aS?' filter="url(#glw)"':''}>${bx(x,y,156,48,10,aS)}${sC(x+14,y+16,5,c,` fill-opacity=".14"`)}${sC(x+14,y+16,2.3,c)}${sT(x+24,y+19.5,t,fg,9.8,'s b')}${sT(x+12,y+36,su,mu,8)}${sR(x+108,y+29,42,13,6.5,aS?bl:s2)}${sT(x+129,y+38,bg,aS?'#fff':c,7.1,'b tc')}</g>`;
});
o+=`<g class="nd" onclick="sS('carts')">${bx(468,224,224,64,11,stg===1,gr)}${sC(482,239,4.5,gr,` fill-opacity=".16"`)}${sC(482,239,2,gr)}${sT(492,242,'2. Hệ sinh thái song song',fg,9.8,'s b')}${sT(682,242,`${S.ap.length} app`,gr,8.2,'b te')}`;
[['App gắn',S.ap.length+' live',bl],['Proxy',':9781',tl],['Mô-đun',actM+' bật',gr]].forEach(([k,v,c],wi)=>{const wx=476+wi*70;o+=`${sR(wx,250,66,30,6,s2,` stroke="${bd}"`)}${sT(wx+33,262,k,fg,7.8,'s b tc')}${sT(wx+33,274,v,c,7.8,'b tc')}`;});
$('mesh-svg').innerHTML=o+`</g><line x1="362" y1="468" x2="362" y2="495" stroke="${gr}" stroke-width="1.4"/><polygon points="358,491 366,491 362,498" fill="${gr}"/>`;
const lf=S.fl[0];
T('sp-out',`{\n  "mode": "${m}", "nodes": "${onN}/${ns.length}",\n  "ram_mb": ${F(S.w)}, "rtt_ms": ${F(S.k)}, "apps": ${S.ap.length},\n  "last": "${lf?`${fOp(lf.op)} ${lf.src}→${lf.dst} (${lf.ms}ms)`:'idle'}"\n}`);
$('sp-tl').innerHTML=[['MCP Super-Tools','6 eager · <25ms',"sS('hyperdrive')"],['Proxy & Sentinel',`:9781 · ${S.eg} lượt`,"act('sent')"],['App gắn lõi',`${S.ap.length} online`,"sS('carts')"],['GPU · Colab · CAS',`${gN(S.gn)} · ${S.cu|0} CU`,"act('hcas')"]].map(([a,b,f])=>`<div class="srw cp" onclick="${f}"><b>${a}</b><i>${E(b)}</i></div>`).join('');
T('sp-tl-h',`6 MCP · ${actM} mô-đun`);
$('sp-rl').innerHTML=[[S.w<80?gr:rd,`<b>Luật 7 &lt;80M:</b> lõi ${F(S.w)}M · peer ${S.s>0?F(S.s,0)+'M':'—'}`],[bl,`<b>Ed25519:</b> ${ns.filter(n=>n.gL&&n.online).length}/${ns.length} nút · ${MS[m]||m}`],[gr,`<b>Zero-WebGL:</b> 2D SVG/Canvas, 0% GPU`],[am,`<b>Air-Gap &amp; DLP:</b> chặn ${S.dl} · Overdrive OK`]].map(([c,t])=>`<div class="rul"><i style="background:${c}"></i><span>${t}</span></div>`).join('');
rDet(ns);
}
function rDet(ns){
const el=$('node-detail'),s=ns.find(n=>n.id===S.fo),m=gM();
if(!s){
const on=ns.filter(n=>n.online),tc=ns.reduce((a,n)=>a+(n.cpu_t||0),0),tf=ns.reduce((a,n)=>a+(n.rf||0),0),gn=on.filter(n=>n.gL).length;
el.innerHTML=`<div class="dh"><div><div class="dt"><i class="dot" style="background:var(--gr)"></i>Tổng quan Thực thể CHIMERA</div><div class="dsb">Tailscale · GENESIS v32 · ${MS[m]||m}</div></div><div class="tags">${ns.map(n=>`<span class="tag cp ${n.online?'gr':'am'}" onclick="sN('${E(n.id)}')">${E(n.name)} · ${n.online?'ON':'NGỦ'}</span>`).join('')}</div></div><div class="dg">${ds('Online',`${on.length}/${ns.length}`,'ok')}${ds('Ed25519',`${gn} Nút`,'in')}${ds('Tổng CPU',`${tc}T`)}${ds('RAM trống',`${F(tf)}G`,'tl')}</div>`+(on.length?`<div class="tags">${on.map(n=>rm(n.name,E(n.name))).join('')}</div>`:'');
return;
}
const c=nC(s),[cp,rp,rT]=nSt(s),pls=[...s.tools,...(s.sb?['wasmtime']:[]),...(s.vault?['vault-340G']:[])];
const bar=(l,v,p,cl)=>`<div class="br f1"><div class="bl"><span>${l}</span><span>${v}</span></div><div class="bt"><div class="bf" style="width:${p}%;background:${cl}"></div></div></div>`;
el.innerHTML=`<div class="dh"><div><div class="dt"><i class="dot" style="background:${c}"></i>${E(s.name)}</div><div class="dsb">${E(RV[s.role]||s.role)} · ${E(s.os.toUpperCase())} · ${E(s.gl)}</div></div><div class="row g4">${rm(s.name,'Remote')}${!s.online?`<button class="xs bio" onclick="wake('${E(s.id)}')">Đánh thức</button>`:''}<button class="xs" onclick="sN(null)">Đóng</button></div></div><div class="dg">${ds('Trạng thái',s.online?(s.gL?`ONLINE · R${s.ring||1}`:'ONLINE'):'NGỦ',s.online?'ok':'wn')}${ds('Trễ',s.local?'0ms':s.rtt>0?fMs(s.rtt):s.via,'in')}${ds('Tailscale',s.ip||'—')}${ds('LAN',s.lan||'—')}</div><div class="row" style="gap:12px">${bar(`CPU (${s.cpu_t||'?'}T)`,s.cp!=null?cp+'%':'—',cp,c)}${bar(`RAM (${s.rt?F(s.rt,0)+'G':'—'})`,rT,rp,V('tl'))}</div><div class="tags">${pls.length?pls.map(p=>`<span class="tag ${p==='wasmtime'?'gr':''}">${E(p)}</span>`).join(''):'<span class="tag am">Ngủ · Bấm Đánh thức</span>'}</div>`;
}
function sN(k){S.fo=(!k||k===S.fo)?null:k;rMsh();dTop();rFl(S.fl,1);}
const wake=id=>{const n=gNod().find(x=>x.id===id||x.name===id);return rq(P5+'wake',{name:n?n.name:id},'WOL');};
async function gAct(id,v,b){b.disabled=1;await rq(P7+'genesis/'+v,{id},'CANARY');await gRef();}
async function gRef(){
try{const r=await fetch(P7+'genesis/status'),d=await r.json();if(!r.ok)throw new Error(d.error||r.status);S.g=d;S.ge='';}
catch(e){S.ge='GENESIS: '+e.message;}
if(S.fo&&!gNod().some(n=>n.id===S.fo))S.fo=null;
safe(rKpi);safe(dTop);safe(rPrp);
}
function rPrp(){
const p=$('gen-proposals'),ev=S.g?.evolution;if(!ev){p.textContent=S.ge||'Chờ...';return;}
const ct=ev.mesh_signals||ev.signals,ps=(ev.proposals||[]).slice(-5).reverse();
p.innerHTML=`<small class="mu m">L:${ct.repetition} T:${ct.latency} R:${ct.resource} Q:${ct.quota} E:${ct.recurring_error}</small>`+(ps.length?ps.map(x=>`<div><span>Cache ${E(x.entries)} · ${x.source==='verified_spore'?'ZK>=15%':F(x.gain*100)+'%'} · ${E(x.state)}</span>${x.state==='proposed'?`<button class="xs bio" onclick="gAct('${E(x.id)}','approve',this)">Duyệt</button><button class="xs" onclick="gAct('${E(x.id)}','cancel',this)">Hủy</button>`:''}</div>`).join(''):'<div class="mu">Chưa có đề xuất.</div>');
}
function rMsh(ns,m,top){
ns=ns||gNod();m=m||gM();top=top||S.g?.topology||{};
const sel=ns.find(n=>n.id===S.fo),loc=ns.find(n=>n.local),on=onC(ns);
Q('.mb').forEach(b=>{b.className='mb'+(b.dataset.m===m?' '+({federated:'on-f',spore_only:'on-s',island:'on-i'}[m]):'');});
Ts({'h-mode':MS[m]||m,'i-ti':sel?`${sel.name} · ${RV[sel.role]||sel.role} · ${sel.ip||'—'} · ${sel.gl}`:(S.ge||`Lưới ${(top.shape||'p2p').toUpperCase()} · ${on}/${ns.length} online · ${S.ap.length} app`),'i-po':`${MS[m]||m} · ${ns.filter(n=>n.gL&&n.online).length} Ed25519`,'h-sub':loc?`${loc.name} · ${loc.ip||loc.os}`:'Đang đồng bộ...','c-cnt':`${on}/${ns.length} MÁY`});
$('m-peers').innerHTML=tbl('pt',['Máy','Vai trò','Tailscale','CPU · RAM','Trạng thái'],ns.map(n=>`<tr class="prw" onclick="sN('${E(n.id)}')"><td><span class="${n.online?'ok':'wn'}">●</span> <b>${E(n.name)}</b></td><td class="mu">${RV[n.role]||n.role}</td><td class="in">${E(n.ip||'—')}</td><td>${n.cpu_t||'?'}T · ${n.rf!=null?F(n.rf)+'G':'—'}</td><td class="${n.online?'ok':'wn'}">${n.local?'Máy này':n.online?(n.rtt>0?fMs(n.rtt):'Online'):'Ngủ'}</td></tr>`).join(''));
}
async function setMode(m){const r=await rq(P5+'mode',{mode:m,reason:'ui'},'MODE');if(r?.ok){S.my.mode=r.mode;await gRef();}}
function togTh(){S.dk=S.dk?0:1;document.body?.classList?.toggle('dark',!!S.dk);T('th-b',S.dk?'Sáng':'Tối');try{localStorage.setItem('ch_th32',S.dk?'d':'l');}catch{}safe(dTop);safe(dCh);}
function rKpi(){
const o=S.or||{},p=S.pm||{},my=S.my||{},m=gM(),gS=gN(S.gn),gT=S.gt>0?`${F(S.gt,0)}°C`:'OK';
const ns=gNod(),top=S.g?.topology||{},hb=ns.find(n=>n.id===top.primary)||ns.find(n=>n.role==='hub'),st=ns.find(n=>n.id===top.standby)||ns.find(n=>!n.local&&n.online&&n!==hb);
$('sil-list').innerHTML=kpi([['RAM LÕI',`${F(S.w)}/80M`,S.w>72?'er':'ok'],['TRỐNG',`${F(S.fr)}G`,S.fr<3?'wn':'in'],['CPU',`${S.cp|0}%`,S.cp>85?'wn':'ok']]);
$('net-kpi').innerHTML=kpi([['ONLINE',`${onC(ns)}/${ns.length}`,'ok'],['HUB',hb?hb.name:'—','in'],['LIÊN KẾT',st?st.name:(top.shape||'—').toUpperCase(),'tl']]);
$('gpu-kpi').innerHTML=kpi([[gS,`${gT} · ${S.gu|0}%`,S.gt>75?'er':'vi'],['VAULT',ns.find(n=>n.vault)?.name||'Nội bộ','tl'],['COLAB',`${S.cu|0} CU`,'in']]);
$('sub-kpi').innerHTML=kpi([['PRISM',p.hit_pct!=null?F(p.hit_pct)+'%':'OK','ok'],['TIẾT KIỆM',fK(p.saved_tok||0),'tl'],['KHÁNG THỂ',`${my.imm||0}`,'vi']]);
Ts({'h-win':`RAM ${F(S.w)}/80M`,'p-gov':S.w<80?'OK':'>80M','p-tun':m==='island'?'ISLAND':`${F(o.sync_rtt||S.k)}ms`,'p-tx':`RTT ${F(S.k)}ms · ${S.eg} lượt`,'th-r':`${gS} · Free ${F(S.fr)}G`,'p-cu':`${S.cu|0} CU`,'p-pl':`Bridge:${p.cb_on?'BẬT':'TẮT'} · App:${S.ap.length}`,'om-g':p.xhigh_ok===false?'LỖI':'xhigh 100%'});
$('a-bx').innerHTML=`<div><span class="in">App (${S.ap.length}):</span> ${S.ap.length?S.ap.map(E).join(' · '):'tquota · MCP'}</div><div class="mu">Proxy :9781 (${S.eg}) · DLP ${S.dl}</div>`;
rMsh(ns,m,top);
}
function dCh(){
const mu=S.dk?'#8a97b8':'#64748b',g2=S.dk?'#263455':'#e5ecf6',H=hm(),kLo=mx(0,mn(...R.k)-2),kHi=mx(kLo+8,mx(...R.k)+2),B='#1a73e8',G='#188038';
const P=(id,fn)=>{const c=$(id);if(!c)return;const r=c.getBoundingClientRect();if(r.width<10||r.height<10)return;const d=mn(2,devicePixelRatio||1),W=M.round(r.width*d),Ht=M.round(r.height*d);if(c.width!==W||c.height!==Ht){c.width=W;c.height=Ht;}const x=c.getContext('2d');x.setTransform(d,0,0,d,0,0);x.clearRect(0,0,r.width,r.height);x.font='600 9px ui-monospace,Consolas,monospace';fn(x,r.width,r.height);};
const ln=(x,p,cl,da)=>{x.save();x.strokeStyle=cl;x.lineWidth=1.7;if(da)x.setLineDash(da);x.beginPath();p.forEach(([X,Y],i)=>i?x.lineTo(X,Y):x.moveTo(X,Y));x.stroke();x.restore();};
[['c-ram',0,90,3,['80M','0'],`Máy ${F(S.w,0)}M${S.s>0?' · Peer '+F(S.s,0)+'M':''}`,B,[[R.w,B,1],...(S.s>0?[[R.s,G,1]]:[])],80],['c-kal',kLo,kHi,2,[`${F(kHi,0)}m`,`${F(kLo,0)}m`],`RTT ${F(S.k)}ms`,G,[[R.k,G,1]],0],['c-ph',0,1,2,['100%','0%'],`CPU ${S.cp|0}% · GPU ${S.gu|0}%`,B,[[R.ph.map(q=>q.x),B,1],[R.ph.map(q=>q.y),'#7c3aed',0]],0]].forEach(([id,lo,hi,rs,ax,hd,hc,ss,lim])=>P(id,(x,W,Ht)=>{
const pw=W-34,ph=Ht-20,my=v=>12+ph-(clm(v,lo,hi)-lo)/(hi-lo)*ph;
for(let i=0;i<=rs;i++){const y=12+ph*i/rs;ln(x,[[28,y],[28+pw,y]],g2);}
x.fillStyle=lim?'#d93025':mu;x.fillText(ax[0],1,16);x.fillStyle=mu;x.fillText(ax[1],4,15+ph);x.fillStyle=hc;x.fillText(hd,32,9);
if(lim)ln(x,[[28,my(lim)],[28+pw,my(lim)]],'#d93025',[4,3]);
ss.forEach(([a,cl,fl])=>{const p=a.map((v,i)=>[28+i*pw/(a.length-1),my(v)]);if(fl){x.save();x.fillStyle=cl;x.globalAlpha=.12;x.beginPath();x.moveTo(p[0][0],12+ph);p.forEach(([X,Y])=>x.lineTo(X,Y));x.lineTo(p[p.length-1][0],12+ph);x.closePath();x.fill();x.restore();}ln(x,p,cl);});
}));
P('c-ht',(x,W,Ht)=>{const lw=58,cw=(W-64)/12,rh=(Ht-14)/5;x.fillStyle='#0f766e';x.fillText('5 LỚP',1,9);R.hn.forEach((nm,r)=>{const y0=13+r*rh;x.fillStyle=mu;x.fillText(nm,1,y0+rh*.76);for(let k=0;k<12;k++){x.fillStyle=hC(H,R.ht[r][k]);x.fillRect(lw+k*cw+1,y0+1.5,mx(2,cw-2.4),mx(3,rh-3));}});});
}
function rFl(fl,keep){
if(!fl)return;if(!keep&&fl.length){const n=fl[0].id;if(n>S.lf&&S.lf)S.si=0;S.lf=mx(S.lf,n);S.fl=fl;C.flowsSeen=fl.length;}
const fn=S.fo,fc=gNod().find(n=>n.id===fn),rx={apps:/ATTACH/,sync:/IUM|ION|VSA|PULSE|SYNC/,egress:/EGRESS|DLP|HYDRA|IMM/,compute:/BIFROST|DARWIN|CAS|PTX|DREAM/}[S.ft];
const rows=S.fl.filter(x=>(!rx||rx.test(x.op))&&(!fc||[x.src,x.dst].includes(fc.name)||[x.src,x.dst].includes(fn)));
T('w-ct',`(${rows.length})`);const bc=x=>!x.ok?'er':/ION|IUM/.test(x.op)?'ok':/ATTACH/.test(x.op)?'in':'tl';
$('flow-feed').innerHTML=tbl('ft',['Giờ','Hoạt động','Đường đi','Trễ','Chi tiết'],rows.length?rows.slice(0,22).map(x=>{const i=S.fl.indexOf(x);return`<tr class="${i===S.si?'sel':''}" onclick="sFl(${i})"><td class="mu">${E(x.ts)}</td><td><span class="bg ${bc(x)}">${E(fOp(x.op))}</span></td><td><b>${E(x.src)}</b> <span class="in">→</span> <b>${E(x.dst)}</b></td><td class="${x.ok?'ok':'er'}">${x.ms}ms</td><td class="mu">${E(x.detail||'ok')}</td></tr>`;}).join(''):'<tr><td colspan="5" class="mu" style="text-align:center">Trống.</td></tr>');
}
function sFl(i){S.si=i;const c=S.fl[i];if(c)T('i-ti',`#${c.id} · ${fOp(c.op)} (${c.src} → ${c.dst}) · ${c.ms}ms · ${c.detail||'ok'}`);rFl(S.fl,1);}
function sFt(k){S.ft=k;Q('.flt').forEach(b=>b.classList.toggle('active',b.dataset.f===k));rFl(S.fl,1);}
const log=t=>Ts({'h-out':t,'t-out':t});
async function api(u,b){const r=await fetch(u,b!=null?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}:undefined),t=await r.text();let j;try{j=JSON.parse(t);}catch{j={raw:t};}if(!r.ok)throw new Error(j.error||r.statusText);return j;}
async function rq(u,b,tag){log(`[${tag}]...`);try{const r=await api(u,b);log((r?.ok===false?`LỖI [${tag}]: ${r.error||''}`:`OK [${tag}]`)+'\n'+JSON.stringify(r));await pulse();return r;}catch(e){log(`LỖI [${tag}]: ${e.message}`);}}
const act=k=>A[k]&&rq(A[k][0],A[k][1],k.toUpperCase());
const togC=n=>n==='connect'?log(':9780 luôn bật.'):rq(P7+'cartridges',{name:n,enabled:!S.ct[n]},'MOD');
const tac=()=>document.body.classList.toggle('tac'),oP=()=>{$('spotlight-modal').classList.add('open');$('spotlight-input').focus();},cP=()=>$('spotlight-modal').classList.remove('open');
function sS(id){Q('.tab').forEach(t=>t.classList.toggle('active',t.dataset.id===id));Q('.dpn').forEach(p=>p.classList.remove('active'));const p=$('pane-'+id);if(p)p.classList.add('active');}
async function xP(){const q=($('spotlight-input').value||'').trim(),l=q.toLowerCase();if(!q)return;if(MS[l]){cP();return setMode(l);}if(A[l]){cP();return act(l);}try{T('spotlight-out',JSON.stringify(await api('/api/hyperdrive/search?q='+encodeURIComponent(q)+'&limit=12'),null,2));}catch(e){T('spotlight-out','Lỗi: '+e.message);}}
const sd=(a,v,k,lo=.5,hi=88)=>a.forEach((_,i)=>{a[i]=clm(v+M.sin(i*k)*1.2,lo,hi);});
function ap(d,init){
if(!d)return;S.g||=d.genesis;
const z=d.zero_weight,ph=d.phantom?.client,pl=d.platform,pr=S.pr=d.peer||S.pr;
if(z?.daemon_ram_mb!=null){S.w=+z.daemon_ram_mb;S.fr=+(z.host_free_ram_gb??S.fr);init?sd(R.w,S.w,.45):psh(R.w,S.w);}
if(ph?.direct_rtt_ms!=null){const o=+ph.direct_rtt_ms;S.k=init?o:S.k*.7+o*.3;init?sd(R.k,o,.6,.4,99):psh(R.k,S.k);}else if(!init)psh(R.k,S.k);
S.s=+(pr?.zero_weight?.daemon_ram_mb??S.s);
if(pl){
if(pl.organism){S.or=pl.organism;if(pl.organism.peer_rss>0)S.s=+pl.organism.peer_rss;}
S.pm=pl.prism||S.pm;if(pl.mycelium?.mode)S.my=pl.mycelium;
S.cp=+(pl.host_cpu_pct??S.cp);S.fr=+(pl.host_free_ram_gb??S.fr);S.gn=pl.gpu_name?String(pl.gpu_name):S.gn;S.gt=+(pl.gpu_temp_c??S.gt);S.gu=+(pl.gpu_util_pct??S.gu);
S.cu=+pl.colab_cu||S.cu;S.ap=pl.apps_online||[];S.eg=pl.egress_requests||0;S.dl=pl.egress_dlp_blocked||0;
if(pl.cartridges){S.ct=pl.cartridges;$('c-ch').innerHTML=Object.entries(pl.cartridges).map(([k,v])=>cc(k.replace(/_/g,' '),v?'BẬT':'TẮT',v?'Chạy':'Dừng',`togC('${E(k)}')`,v?'bio':'off',v?'ok':'er')).join('');}
const fed=S.my.mode==='federated',pm=S.pm||{},aV=[fed?.88:S.my.mode==='spore_only'?.55:.2,fed?.78:.28,pm.hit_pct!=null?clm(pm.hit_pct/100,.25,.98):.68,clm(.32+mn(.56,S.eg*.0008),.25,.92),clm(.28+S.cp/115,.22,.92)],fi=!S.hs;S.hs=1;
R.ht.forEach((r,i)=>fi?r.forEach((_,k)=>{r[k]=clm(aV[i]*(.54+.46*M.abs(M.sin(i*2+k*.7))),.14,.98);}):psh(r,aV[i]));
fi?R.ph.forEach((q,i)=>{q.x=clm(S.cp/100+.04*M.sin(i*.7),.02,.98);q.y=clm(S.gu/100+.03*M.cos(i*.6),.02,.98);}):psh(R.ph,{x:clm(S.cp/100,.02,.98),y:clm(S.gu/100,.02,.98)});
}
if(S.s>0)R.s[0]?psh(R.s,S.s):sd(R.s,S.s,.4,1,88);
if(d.flows)rFl(d.flows,0);
}
let _pB=0;
async function pulse(){
if(document.hidden||_pB)return;_pB=1;
try{
const[pr]=await Promise.allSettled([api('/api/pulse'),gRef()]);
if(pr.status==='fulfilled'&&pr.value){S.hb++;T('hb-l',`ONLINE #${S.hb}`);safe(()=>ap(pr.value,0));}
safe(rKpi);safe(dTop);safe(dCh);safe(rPrp);
}finally{_pB=0;}
}
const sched=()=>pulse().finally(()=>setTimeout(sched,1500));
window.onresize=dCh;document.onvisibilitychange=()=>{if(!document.hidden)pulse();};
window.onkeydown=e=>{if((e.ctrlKey||e.metaKey)&&/^[kK ]$/.test(e.key)){e.preventDefault();$('spotlight-modal').classList.contains('open')?cP():oP();}else if(e.key==='Escape')cP();else if(!/INPUT|TEXTAREA/.test(document.activeElement.tagName)){const k={1:'mesh',2:'carts',3:'hyperdrive',4:'galactic'}[e.key];if(k)sS(k);}};
$('charts').innerHTML=[['bl','1. RAM & CPU','p-gov','ok','OK','sil-list','c-ram','p-l7','Luật 7: <80M',[['Dọn RAM','cryo'],['Khôi phục','thaw']]],['gr','2. Lưới & Trễ','p-tun','in','-- ms','net-kpi','c-kal','p-tx','↑0M ↓0M',[['Đo RTT','mprobe','bio'],['Đồng bộ','sync2']]],['vi','3. GPU & CAS','p-cu','vi','-- CU','gpu-kpi','c-ph','th-r','Free --',[['CAS','hcas'],['Vault','mvault']]],['tl','4. Quota & Bảo mật','om-g','ok','xhigh','sub-kpi','c-ht','p-pl','PRISM · :9781',[['Kháng thể','himm'],['Gate','gate']]]].map(([dc,ti,si,sc,sv,ki,cv,fi,fv,bs])=>`<article class="card"><div class="ch"><span class="ct"><i style="background:var(--${dc})"></i>${ti}</span><span class="m ${sc}" id="${si}">${sv}</span></div><div class="cb"><div id="${ki}" class="kr"></div><canvas id="${cv}" class="cv"></canvas><div class="sb"><span class="mu m el" id="${fi}">${fv}</span><div class="row g4">${bs.map(([l,k,cl])=>`<button class="xs${cl?' '+cl:''}" onclick="act('${k}')">${l}</button>`).join('')}</div></div></div></article>`).join('');
$('m-bar').innerHTML=Object.entries(MS).map(([k,l])=>`<button class="mb" data-m="${k}" onclick="setMode('${k}')">${l}</button>`).join('');
$('fl-bar').innerHTML=[['all','Tất cả'],['sync','Lưới'],['apps','App'],['egress','Bảo mật'],['compute','Tăng tốc']].map(([k,l])=>`<button class="flt ${k==='all'?'active':''}" data-f="${k}" onclick="sFt('${k}')">${l}</button>`).join('');
$('s-tb').innerHTML=[['mesh','[1] Lưới'],['carts','[2] App & Mod'],['hyperdrive','[3] Công cụ'],['galactic','[4] Bench']].map(([k,l])=>`<button class="tab ${k==='mesh'?'active':''}" data-id="${k}" onclick="sS('${k}')">${l}</button>`).join('');
$('h-cards').innerHTML=[['1. Test nền','Bifrost','bif'],['2. Chuyển phiên','WIP','cont'],['3. 0-Token','Darwin','darw'],['4. Kho CAS','Mirage','hcas'],['5. Overdrive','Codex V8','over'],['6. Sentinel 429','Shield','sent']].map(([t,d,ac])=>cc(t,'Chạy',d,`act('${ac}')`,'','in')).join('');
$('ac-m').innerHTML=bt([['Chọn Máy','msolar'],['Spore','mspore'],['Ngữ cảnh','mtp'],['Test 6x','hben']]);
$('ac-h').innerHTML=bt([['Overdrive','over'],['Sentinel 429','sent'],['Bifrost','bif'],['Darwin','darw'],['CAS','hcas'],['Kháng thể','himm']]);
$('ac-g').innerHTML=bt([['Bench v9','b9'],['Bench 29','b29']]);
try{if(localStorage.getItem('ch_th32')==='d'){S.dk=1;document.body?.classList?.toggle('dark',true);T('th-b','Sáng');}}catch{}
Object.assign(window,{sN,sS,sFl,sFt,setMode,act,togC,togTh,rq,tac,oP,cP,xP,gAct,wake});
safe(()=>ap(window.__INIT_STATE__,1));safe(rKpi);safe(dTop);safe(dCh);safe(rPrp);sched();
})();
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


@cache
def compact_dashboard_template() -> str:
    """Reuse the packed mode's static template for hydrated HTML responses."""
    return zlib.decompress(base64.b64decode(_RAW_DEFLATE_B64), -zlib.MAX_WBITS).decode("utf-8")


def build_kolmogorov_packed_html(init_state_json: str = "null", etag_json: str = '""') -> bytes:
    """Emit self-unpacking DecompressionStream('deflate-raw') capsule."""
    s_b64 = _deflate_raw_b64(init_state_json)
    boot = (
        "<!doctype html><meta charset=utf-8><title>CHIMERA v32</title>"
        "<body style=margin:0;background:#f6f8fc;color:#1a73e8;font:12px/1 monospace;padding:12px>"
        "<!-- CHIMERA-HYPER v2.0 -->CHIMERA LOOP SET v32...<script>"
        "const _u=x=>new Response(new Blob([Uint8Array.from(atob(x),c=>c.charCodeAt(0))]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).text();"
        f"(async()=>{{const[h,s]=await Promise.all([_u('{_RAW_DEFLATE_B64}'),_u('{s_b64}')]);"
        f"document.open();document.write(h.replace('/*__INIT_STATE__*/null',()=>s).replace('/*__INIT_ETAG__*/\"\"',()=>JSON.stringify({etag_json})));document.close()}})();</script>"
    )
    return boot.encode("utf-8")
