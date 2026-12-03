"""CHIMERA infrastructure organism console inspired by living biological telemetry."""

from __future__ import annotations

import base64
import hashlib
import zlib

UNIVERSE_DASHBOARD_HTML = r"""<!doctype html>
<html lang="vi">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>CHIMERA v31 — CHIMERA-HYPER v12.0 OMEGA-GALACTIC</title>
<style>
:root{--bg:#080a16;--b2:#10152b;--s1:#0f1426d8;--s2:#161d36cc;--s3:#0b0f1eef;--bd:#829ee82e;--d2:#94b0f84d;--fg:#eef2ff;--f2:#cbd5e1;--mu:#8a97b8;--cy:#38bdf8;--bl:#60a5fa;--gr:#34d399;--am:#fbbf24;--co:#fb923c;--vi:#a78bfa;--rd:#fb7185;--tl:#2dd4bf;--sh:0 10px 26px #02061773;--sn:'Segoe UI',system-ui,sans-serif;--mn:ui-monospace,Consolas,monospace}
body.light{--bg:#f2f5fb;--b2:#e5edf9;--s1:#fff;--s2:#f4f7fd;--s3:#f8fafe;--bd:#94a3b847;--d2:#64748b57;--fg:#0f172a;--f2:#334155;--mu:#64748b;--cy:#0284c7;--bl:#2563eb;--gr:#059669;--am:#b45309;--vi:#6d28d9;--tl:#0f766e;--sh:0 6px 20px #0f172a14}
*{box-sizing:border-box}html,body{margin:0;width:100%;min-height:100%;background:radial-gradient(ellipse 75% 55% at 50% 18%,var(--b2),var(--bg) 68%);color:var(--fg);font:12.5px/1.4 var(--sn);overflow-x:hidden}
body.tac #app{display:none!important}body.tac #tactical-deck{display:flex}
.m,#mesh-svg text,.pill,.ds b,.kpi b,.ft,.pt,.dsb,.bl,.tag,.wsb,.out,.logo{font-family:var(--mn)}
#mesh-svg text.s,.ft th,.pt th,.bg{font-family:var(--sn)}
#mesh-svg text.b,.ct,.dt,.cn,.bg,.ds b,.kpi b,.logo{font-weight:700}#mesh-svg text.tc{text-anchor:middle}#mesh-svg text.te{text-anchor:end}
.mu{color:var(--mu)}.ok{color:var(--gr)}.wn{color:var(--am)}.er{color:var(--rd)}.in{color:var(--cy)}.vi{color:var(--vi)}.tl{color:var(--tl)}
.f1{flex:1}.g4{gap:4px}.fw,.tags{flex-wrap:wrap}.m0,.card,#tw,#node-detail,#charts,.cb,#bottom,#flow-feed,.dpn,.ct,.kpi{min-width:0;min-height:0}.fs0,.logo,.ct i,.dot,.out{flex-shrink:0}.cp,.nd,.cc,.ft tr,.pt tr.prw,button{cursor:pointer}
.el,.ds b,.kpi b,.cd,.ft td,.ch,.pill,button,.pt td{white-space:nowrap}.el,.ds b,.kpi b,.cd,.ft td{overflow:hidden;text-overflow:ellipsis}
.card,.br,.cb,.dpn,.cc,.pc,#node-detail,#tactical-deck,#app{display:flex;flex-direction:column}
.ch,.dh,.sb,.row,.ct,.dt,.cn,.leg,.leg span,.logo,.pill,#ins,.bl,#gen-proposals>div,.tags{display:flex;align-items:center}
.ch,.dh,.sb,.cn,#ins,#top,.bl{justify-content:space-between}.row,.ch,.dh,.sb,.ct,.dt{gap:8px}
#app{max-width:1480px;margin:0 auto;gap:12px;padding:12px 16px 20px}
.card,.pc,#tactical-deck{background:var(--s1);border:1px solid var(--bd);border-radius:14px;box-shadow:var(--sh);overflow:hidden}
.ch{padding:9px 14px;border-bottom:1px solid var(--bd);background:#ffffff06}
.ct,.dt{font-size:12px}.ct i,.dot{width:8px;height:8px;border-radius:50%;display:inline-block}
#top{flex-direction:row;align-items:center;padding:8px 14px;border-color:var(--d2)}
.logo{width:34px;height:34px;border-radius:50%;background:radial-gradient(circle at 32% 30%,#bfdbfe,#60a5fa 48%,#4338ca);box-shadow:0 0 16px #60a5fa73;justify-content:center;font-size:11.5px;color:#fff}
.pill,.bt,.bf{border-radius:99px}.pill{gap:6px;padding:3.5px 10px;border:1px solid var(--d2);background:var(--s2);color:var(--f2);font-size:10px;font-weight:600}
.pill.lv,.tag.gr,button.bio,.mb.on-f{border-color:#34d3996b;background:#10b98121;color:var(--gr)}
.pill.bi,.tag{border:1px solid #38bdf859;background:#38bdf81f;color:var(--cy)}
.dot.p{background:var(--gr);box-shadow:0 0 8px #34d399bf}
.seg{display:inline-flex;background:var(--s3);border:1px solid var(--bd);border-radius:8px;padding:2px;gap:2px}
button,input,.ds,.kpi,.cc,.wsb{background:var(--s2);border:1px solid var(--bd);border-radius:8px;padding:6px 8px}
button,input{font:600 10.5px var(--sn);color:var(--fg);border-color:var(--d2);padding:4.5px 10px;outline:0}
button:hover,.tab.active,.flt.active,.cc:hover{border-color:var(--cy);background:#38bdf829;color:var(--cy)}
button.pri{background:linear-gradient(135deg,#3b82f6,#6366f1);border-color:#818cf8a6;color:#fff}
button.xs,.tab,.flt,.mb{padding:3.5px 8.5px;font-size:10px}.mb{border-color:transparent;background:0;color:var(--mu)}
.mb.on-s{background:#2dd4bf29;border-color:#2dd4bf73;color:var(--tl)}.mb.on-i,.tag.am{background:#fbbf2424;border-color:#fbbf2466;color:var(--am)}
#tw{position:relative;overflow:hidden;min-height:348px;background:radial-gradient(circle at 48.5% 47%,#3b82f626,transparent 62%)}
#mesh-svg{width:100%;height:356px;display:block}
.nd .pa{fill-opacity:.14;stroke-opacity:.48}.nd:hover rect.box,.nd.on rect.box{stroke-width:1.9}.nd.dim{opacity:.28}
.fp,.fdot{fill:none;stroke-linecap:round}.fp.dim,.fdot.dim{opacity:.13}
.fdot{stroke-dasharray:2 14;animation:flw 2.6s linear infinite}.fdot.off{animation:none;stroke-dasharray:2 8;opacity:.25}
@keyframes flw{to{stroke-dashoffset:-32}}
.cell-b{transform-origin:560px 164px;animation:brth 5.4s ease-in-out infinite}
@keyframes brth{0%,100%{transform:scale(1);opacity:.96}50%{transform:scale(1.028);opacity:1}}
#ins{padding:7px 14px;border-top:1px solid var(--bd);background:var(--s3);font-size:11px;gap:12px}.leg{gap:10px;font-size:10px;color:var(--mu)}.leg span{gap:5px}
#charts,.dg{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}.dg{gap:6px}
.cb{padding:10px 12px;gap:7px;flex:1}.kr,.cg{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px}
.kpi{padding:5px 7px}.ds small,.kpi small{display:block;font-size:8.6px;color:var(--mu);text-transform:uppercase}.ds b,.kpi b{display:block;font-size:11.2px;margin-top:2px}
.cv{width:100%;height:70px;display:block}
#bottom{display:grid;grid-template-columns:1.05fr 1.25fr;gap:12px}#flow-feed{max-height:368px;overflow-y:auto}
.ft,.pt{width:100%;border-collapse:collapse;font-size:10.5px;line-height:1.38}.ft th,.pt th{color:var(--mu);font-size:9.5px;font-weight:600;text-align:left;border-bottom:1px solid var(--bd);text-transform:uppercase;padding:6px 8px}
.ft th{position:sticky;top:0;background:var(--s3);z-index:1}.ft td,.pt td{padding:5.5px 8px;border-bottom:1px solid var(--bd);max-width:220px}
.ft tbody tr:hover,.ft tbody tr.sel,.pt tr.prw:hover{background:#38bdf81a}
.bg,.tag{padding:2px 6px;border-radius:6px;font-size:9.2px}.bg{display:inline-block;border:1px solid currentColor}
#node-detail{margin:10px 12px 2px;padding:10px 12px;gap:8px;border:1px solid var(--d2);border-radius:11px;background:var(--s2)}
.dh{border-bottom:1px solid var(--bd);padding-bottom:6px}.dsb,.bl{font-size:9.8px;color:var(--mu)}.bl{color:var(--f2)}.br{gap:3px}
.bt{height:6px;background:#94a3b833;overflow:hidden}.bf{height:100%}.tags{gap:5px}
.dpn{display:none;flex:1;overflow:auto;padding:8px 12px;gap:8px}.dpn.active{display:flex}
.cc{gap:2px}.cc.bio{border-color:#34d39961;background:#10b98117}.cc.off{opacity:.65}
.cn{font-size:10.5px;gap:5px}.cd{font-size:9.3px;color:var(--mu)}.wsb{font-size:10px;line-height:1.4;color:var(--f2)}
.out{background:var(--s3);border-top:1px solid var(--bd);padding:7px 12px;font-size:10px;line-height:1.38;color:var(--tl);height:48px;overflow:auto;white-space:pre-wrap;word-break:break-word}
#gen-proposals>div{gap:6px;flex-wrap:wrap;margin-top:4px}
#spotlight-modal{position:fixed;inset:0;z-index:50;display:none;align-items:flex-start;justify-content:center;padding-top:78px;background:#02061794}#spotlight-modal.open{display:flex}
.pc,#tactical-deck{background:var(--b2);padding:14px;gap:9px;border-color:var(--cy)}
.pc{width:min(540px,92vw)}#tactical-deck{position:fixed;inset:12px;z-index:30;display:none;overflow:auto;border-color:var(--d2)}
@media(max-width:1160px){#charts,.dg{grid-template-columns:repeat(2,minmax(0,1fr))}#bottom{grid-template-columns:1fr}}
@media(max-width:680px){#charts{grid-template-columns:1fr}#mesh-svg{height:244px}.leg{display:none}}
</style>
</head>
<body>
<!-- CHIMERA-HYPER v2.0 OMNISCIENCE v24 -->
<div id="app">
<header id="top" class="card">
<div class="row m0"><div class="logo">CH</div><div class="m0"><div style="font:800 13.5px var(--sn)">CHIMERA <span class="in" style="font-size:11px;font-weight:600">// THỰC THỂ HẠ TẦNG</span></div><div class="mu el" style="font-size:10px" id="h-sub">Đang đồng bộ...</div></div><span class="pill lv"><span class="dot p"></span><span id="hb-l">ONLINE #0</span></span><span class="pill bi cp" id="h-mode" onclick="sS('mesh')">Dùng chung</span></div>
<div class="row fs0" style="gap:6px"><div class="seg" id="m-bar"></div><span class="pill" id="h-win">RAM --/80M</span><button class="bio" onclick="act('mprobe')">Quét lưới</button><button id="th-b" onclick="togTh()">Sáng</button><button onclick="tac()">Gọn</button><button class="pri" onclick="oP()">Ctrl+K</button></div>
</header>
<section id="hero" class="card">
<div class="ch"><span class="ct"><i style="background:var(--bl)"></i>Sơ đồ Thực thể Hạ tầng CHIMERA <span class="pill bi" id="m-sum">Đang dò...</span></span><div class="row"><div class="leg"><span><i class="dot" style="background:var(--gr)"></i>Online Ed25519</span><span><i class="dot" style="background:var(--co)"></i>Đang chọn</span><span><i class="dot" style="background:var(--am)"></i>Đang ngủ</span></div><button class="xs" onclick="sN(null)">Toàn thực thể</button></div></div>
<div id="tw"><svg id="mesh-svg" viewBox="0 0 1160 356" preserveAspectRatio="xMidYMid meet"></svg></div>
<div id="ins"><span class="el f1" id="i-ti">Đang đồng bộ...</span><span class="mu m fs0" id="i-po">—</span></div>
</section>
<section id="charts"></section>
<section id="bottom">
<article class="card"><div class="ch"><span class="ct"><i style="background:var(--gr)"></i>Dòng chảy Thực thể Trực tiếp <span class="mu m" id="w-ct">(0)</span></span><div class="row g4" id="fl-bar"></div></div><div id="flow-feed"></div></article>
<article class="card">
<div class="ch"><span class="ct"><i style="background:var(--cy)"></i>Kiểm soát &amp; Quản trị Thực thể <span class="ok m" id="c-cnt">—</span></span><div class="row g4" id="s-tb"></div></div>
<aside id="node-detail"></aside>
<div id="pane-mesh" class="dpn active"><div id="m-peers" class="wsb"></div><details open style="font-size:10.5px"><summary class="tl cp" style="font-weight:700">Tiến hóa tự chủ GENESIS</summary><div id="gen-proposals"></div></details><div id="h-cards" class="cg"></div><div class="row g4 fw" id="ac-m"></div></div>
<div id="pane-carts" class="dpn"><div id="a-bx" class="wsb"></div><div id="c-ch" class="cg"></div></div>
<div id="pane-hyperdrive" class="dpn"><div class="row fw" id="ac-h"></div></div>
<div id="pane-galactic" class="dpn"><div class="row fw" id="ac-g"></div></div>
<div class="out" id="h-out">Sẵn sàng — Bấm Node để soi.</div>
</article>
</section>
</div>
<section id="tactical-deck"><div class="sb"><b>CHIMERA // GỌN</b><div class="row"><button onclick="act('mprobe')">Quét lưới</button><button class="pri" onclick="tac()">Mở đầy đủ</button></div></div><div class="out" id="t-out" style="height:280px">--</div></section>
<div id="spotlight-modal" onclick="if(event.target===this)cP()"><div class="pc"><div class="sb"><b class="in">Ctrl+K</b><button onclick="cP()">ESC</button></div><div class="row"><input id="spotlight-input" class="f1" placeholder="mprobe / over / sent / island" onkeydown="if(event.key==='Enter')xP()"><button class="pri" onclick="xP()">Chạy</button></div><div class="out" id="spotlight-out" style="height:180px">Gõ lệnh...</div></div></div>
<script>
(()=>{
window.__INIT_STATE__=/*__INIT_STATE__*/null;let _et=/*__INIT_ETAG__*/"";
const $=i=>document.getElementById(i),Q=s=>document.querySelectorAll(s),T=(i,v)=>{const e=$(i);if(e)e.textContent=v;},Ts=o=>{for(const[k,v]of Object.entries(o))T(k,v);},E=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c])),M=Math,mn=M.min,mx=M.max,F=(v,d=1)=>Number(v).toFixed(d),psh=(a,v)=>{a.push(v);a.shift();},clm=(v,a,b)=>mx(a,mn(b,v)),bt=a=>a.map(([l,k])=>`<button class="xs" onclick="act('${k}')">${l}</button>`).join(''),safe=fn=>{try{fn();}catch(e){console.error('[CHIMERA UI]',e);}};
const P5='/v1/topology/',P7='/v1/',MS={federated:'Dùng chung',spore_only:'Chỉ nhận DNA',island:'Độc lập'},RV={workstation:'Workstation',hub:'Hub 24/7',home_forge:'Vault',peer:'Nút lưới'},A={b9:['/api/hyperdrive/benchmark',{}],b29:['/api/galactic/benchmark',{wave:'all'}]};
'sync2|noosphere/sync|1,gate|noosphere/deploy-gate?service=tquota,cryo|hyperdesk/cryo|0,thaw|hyperdesk/thaw|0,mprobe|topology/probe|0,msolar|topology/solar-plan|2,mtp|topology/teleport/sync|0,mvault|topology/cold-vault/snapshot|0,mspore|topology/spore/pull|3,bif|hyperion/bifrost/verify|0,cont|hyperion/continuum/push|0,darw|hyperion/darwin/run|0,hcas|hyperion/cas/stats,himm|hyperion/immune/pull|0,hben|hyperion/benchmark|0,over|omega/overdrive/status,sent|omega/sentinel/status'.split(',').forEach(s=>{const[k,u,b]=s.split('|');A[k]=[P7+u,b?[{},{timeout:3},{workload:'heavy_test'},{hatch:true}][+b]:null];});
const S={hb:0,w:30,s:0,fr:8,k:5.8,tx:0,rx:0,cp:10,gt:0,gu:0,gn:'CPU',vr:0,cu:0,ap:[],al:[],eg:0,dl:0,ct:{},or:{},pm:{},my:{mode:'federated',peers:[]},g:null,ge:'',fl:[],lf:0,si:0,fo:null,ft:'all',pr:null,lt:0};
const C=window.__CORTEX__={v:'31',webgl:false,flowsSeen:0};
const R={w:Array(30).fill(30),s:Array(30).fill(0),k:Array(30).fill(5.8),ph:Array.from({length:22},()=>({x:.1,y:.04})),hn:['LƯỚI','TÍNH TOÁN','QUOTA AI','PROXY','CỤC BỘ'],ht:Array.from({length:5},()=>Array(12).fill(.28))};
const hm=()=>S.lt?['#e2e8f0','#93c5fd','#38bdf8','#34d399','#f59e0b']:['#1a2240','#28416e','#38bdf8','#34d399','#fbbf24'],hC=(H,v)=>H[v>.8?4:v>.62?3:v>.42?2:v>.22?1:0],gM=()=>S.g?.mode||S.my?.mode||'federated',onC=a=>a.filter(n=>n.online).length;
const V=k=>`var(--${k})`,gN=s=>String(s||'CPU').replace(/NVIDIA (GeForce )?/,'').slice(0,12),kpi=a=>a.map(([l,v,c])=>`<div class="kpi"><small>${l}</small><b class="${c||''}">${E(v)}</b></div>`).join(''),ds=(l,v,c)=>`<div class="ds"><small>${l}</small><b class="${c||''}">${E(v)}</b></div>`,cc=(t,s,d,f,cl='',sc='tl')=>`<div class="cc ${cl}" onclick="${f}"><div class="cn"><span>${E(t)}</span><span class="${sc}">${E(s)}</span></div><div class="cd">${E(d)}</div></div>`,tbl=(cl,hs,bd)=>`<table class="${cl}"><thead><tr>${hs.map(h=>`<th>${h}</th>`).join('')}</tr></thead><tbody>${bd}</tbody></table>`;
const sR=(x,y,w,h,r,f,ex='')=>`<rect x="${x}" y="${y}" width="${w}" height="${h}" rx="${r}" fill="${f}"${ex}/>`,sC=(x,y,r,f,ex='')=>`<circle cx="${x}" cy="${y}" r="${r}" fill="${f}"${ex}/>`,sT=(x,y,t,f,sz,cl='')=>`<text x="${x}" y="${y}" fill="${f}" font-size="${sz}"${cl?' class="'+cl+'"':''}>${E(t)}</text>`,sL=(d,c,w,dm,av,dc)=>`<path class="fp${dm}" d="${d}" stroke="${c}" stroke-width="${w}" opacity="${av?.44:.18}"/><path class="fdot${av?'':' off'}${dm}" d="${d}" stroke="${dc||c}" stroke-width="${w+.6}"/>`,sPl=(p,c,w,op=1)=>`<polyline fill="none" stroke="${c}" stroke-width="${w}" opacity="${op}" points="${p.map(q=>F(q[0])+','+F(q[1])).join(' ')}"/>`,sSt=a=>a.map(([o,c,p])=>`<stop offset="${o}%" stop-color="${c}" stop-opacity="${p}"/>`).join('');
const fK=n=>n>=1e3?F(n/1e3)+'K':String(n|0),fUp=s=>!s?'—':`${s/3600|0}h`,fOp=o=>o==='APP_ATTACH'?'Gắn App':String(o||'').replace(/^(HYPERION|MYCELIUM)_/,''),trm=(s,n)=>s.length>n?s.slice(0,n-1)+'…':s,fMs=v=>v>=1e3?F(v/1e3)+'s':M.round(v)+'ms';
const nSt=n=>{const cp=n.cp!=null?clm(M.round(n.cp),0,100):0,rp=n.rp!=null?clm(M.round(n.rp),0,100):(n.rt&&n.rf!=null?clm(M.round((1-n.rf/n.rt)*100),0,100):0);return[cp,rp,n.rf!=null?`trống ${F(n.rf)}G`:n.rt?`${F(n.rt,0)}G`:'—'];};
const mkN=(id,name,o)=>({id,name,role:'peer',os:'',arch:'',ip:'',lan:'',via:'direct',cpu_t:0,rt:0,gl:'',tools:[],caps:[],rtt:0,up:0,...o});
function gNod(){
const my=S.my||{},by=new Map(),add=(n,o)=>n&&by.set(n,mkN(n,n,o));
if(my.node)add(my.node,{local:1,role:my.role,os:my.os,ip:my.ip,lan:my.lan,cpu_t:my.cpu_t,rt:my.ram_gb,vault:!!my.vault});
for(const p of(my.peers||[]))add(p.n,{role:p.r,os:p.r==='hub'?'linux':'windows',ip:p.ip,lan:p.lan,via:p.via,cpu_t:p.cpu_t,rt:p.ram_gb,vault:p.vault,caps:p.caps||[],rtt:p.ms||0});
for(const g of(S.g?.nodes||[])){
const t=g.tensor||{},x=by.get(g.name)||mkN(g.id,g.name,{role:t.os==='linux'?'hub':'workstation'});
Object.assign(x,{id:g.id||x.id,local:!!g.local||x.local,online:!!g.online,gL:1,ring:g.ring,os:t.os||x.os,arch:t.arch||x.arch,cpu_t:t.cpu_threads||x.cpu_t,cp:t.cpu_pct??x.cp,rf:t.free_ram_gb??x.rf,rp:t.ram_pct??x.rp,gt:t.gpu_tier||x.gt,vg:t.vram_gb||x.vg,sb:!!t.sandbox,tools:Array.isArray(t.tools)?t.tools:x.tools,rtt:g.rtt_ms??x.rtt,up:t.uptime_s||0});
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
const nC=n=>V(!n.online?'am':n.role==='hub'?'gr':n.role==='home_forge'?'vi':'cy');
function dTop(){
const ns=gNod(),svg=$('mesh-svg'),m=gM(),onN=onC(ns),foc=S.fo,H=hm();
T('m-sum',`${onN}/${ns.length} online · ${m==='island'?'ĐỘC LẬP':(S.g?.topology?.shape||(onN>1?'p2p':'island')).toUpperCase()+' · Ed25519'}`);
const cx=560,cy=164,lx=22,lw=274,rx=852,rw=286,p0=S.pm||{},actM=Object.values(S.ct||{}).filter(Boolean).length,cd=V('s2'),bd=V('bd'),fg=V('fg'),mu=V('mu');
const sCd=(y,h,t,r,rc,oc)=>`<g class="nd" onclick="${oc}">${sR(rx,y,rw,h,11,cd,` class="box" stroke="${bd}"`)}${sT(rx+12,y+17,t,fg,10.2,'s b')}${sT(rx+rw-12,y+17,r,rc,9.4,'b te')}`;
const sPill=(y,h,c,bdr,op,ti,su,rt,oc,cl)=>{const yc=y+h/2,sm=h<36;return`<g class="nd${cl}" onclick="${oc}">${sR(lx,y,lw,h,10,cd,` class="box" stroke="${bdr}" stroke-opacity="${op}"`)}${sC(lx+20,yc,sm?8.5:10,c,` class="pa" stroke="${c}"`)}${sC(lx+20,yc,3.4,c)}${sT(lx+39,y+(sm?13.5:16.5),ti,fg,sm?10.3:10.8,'s b')}${sT(lx+39,y+(sm?25:30.5),su,mu,sm?8.1:8.6)}${rt}</g>`;};
const sPts=(a,y0,lo,hi,c,st,dc)=>{const p=a.map((v,i)=>[rx+14+i*((rw-28)/(a.length-1)),y0+54*(1-(clm(v,lo,hi)-lo)/(hi-lo))]);return[p,sPl(p,c,1.8,dc?.85:1)+(st?p.filter((_,i)=>i%st===0||i===p.length-1).map(([x,y],i)=>sC(F(x),F(y),2.5,dc?dc(i):c)).join(''):'')];};
let o=`<defs><radialGradient id="aura">${sSt([[0,'#60a5fa',S.lt?.28:.44],[55,'#6366f1',S.lt?.1:.14],[100,'#6366f1',0]])}</radialGradient><radialGradient id="cellg" cx="38%" cy="32%" r="65%">${sSt([[0,'#dbeafe',.94],[28,'#60a5fa',.86],[70,'#3b82f6',.7],[100,'#312e81',.9]])}</radialGradient><linearGradient id="rim" x1="0" y1="0" x2="1" y2="1">${sSt([[0,'#e0f2fe',.95],[55,'#818cf8',.55],[100,'#38bdf8',.75]])}</linearGradient></defs>`+sT(lx+2,19,`CỤM NODE HẠ TẦNG (${onN}/${ns.length})`,mu,9.3,'s b');
const nh=ns.length>3?33:40,ng=ns.length>3?5:7,sm=nh<36;
ns.forEach((n,i)=>{
const y=27+i*(nh+ng),yc=y+nh/2,c=nC(n),onS=foc===n.id,dm=foc&&!onS?' dim':'',av=m!=='island'&&n.online,[cp,rp,rT]=nSt(n);
const rt=`${sR(lx+lw-60,y+(sm?5:7.5),50,14,7,c,` class="pa" stroke="${c}"`)}${sT(lx+lw-35,y+(sm?14.6:17.2),n.local?'MÁY NÀY':n.online?'ONLINE':'NGỦ',c,7.6,'b tc')}${sR(lx+lw-58,y+(sm?23.5:27.5),46,3.8,2,bd)}${sR(lx+lw-58,y+(sm?23.5:27.5),M.round(46*rp/100),3.8,2,rp>82?V('rd'):c)}`;
o+=sL(`M${lx+lw},${yc} C${lx+lw+96},${yc} ${cx-148},${cy+(i-1)*16} ${cx-78},${cy+(i-1)*14}`,onS?V('co'):c,onS?2.1:1.35,dm,av,onS?V('co'):'#93c5fd')+sPill(y,nh,c,onS?V('co'):(n.online?c:bd),onS?.95:.5,trm(n.name,18),trm(`${n.cpu_t||'?'}T · CPU ${cp}% · RAM ${rT}`,33),rt,`sN('${E(n.id)}')`,(onS?' on':'')+dm);
});
if(!ns.length)o+=sT(lx+10,66,S.ge||'Đang dò nút...',mu,11,'s');
o+=sT(lx+2,189,'HỆ SINH THÁI & LỚP HẠ TẦNG',mu,9.3,'s b');
[[`Ứng dụng gắn lõi (${S.ap.length})`,S.ap.length?trm(S.ap.slice(0,3).join(' · ')+(S.ap.length>3?` +${S.ap.length-3}`:''),34):'tquota · radar · MCP',V('cy'),'carts'],[`Đường hầm & Proxy :9781`,`RTT ${F(S.k)}ms · ${S.eg} lượt · DLP ${S.dl}`,V('tl'),'carts'],[`GPU · Colab · ${actM} Mô-đun`,`${gN(S.gn)} · ${S.cu|0} CU · ${p0.hit_pct!=null?F(p0.hit_pct,0)+'%':'PRISM'}`,V('vi'),'mesh']].forEach(([ti,su,c,tb],i)=>{
const y=198+i*47,yc=y+20,dm=foc?' dim':'';
o+=sL(`M${lx+lw},${yc} C${lx+lw+104},${yc} ${cx-144},${cy+26+i*14} ${cx-74},${cy+20+i*14}`,c,1.25,dm,1)+sPill(y,40,c,c,.35,ti,su,sT(lx+lw-10,y+23,'→',c,11,'b te'),`sS('${tb}')`,dm);
});
[[64,V('cy')],[174,V('tl')],[284,V('vi')]].forEach(([ty,c],i)=>{const sy=cy+(i-1)*24;o+=sL(`M${cx+82},${sy} C${cx+152},${sy} ${rx-76},${ty} ${rx},${ty}`,c,1.35,'',1);});
o+=`<g class="nd cell-b" onclick="sN(null)">${sC(cx,cy,118,'url(#aura)')}<path d="M548,86C612,80 652,128 644,180C636,230 586,252 536,242C486,232 468,182 480,132C490,96 516,89 548,86Z" fill="url(#cellg)" stroke="url(#rim)" stroke-width="2.2"/><path d="M552,110C596,106 622,142 616,178C610,212 576,224 542,216C508,208 498,174 506,140C514,116 532,112 552,110Z" fill="none" stroke="#e0f2fe" opacity=".35" stroke-width="1.1"/><ellipse cx="534" cy="126" rx="20" ry="9" fill="#fff" opacity=".22" transform="rotate(-24 534 126)"/>${sT(cx,cy-2,'CHIMERA','#fff',20,'s b tc')}${sT(cx,cy+17,`${F(S.w)} / 80 MiB`,'#e0f2fe',10.2,'b tc')}${sT(cx,cy+32,`${onN}/${ns.length} NODE · ${S.ap.length} APP`,'#bfdbfe',8.6,'tc')}</g><text x="${cx}" y="336" font-size="9.8" class="s tc"><tspan fill="${mu}">Cụm Node + Hệ sinh thái  →  </tspan><tspan fill="${V('bl')}" class="b">Lõi CHIMERA (&lt;80 MiB)</tspan><tspan fill="${mu}">  = Hạ tầng Tự chủ</tspan></text>`;
const p1x=rx+14,p1w=rw-28,limY=F(46+54*(1-80/92)),[,rSvg]=sPts(R.w.slice(-18),46,0,92,V('cy'),3);
o+=sCd(18,94,'Sức khỏe RAM · Luật 7',`${F(S.w)}M / 80M`,S.w>72?V('rd'):V('gr'),"act('cryo')")+`<line x1="${p1x}" y1="${limY}" x2="${p1x+p1w}" y2="${limY}" stroke="${V('rd')}" stroke-dasharray="4 3" opacity=".7"/>`+rSvg;
if(S.s>0){const[sp,ss]=sPts(R.s.slice(-18),46,0,92,V('gr'),0);o+=ss+sT(rx+rw-12,sp[17][1]-4,`Peer ${F(S.s,0)}M`,V('gr'),7.8,'b te');}
o+=`</g>`+sCd(124,100,'Ma trận 5 Lớp Hạ tầng',`${actM} mô-đun bật`,V('tl'),"sS('carts')");
const hx0=rx+64,hw=(rw-76)/12,hh=12.4;
R.hn.forEach((nm,ri)=>{const ry=149+ri*hh;o+=sT(rx+12,ry+9.2,nm,mu,7.6,'s');for(let ci=0;ci<12;ci++)o+=sR(F(hx0+ci*hw+1),F(ry+1.2),F(hw-2.2),F(hh-2.4),2.4,hC(H,R.ht[ri][ci]||0));});
const kA=R.k.slice(-16),kLo=mx(0,mn(...kA)-1.5),[,kSvg]=sPts(kA,263,kLo,mx(kLo+6,mx(...kA)+1.5),V('vi'),1,i=>V(i%3===0?'am':i%2===0?'cy':'gr'));
o+=`</g>`+sCd(236,96,'Độ trễ Lưới & CPU/GPU',`RTT ${F(S.k)}ms`,V('gr'),"act('mprobe')")+`<line x1="${p1x}" y1="317" x2="${p1x+p1w}" y2="267" stroke="${mu}" stroke-dasharray="4 3" opacity=".35"/>`+kSvg+sT(p1x,327,`CPU ${S.cp|0}% · GPU ${S.gt>0?F(S.gt,0)+'°C':'OK'}`,mu,8.2)+sT(rx+rw-12,327,`↑${F(S.tx/1048576,0)}M ↓${F(S.rx/1048576,0)}M`,mu,8.2,'te')+`</g>`;
svg.innerHTML=o;rDet(ns);
}
function rDet(ns){
const el=$('node-detail'),s=ns.find(n=>n.id===S.fo),m=gM();
if(!s){
const tc=ns.reduce((a,n)=>a+(n.cpu_t||0),0),tf=ns.reduce((a,n)=>a+(n.rf||0),0),gn=ns.filter(n=>n.gL&&n.online).length;
el.innerHTML=`<div class="dh"><div><div class="dt"><i class="dot" style="background:var(--gr)"></i>Tổng quan Thực thể CHIMERA</div><div class="dsb">Tailscale · GENESIS v31 · ${MS[m]||m}</div></div><div class="tags">${ns.map(n=>`<span class="tag cp ${n.online?'gr':'am'}" onclick="sN('${E(n.id)}')">${E(n.name)} · ${n.online?'ON':'NGỦ'}</span>`).join('')}</div></div><div class="dg">${ds('Online',`${onC(ns)}/${ns.length}`,'ok')}${ds('Ed25519',`${gn} Nút`,'in')}${ds('Tổng CPU',`${tc}T`)}${ds('RAM trống',`${F(tf)}G`,'tl')}</div>`;
return;
}
const c=nC(s),[cp,rp,rT]=nSt(s),pls=[...s.tools,...(s.sb?['wasmtime']:[]),...(s.vault?['vault-340G']:[])];
const bar=(l,v,p,cl)=>`<div class="br f1"><div class="bl"><span>${l}</span><span>${v}</span></div><div class="bt"><div class="bf" style="width:${p}%;background:${cl}"></div></div></div>`;
el.innerHTML=`<div class="dh"><div><div class="dt"><i class="dot" style="background:${c}"></i>${E(s.name)}</div><div class="dsb">${E(RV[s.role]||s.role)} · ${E(s.os.toUpperCase())} ${E(s.arch)} · ${E(s.gl)}</div></div><div class="row g4">${!s.online?`<button class="xs bio" onclick="wake('${E(s.id)}')">Đánh thức</button>`:''}<button class="xs" onclick="sN(null)">Đóng</button></div></div><div class="dg">${ds('Trạng thái',s.online?(s.gL?`ONLINE · R${s.ring||1}`:'ONLINE'):'NGỦ',s.online?'ok':'wn')}${ds('Trễ',s.local?'0ms':s.rtt>0?fMs(s.rtt):s.via,'in')}${ds('Tailscale',s.ip||'—')}${ds('LAN / Up',s.lan||fUp(s.up))}</div><div class="row" style="gap:12px">${bar(`CPU (${s.cpu_t||'?'}T)`,s.cp!=null?cp+'%':'—',cp,c)}${bar(`RAM (${s.rt?F(s.rt,0)+'G':'—'})`,rT,rp,V('tl'))}</div><div class="tags">${pls.length?pls.map(p=>`<span class="tag ${p==='wasmtime'?'gr':''}">${E(p)}</span>`).join(''):'<span class="tag am">Đang ngủ · Bấm Đánh thức</span>'}</div>`;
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
Ts({'h-mode':MS[m]||m,'i-ti':sel?`${sel.name} · ${RV[sel.role]||sel.role} · ${sel.ip||'—'} · ${sel.gl}`:(S.ge||`Lưới ${(top.shape||'p2p').toUpperCase()} · ${on}/${ns.length} online · ${S.ap.length} app`),'i-po':`${MS[m]||m} · ${ns.filter(n=>n.gL&&n.online).length} Ed25519`,'h-sub':loc?`${loc.name} · ${RV[loc.role]||loc.role} · ${loc.ip||loc.os}`:'Đang đồng bộ...','c-cnt':`${on}/${ns.length} MÁY`});
$('m-peers').innerHTML=tbl('pt',['Máy','Vai trò','Tailscale','CPU · RAM','Trạng thái'],ns.map(n=>`<tr class="prw" onclick="sN('${E(n.id)}')"><td><span class="${n.online?'ok':'wn'}">●</span> <b>${E(n.name)}</b></td><td class="mu">${RV[n.role]||n.role}</td><td class="in">${E(n.ip||'—')}</td><td>${n.cpu_t||'?'}T · ${n.rf!=null?F(n.rf)+'G':'—'}</td><td class="${n.online?'ok':'wn'}">${n.local?'Máy này':n.online?(n.rtt>0?fMs(n.rtt):'Online'):'Ngủ'}</td></tr>`).join(''));
}
async function setMode(m){const r=await rq(P5+'mode',{mode:m,reason:'ui'},'MODE');if(r?.ok){S.my.mode=r.mode;await gRef();}}
function togTh(){S.lt=S.lt?0:1;document.body?.classList?.toggle('light',!!S.lt);T('th-b',S.lt?'Tối':'Sáng');try{localStorage.setItem('ch_th',S.lt?'l':'d');}catch(_){}safe(dTop);safe(dCh);}
function rKpi(){
const o=S.or||{},p=S.pm||{},my=S.my||{},m=gM(),gS=gN(S.gn),gT=S.gt>0?`${F(S.gt,0)}°C`:'OK';
const ns=gNod(),top=S.g?.topology||{},hb=ns.find(n=>n.id===top.primary)||ns.find(n=>n.role==='hub'),st=ns.find(n=>n.id===top.standby)||ns.find(n=>!n.local&&n.online&&n!==hb);
$('sil-list').innerHTML=kpi([['RAM LÕI',`${F(S.w)}/80M`,S.w>72?'er':'ok'],['TRỐNG',`${F(S.fr)}G`,S.fr<3?'wn':'in'],['CPU',`${S.cp|0}%`,S.cp>85?'wn':'ok']]);
$('net-kpi').innerHTML=kpi([['ONLINE',`${onC(ns)}/${ns.length}`,'ok'],['HUB',hb?hb.name:'—','in'],['LIÊN KẾT',st?st.name:(top.shape||'—').toUpperCase(),'tl']]);
$('gpu-kpi').innerHTML=kpi([[gS,`${gT} · ${S.gu|0}%`,S.gt>75?'er':'vi'],['VAULT',ns.find(n=>n.vault)?.name||'Nội bộ','tl'],['COLAB',S.vr?`${S.vr}% · ${S.cu|0}CU`:`${S.cu|0} CU`,'in']]);
$('sub-kpi').innerHTML=kpi([['PRISM',p.hit_pct!=null?F(p.hit_pct)+'%':'Sẵn sàng','ok'],['TIẾT KIỆM',fK(p.saved_tok||0),'tl'],['KHÁNG THỂ',`${my.imm||0}`,'vi']]);
Ts({'h-win':`RAM ${F(S.w)}/80M`,'p-gov':S.w<80?'OK':'>80M','p-tun':m==='island'?'ISLAND':`${F(o.sync_rtt||S.k)}ms`,'p-tx':`↑${F(S.tx/1048576)}M ↓${F(S.rx/1048576)}M`,'th-r':`${gS} · Free ${F(S.fr)}G`,'p-cu':`${S.cu|0} CU`,'p-pl':`Bridge:${p.cb_on?'BẬT':'TẮT'} · App:${S.ap.length}`,'om-g':p.xhigh_ok===false?'LỖI':'xhigh 100%'});
$('a-bx').innerHTML=`<div><span class="in">App (${S.ap.length}):</span> ${S.ap.length?S.ap.map(E).join(' · '):'tquota · MCP'}</div><div class="mu">Proxy :9781 (${S.eg}) · DLP ${S.dl} · Linked ${S.al.length}</div>`;
rMsh(ns,m,top);
}
function dCh(){
const mu=S.lt?'#64748b':'#8a97b8',g2=S.lt?'#e2e8f0':'#94a3b829',H=hm(),kLo=mx(0,mn(...R.k)-2),kHi=mx(kLo+8,mx(...R.k)+2);
const P=(id,fn)=>{const c=$(id);if(!c)return;const r=c.getBoundingClientRect();if(r.width<10||r.height<10)return;const d=mn(2,devicePixelRatio||1),W=M.round(r.width*d),Ht=M.round(r.height*d);if(c.width!==W||c.height!==Ht){c.width=W;c.height=Ht;}const x=c.getContext('2d');x.setTransform(d,0,0,d,0,0);x.clearRect(0,0,r.width,r.height);x.font='600 9px ui-monospace,Consolas,monospace';fn(x,r.width,r.height);};
const ln=(x,p,cl,da)=>{x.save();x.strokeStyle=cl;x.lineWidth=1.7;if(da)x.setLineDash(da);x.beginPath();p.forEach(([X,Y],i)=>i?x.lineTo(X,Y):x.moveTo(X,Y));x.stroke();x.restore();};
[['c-ram',0,90,3,['80M','0'],`Máy ${F(S.w,0)}M${S.s>0?' · Peer '+F(S.s,0)+'M':''}`,'#38bdf8',[[R.w,'#38bdf8',1],...(S.s>0?[[R.s,'#34d399',1]]:[])],80],['c-kal',kLo,kHi,2,[`${F(kHi,0)}m`,`${F(kLo,0)}m`],`RTT ${F(S.k)}ms`,'#34d399',[[R.k,'#34d399',1]],0],['c-ph',0,1,2,['100%','0%'],`CPU ${S.cp|0}% · GPU ${S.gu|0}%`,'#38bdf8',[[R.ph.map(q=>q.x),'#38bdf8',1],[R.ph.map(q=>q.y),'#a78bfa',0]],0]].forEach(([id,lo,hi,rs,ax,hd,hc,ss,lim])=>P(id,(x,W,Ht)=>{
const pw=W-34,ph=Ht-20,my=v=>12+ph-(clm(v,lo,hi)-lo)/(hi-lo)*ph;
for(let i=0;i<=rs;i++){const y=12+ph*i/rs;ln(x,[[28,y],[28+pw,y]],g2);}
x.fillStyle=lim?'#fb7185':mu;x.fillText(ax[0],1,16);x.fillStyle=mu;x.fillText(ax[1],4,15+ph);x.fillStyle=hc;x.fillText(hd,32,9);
if(lim)ln(x,[[28,my(lim)],[28+pw,my(lim)]],'#fb7185',[4,3]);
ss.forEach(([a,cl,fl])=>{const p=a.map((v,i)=>[28+i*pw/(a.length-1),my(v)]);if(fl){x.save();x.fillStyle=cl;x.globalAlpha=.14;x.beginPath();x.moveTo(p[0][0],12+ph);p.forEach(([X,Y])=>x.lineTo(X,Y));x.lineTo(p[p.length-1][0],12+ph);x.closePath();x.fill();x.restore();}ln(x,p,cl);});
}));
P('c-ht',(x,W,Ht)=>{const lw=58,cw=(W-64)/12,rh=(Ht-14)/5;x.fillStyle='#2dd4bf';x.fillText('5 LỚP',1,9);R.hn.forEach((nm,r)=>{const y0=13+r*rh;x.fillStyle=mu;x.fillText(nm,1,y0+rh*.76);for(let k=0;k<12;k++){x.fillStyle=hC(H,R.ht[r][k]);x.fillRect(lw+k*cw+1,y0+1.5,mx(2,cw-2.4),mx(3,rh-3));}});});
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
if(!d)return;if(d.genesis&&!S.g)S.g=d.genesis;
const z=d.zero_weight,ph=d.phantom?.client,pl=d.platform,pr=S.pr=d.peer||S.pr;
if(z?.daemon_ram_mb!=null){S.w=+z.daemon_ram_mb;S.fr=+(z.host_free_ram_gb??S.fr);init?sd(R.w,S.w,.45):psh(R.w,S.w);}
if(ph?.direct_rtt_ms!=null){const o=+ph.direct_rtt_ms;S.tx=ph.tx_bytes||0;S.rx=ph.rx_bytes||0;S.k=init?o:S.k*.7+o*.3;init?sd(R.k,o,.6,.4,99):psh(R.k,S.k);}else if(!init)psh(R.k,S.k);
S.s=+(pr?.zero_weight?.daemon_ram_mb??S.s);
if(pl){
if(pl.organism){S.or=pl.organism;if(pl.organism.peer_rss>0)S.s=+pl.organism.peer_rss;}
S.pm=pl.prism||S.pm;if(pl.mycelium?.mode)S.my=pl.mycelium;
S.cp=+(pl.host_cpu_pct??S.cp);S.fr=+(pl.host_free_ram_gb??S.fr);S.gn=pl.gpu_name?String(pl.gpu_name):S.gn;S.gt=+(pl.gpu_temp_c??S.gt);S.gu=+(pl.gpu_util_pct??S.gu);
if(pl.vram_total_mb)S.vr=M.round((pl.vram_total_mb-(pl.vram_free_mb||0))/pl.vram_total_mb*100);S.cu=+pl.colab_cu||S.cu;S.ap=pl.apps_online||[];S.al=pl.apps_linked||[];S.eg=pl.egress_requests||0;S.dl=pl.egress_dlp_blocked||0;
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
$('charts').innerHTML=[['cy','1. RAM & CPU','p-gov','ok','OK','sil-list','c-ram','p-l7','Luật 7: <80M',[['Dọn RAM','cryo'],['Khôi phục','thaw']]],['gr','2. Lưới & Trễ','p-tun','in','-- ms','net-kpi','c-kal','p-tx','↑0M ↓0M',[['Đo RTT','mprobe','bio'],['Đồng bộ','sync2']]],['vi','3. GPU & CAS','p-cu','vi','-- CU','gpu-kpi','c-ph','th-r','Free --',[['CAS','hcas'],['Vault','mvault']]],['tl','4. Quota & Bảo mật','om-g','ok','xhigh','sub-kpi','c-ht','p-pl','PRISM · :9781',[['Kháng thể','himm'],['Gate','gate']]]].map(([dc,ti,si,sc,sv,ki,cv,fi,fv,bs])=>`<article class="card"><div class="ch"><span class="ct"><i style="background:var(--${dc})"></i>${ti}</span><span class="m ${sc}" id="${si}">${sv}</span></div><div class="cb"><div id="${ki}" class="kr"></div><canvas id="${cv}" class="cv"></canvas><div class="sb"><span class="mu m el" id="${fi}">${fv}</span><div class="row g4">${bs.map(([l,k,cl])=>`<button class="xs${cl?' '+cl:''}" onclick="act('${k}')">${l}</button>`).join('')}</div></div></div></article>`).join('');
$('m-bar').innerHTML=Object.entries(MS).map(([k,l])=>`<button class="mb" data-m="${k}" onclick="setMode('${k}')">${l}</button>`).join('');
$('fl-bar').innerHTML=[['all','Tất cả'],['sync','Lưới'],['apps','App'],['egress','Bảo mật'],['compute','Tăng tốc']].map(([k,l])=>`<button class="flt ${k==='all'?'active':''}" data-f="${k}" onclick="sFt('${k}')">${l}</button>`).join('');
$('s-tb').innerHTML=[['mesh','[1] Lưới'],['carts','[2] App & Mod'],['hyperdrive','[3] Công cụ'],['galactic','[4] Bench']].map(([k,l])=>`<button class="tab ${k==='mesh'?'active':''}" data-id="${k}" onclick="sS('${k}')">${l}</button>`).join('');
$('h-cards').innerHTML=[['1. Test nền','Bifrost','bif'],['2. Chuyển phiên','WIP','cont'],['3. 0-Token','Darwin','darw'],['4. Kho CAS','Mirage','hcas'],['5. Overdrive','Codex V8','over'],['6. Sentinel 429','Shield','sent']].map(([t,d,ac])=>cc(t,'Chạy',d,`act('${ac}')`,'','in')).join('');
$('ac-m').innerHTML=bt([['Chọn Máy','msolar'],['Spore','mspore'],['Ngữ cảnh','mtp'],['Test 6x','hben']]);
$('ac-h').innerHTML=bt([['Overdrive','over'],['Sentinel 429','sent'],['Bifrost','bif'],['Darwin','darw'],['CAS','hcas'],['Kháng thể','himm']]);
$('ac-g').innerHTML=bt([['Bench v9','b9'],['Bench 29','b29']]);
try{if(localStorage.getItem('ch_th')==='l'){S.lt=1;document.body?.classList?.toggle('light',true);T('th-b','Tối');}}catch(_){}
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


def build_kolmogorov_packed_html(init_state_json: str = "null", etag_json: str = '""') -> bytes:
    """Emit self-unpacking DecompressionStream('deflate-raw') capsule."""
    s_b64 = _deflate_raw_b64(init_state_json)
    boot = (
        "<!doctype html><meta charset=utf-8><title>CHIMERA v31</title>"
        "<body style=margin:0;background:#080a16;color:#60a5fa;font:12px/1 monospace;padding:12px>"
        "<!-- CHIMERA-HYPER v2.0 -->CHIMERA ORGANISM v31...<script>"
        "const _u=x=>new Response(new Blob([Uint8Array.from(atob(x),c=>c.charCodeAt(0))]).stream().pipeThrough(new DecompressionStream('deflate-raw'))).text();"
        f"(async()=>{{const[h,s]=await Promise.all([_u('{_RAW_DEFLATE_B64}'),_u('{s_b64}')]);"
        f"document.open();document.write(h.replace('/*__INIT_STATE__*/null',()=>s).replace('/*__INIT_ETAG__*/\"\"',()=>JSON.stringify({etag_json})));document.close()}})();</script>"
    )
    return boot.encode("utf-8")
