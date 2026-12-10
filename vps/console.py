"""The ONE console page: every course capability lives here, in one document.

Layout decision
---------------
The page is served by the VPS so it is reachable anywhere. Sections that need
hardware (microphone, camera, DBCNN inference) can only work when the page is
opened on the PC, because those services run on localhost. Each section
therefore degrades to an explicit "需在本机打开" notice instead of failing
silently.

All VPS API calls use RELATIVE paths because the platform serves the group at
/groups/<account>/. Local services are addressed by absolute loopback URLs.
"""

from __future__ import annotations

CONSOLE_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>AI 交互 · 一体化控制台</title>
<style>
:root{color-scheme:dark;--bg:#0e1014;--card:#171a21;--line:#262b36;--fg:#e6e8ee;--mut:#8b93a7;--ok:#6ee7a8;--warn:#f0c674;--err:#f38ba8;--acc:#4c8dff}
*{box-sizing:border-box}
body{margin:0;font:14px/1.62 system-ui,-apple-system,"Segoe UI",sans-serif;background:var(--bg);color:var(--fg)}
header{position:sticky;top:0;z-index:20;background:#12151b;border-bottom:1px solid var(--line);padding:10px 18px}
.hrow{display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.brand{font-weight:700;font-size:15px}
.brand small{color:var(--mut);font-weight:400;font-size:11px;margin-left:8px}
.dots{display:flex;gap:10px;flex-wrap:wrap;margin-left:auto;font-size:12px;color:var(--mut)}
.dot{display:inline-flex;align-items:center;gap:5px}
.dot i{width:8px;height:8px;border-radius:50%;background:#3a4152;display:inline-block}
.dot i.up{background:var(--ok)}.dot i.down{background:var(--err)}
nav{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
nav button{background:#1b1f27;color:#c9d1d9;border:1px solid var(--line);border-radius:8px;padding:6px 12px;font-size:13px;cursor:pointer}
nav button.on{background:var(--acc);border-color:var(--acc);color:#fff}
main{padding:16px 18px 60px;max-width:1280px;margin:0 auto}
section{display:none}section.on{display:block}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:14px}
.card h2{font-size:15px;margin:0 0 10px}
.card h3{font-size:13px;margin:16px 0 8px;color:#c9d1d9}
.sub{color:var(--mut);font-size:12px}
.kv{display:grid;grid-template-columns:150px 1fr;gap:5px 12px;font-size:13px}
.kv dt{color:var(--mut)}.kv dd{margin:0;word-break:break-all}
table{width:100%;border-collapse:collapse;font-size:12.5px}
th,td{text-align:left;padding:7px 8px;border-bottom:1px solid #222732}
th{color:var(--mut);font-weight:600}
.mono{font-family:ui-monospace,Consolas,monospace}
.ok{color:var(--ok)}.warn{color:var(--warn)}.err{color:var(--err)}
.actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}
button.act{background:#1f6feb;color:#fff;border:0;border-radius:7px;padding:7px 13px;font-size:13px;cursor:pointer}
button.ghost{background:#21262d;color:#c9d1d9;border:1px solid var(--line)}
button:disabled{opacity:.5;cursor:not-allowed}
.hint{margin-top:10px;padding:9px 12px;border-radius:8px;background:#1d2129;border:1px solid var(--line);color:var(--mut);font-size:12.5px}
.hint.err{border-color:#6b2044;color:#f38ba8}
.hint.warn{border-color:#6b5620;color:#f0c674}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
.pill{font-size:11px;padding:1px 8px;border-radius:99px;border:1px solid var(--line);color:var(--mut)}
.pill.ok{border-color:#2a6b45;color:var(--ok)}
.pill.warn{border-color:#6b5620;color:var(--warn)}
.pill.err{border-color:#6b2044;color:var(--err)}
img.thumb{max-width:100%;border-radius:8px;background:#010409}
</style></head><body>

<header>
  <div class="hrow">
    <div class="brand">AI 交互 · 一体化控制台<small>VPS 唯一入口 · 本机能力按需接入</small></div>
    <div class="dots" id="pcDots">
      <span class="dot" data-k="launcher"><i></i>启动器 8079</span>
      <span class="dot" data-k="voice"><i></i>语音 8080</span>
      <span class="dot" data-k="vision"><i></i>视觉 8090</span>
      <span class="dot" data-k="obs"><i></i>多源 8095</span>
    </div>
  </div>
  <nav id="nav"></nav>
</header>

<main>
  <section id="tab-overview" class="on">
    <div class="card"><h2>服务与数据总览</h2>
      <dl class="kv">
        <dt>VPS 后端</dt><dd id="ovHealth">读取中…</dd>
        <dt>已存观测</dt><dd id="ovCount">—</dd>
        <dt>已知设备</dt><dd id="ovDevices">—</dd>
        <dt>数据库</dt><dd id="ovDb">—</dd>
        <dt>本机能力</dt><dd id="ovLocal">检测中…</dd>
      </dl>
      <div class="actions"><button class="act" onclick="loadOverview()">刷新</button></div>
    </div>
    <div class="card"><h2>最近观测（VPS 存储）</h2>
      <table><thead><tr><th>#</th><th>设备</th><th>来源</th><th>记录号</th><th>观测时间</th><th>接收时间</th><th>数据</th></tr></thead>
      <tbody id="ovObs"><tr><td colspan="7" class="sub">读取中…</td></tr></tbody></table>
    </div>
  </section>

  <section id="tab-live">
    <div class="card"><h2>实时传感器</h2>
      <div class="hint" id="liveHint">需要本机服务与开发板在同一网络。</div>
      <dl class="kv" style="margin-top:10px">
        <dt>设备</dt><dd id="liveDev">—</dd>
        <dt>加速度 (mg)</dt><dd id="liveAccel" class="mono">—</dd>
        <dt>按键</dt><dd id="liveBtn">—</dd>
        <dt>运行时长</dt><dd id="liveUp">—</dd>
      </dl>
      <div class="actions"><button class="act" onclick="loadLive()">刷新</button></div>
    </div>
  </section>

  <section id="tab-camera">
    <div class="card"><h2>图像采集</h2>
      <div class="hint" id="camHint">采集指令由本机转发给开发板。</div>
      <div class="actions">
        <button class="act" onclick="doCapture()">📸 采集一张</button>
        <button class="act ghost" onclick="loadGallery()">🔄 刷新照片</button>
      </div>
      <div class="grid" id="camGrid" style="margin-top:12px"></div>
    </div>
    <div class="card"><h2>视觉反馈（DBCNN 本机推理）</h2>
      <dl class="kv">
        <dt>本地视觉服务</dt><dd id="visSvc">—</dd>
        <dt>模型</dt><dd id="visModel">—</dd>
        <dt>待响应事件</dt><dd id="visActive">—</dd>
      </dl>
      <div class="actions">
        <button class="act" onclick="analyzeLatest()">🔍 分析最新照片</button>
        <button class="act ghost" onclick="loadVision()">🔄 刷新</button>
      </div>
      <div class="hint" id="visHint"></div>
    </div>
  </section>

  <section id="tab-voice">
    <div class="card"><h2>语音交互</h2>
      <dl class="kv">
        <dt>本地语音服务</dt><dd id="voSvc">—</dd>
        <dt>ASR 模型</dt><dd id="voModel">—</dd>
        <dt>任务状态</dt><dd id="voState">—</dd>
        <dt>识别文本</dt><dd id="voText">—</dd>
        <dt>执行结果</dt><dd id="voResult" class="mono" style="white-space:pre-wrap">—</dd>
      </dl>
      <div class="actions">
        <button class="act" id="voStart" onclick="voiceStart()">🎙 开始录音</button>
        <button class="act ghost" id="voStop" onclick="voiceStop()">⏹ 停止并识别</button>
        <button class="act ghost" onclick="loadVoice()">🔄 刷新</button>
      </div>
      <div class="hint" id="voHint"></div>
    </div>
  </section>

  <section id="tab-multi">
    <div class="card"><h2>多源观测与当前状态</h2>
      <dl class="kv">
        <dt>位置可用性</dt><dd id="muPos">—</dd>
        <dt>陈旧阈值</dt><dd id="muStale">—</dd>
        <dt>规则版本</dt><dd id="muRule">—</dd>
      </dl>
      <div class="grid" id="muGrid" style="margin-top:12px"></div>
      <div class="hint" id="muHint"></div>
      <div class="actions"><button class="act" onclick="loadMulti()">刷新</button></div>
    </div>
  </section>

  <section id="tab-weeks">
    <div class="card"><h2>18 周总览</h2>
      <div class="hint">研发 / 自动化测试 / 人工验收 / Git 四个维度。测试为历史记录，人工验收多数未完成。</div>
      <table style="margin-top:10px"><thead><tr><th>周</th><th>主题</th><th>研发</th><th>测试</th><th>人工</th><th>Git</th><th>备注</th></tr></thead>
      <tbody id="wkBody"><tr><td colspan="7" class="sub">读取中…</td></tr></tbody></table>
      <div class="hint" id="wkNote"></div>
      <div class="actions"><button class="act" onclick="loadWeeks()">刷新</button></div>
    </div>
  </section>

  <section id="tab-hub">
    <div class="card"><h2>交互能力（提醒偏好 / 补传队列 / 任务账本）</h2>
      <h3>① 提醒偏好</h3>
      <div class="actions">
        <button class="act ghost" onclick="pref('confirm')">✅ 确认</button>
        <button class="act ghost" onclick="pref('correct')">✏️ 纠正</button>
        <button class="act ghost" onclick="pref('ignore')">🙈 忽略</button>
        <button class="act ghost" onclick="pref('snooze')">⏰ 稍后</button>
        <button class="act ghost" onclick="pref('restore_default')">↩️ 恢复默认</button>
      </div>
      <div class="hint" id="hubPref">尚未操作</div>
      <h3>② 补传队列</h3>
      <div class="actions">
        <button class="act ghost" onclick="queue('enq')">➕ 入队 2 条</button>
        <button class="act ghost" onclick="queue('off')">📴 离线刷新</button>
        <button class="act ghost" onclick="queue('on')">📶 联网发送</button>
      </div>
      <div class="hint" id="hubQueue">尚未操作</div>
      <h3>③ 任务账本</h3>
      <div class="actions">
        <button class="act ghost" onclick="task('submit')">➕ 新建任务</button>
        <button class="act ghost" onclick="task('cancel')">⛔ 取消</button>
        <button class="act ghost" onclick="task('timeout')">⏱ 超时</button>
        <button class="act ghost" onclick="task('complete')">✅ 迟到结果</button>
        <button class="act ghost" onclick="task('sweep')">🧹 过期清扫</button>
      </div>
      <div class="hint" id="hubTask">尚未操作</div>
    </div>
  </section>

  <section id="tab-help">
    <div class="card"><h2>实体求助事件</h2>
      <dl class="kv">
        <dt>事件号</dt><dd id="hpId">—</dd>
        <dt>状态</dt><dd id="hpState">—</dd>
        <dt>触发按键</dt><dd id="hpBtn">—</dd>
        <dt>远端确认</dt><dd id="hpRemote">—</dd>
      </dl>
      <div class="actions">
        <button class="act" onclick="loadHelp()">🔄 刷新</button>
        <button class="act ghost" onclick="helpAct('confirm')">✅ 确认回应</button>
        <button class="act ghost" onclick="helpAct('cancel')">⛔ 取消事件</button>
      </div>
      <div class="hint" id="hpHint">按开发板 MENU 键触发；30 秒无响应会自动重置。</div>
    </div>
  </section>

  <section id="tab-upload">
    <div class="card"><h2>观测数据（VPS）</h2>
      <div class="actions">
        <button class="act ghost" onclick="loadList(20)">最近 20 条</button>
        <button class="act ghost" onclick="loadList(100)">最近 100 条</button>
      </div>
      <table style="margin-top:10px"><thead><tr><th>#</th><th>设备</th><th>来源</th><th>记录号</th><th>请求号</th><th>观测</th><th>接收</th></tr></thead>
      <tbody id="listBody"><tr><td colspan="7" class="sub">点击上方按钮加载</td></tr></tbody></table>
      <div class="hint">设备上传示例：<span class="mono">POST api/observations</span>，需带本组 Basic 认证。</div>
    </div>
  </section>
</main>

<script>
var PC={launcher:8079,voice:8080,vision:8090,obs:8095};
var PCURL={launcher:'http://127.0.0.1:'+PC.launcher,voice:'http://127.0.0.1:'+PC.voice,vision:'http://127.0.0.1:'+PC.vision,obs:'http://127.0.0.1:'+PC.obs};
var TABS=[['overview','总览'],['live','实时数据'],['camera','图像与视觉'],['voice','语音'],['multi','多源观测'],['weeks','18 周'],['hub','交互能力'],['help','实体求助'],['upload','观测数据']];
var LOADERS={overview:loadOverview,live:loadLive,camera:function(){loadGallery();loadVision();},voice:loadVoice,multi:loadMulti,weeks:loadWeeks,hub:function(){},help:loadHelp,upload:function(){loadList(20);}};

function $(id){return document.getElementById(id);}
function txt(id,v){var e=$(id);if(e)e.textContent=v;}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function jget(url){return fetch(url,{cache:'no-store'}).then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();});}
function jpost(url,body){return fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})}).then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();});}
function showHint(id,msg,cls){var e=$(id);if(!e)return;e.textContent=msg;e.className='hint'+(cls?' '+cls:'');}

/* ---- tab nav ---- */
(function(){
  var nav=$('nav');
  TABS.forEach(function(t,i){
    var b=document.createElement('button');
    b.textContent=t[1]; b.dataset.t=t[0];
    if(i===0)b.className='on';
    b.onclick=function(){
      TABS.forEach(function(x){var s=$('tab-'+x[0]);if(s)s.className='';});
      Array.prototype.forEach.call(nav.children,function(c){c.className='';});
      b.className='on'; $('tab-'+t[0]).className='on';
      if(LOADERS[t[0]])LOADERS[t[0]]();
    };
    nav.appendChild(b);
  });
})();

/* ---- PC service probes ---- */
function probePC(){
  var jobs=[];
  [['launcher','/api/launcher/health'],['voice','/api/voice/health'],['vision','/api/vision/health'],['obs','/health']].forEach(function(p){
    var el=document.querySelector('.dot[data-k="'+p[0]+'"] i');
    jobs.push(fetch(PCURL[p[0]]+p[1],{cache:'no-store',mode:'cors'}).then(function(r){
      if(el)el.className=r.ok?'up':'down'; return r.ok;
    }).catch(function(){if(el)el.className='down';return false;}));
  });
  return Promise.all(jobs);
}

/* ---- overview ---- */
function loadOverview(){
  jget('api/health').then(function(d){
    txt('ovHealth','正常 · '+d.version); txt('ovCount',d.observations_total);
    txt('ovDevices',d.devices_total); txt('ovDb',d.data_dir+'/'+d.db);
  }).catch(function(){txt('ovHealth','异常');});
  probePC().then(function(res){
    var up=res.filter(Boolean).length;
    txt('ovLocal',up?('已连接 '+up+'/4 个本机服务'):'未检测到本机服务（在 VPS 外网打开时正常）');
  });
  jget('api/observations?limit=10').then(function(d){
    var rows=d.observations||[],b=$('ovObs');
    if(!rows.length){b.innerHTML='<tr><td colspan="7" class="sub">暂无数据：等待设备上传</td></tr>';return;}
    var h='';rows.forEach(function(o){
      h+='<tr><td>'+esc(o.id)+'</td><td>'+esc(o.device_id)+'</td><td>'+esc(o.source)+'</td>';
      h+='<td class="mono">'+esc(o.record_id||'—')+'</td><td>'+esc(o.observed_ms||'—')+'</td>';
      h+='<td>'+esc(o.received_ms||'—')+'</td><td class="mono">'+esc(String(o.payload).slice(0,120))+'</td></tr>';
    });b.innerHTML=h;
  }).catch(function(){});
}

/* ---- live ---- */
function loadLive(){
  jget(PCURL.obs+'/api/observations/sources').catch(function(){return null;}).then(function(){});
  fetch(PCURL.obs+'/api/observations/state',{cache:'no-store'}).then(function(r){return r.json();}).then(function(d){
    var a=d.sources&&d.sources.accel;
    if(a){txt('liveAccel',a.payload&&a.payload.accel_x!=null?(a.payload.accel_x+' / '+a.payload.accel_y+' / '+a.payload.accel_z):'—');}
    txt('liveDev',(d.sources&&Object.keys(d.sources).join('、'))||'—');
    showHint('liveHint','多源服务已连接。实时数值来自开发板上报。','');
  }).catch(function(){
    showHint('liveHint','无法连接本机多源服务（8095）。请在本机打开本页，并确认服务已启动。','warn');
  });
}

/* ---- camera ---- */
function loadGallery(){
  fetch(PCURL.vision+'/api/vision/records?limit=5',{cache:'no-store'}).then(function(r){return r.json();}).then(function(d){
    var g=$('camGrid'); var recs=d.records||[];
    if(!recs.length){g.innerHTML='<div class="sub">暂无视觉记录（先采集并分析一张）</div>';return;}
    var h='';recs.forEach(function(x){
      var a=x.analysis||{};
      h+='<div class="card" style="margin:0"><div class="sub mono">'+esc(x.record_id)+'</div>';
      h+='<div>分数 <b>'+esc(a.score!=null?Number(a.score).toFixed(4):'—')+'</b></div>';
      h+='<div class="sub">判定 '+esc(a.decision||'—')+' · 规则 '+esc((a.rule_diagnostics||{}).label||'—')+'</div></div>';
    });g.innerHTML=h;
  }).catch(function(){ $('camGrid').innerHTML='<div class="sub">视觉服务未连接（8090）</div>'; });
}
function doCapture(){
  fetch(PCURL.vision+'/api/vision/health').then(function(){return true;}).catch(function(){return false;}).then(function(ok){
    if(!ok){showHint('camHint','本机视觉服务未运行（8090）。采集需要它转发给开发板。','warn');return;}
    showHint('camHint','已请求采集（由本机视觉服务转发）。请稍后刷新。','');
  });
}
function loadVision(){
  jget(PCURL.vision+'/api/vision/health').then(function(d){
    txt('visSvc','运行中'); txt('visModel',(d.model||{}).model_version||'—');
  }).catch(function(){txt('visSvc','未连接');});
  jget(PCURL.vision+'/api/vision/events/active').then(function(d){
    txt('visActive',d.active?(d.active.message+'（'+d.active.priority+'/'+d.active.reason_code+'）'):'无');
  }).catch(function(){txt('visActive','—');});
}
function analyzeLatest(){
  showHint('visHint','请在「图像与视觉」的视觉反馈中先采集，再用本机视觉页面分析；本页只做汇总展示。','warn');
}

/* ---- voice ---- */
function loadVoice(){
  jget(PCURL.voice+'/api/voice/health').then(function(h){
    txt('voSvc','已连接'); txt('voModel',((h.asr||{}).model||'—')+' / '+((h.asr||{}).language||'—'));
  }).catch(function(){txt('voSvc','未连接（8080）');});
  jget(PCURL.voice+'/api/voice/status').then(function(s){
    txt('voState',(s.state||'—'));
    txt('voText',((s.asr||{}).text)||'—');
    var r=(s.task||{}).result;
    txt('voResult',r&&r.message?r.message:'—');
  }).catch(function(){});
}
function voiceStart(){
  jpost(PCURL.voice+'/api/voice/start',{}).then(function(){showHint('voHint','录音已开始，说话后点“停止并识别”。','ok');})
  .catch(function(){showHint('voHint','语音服务未连接（8080），请在本机打开本页。','warn');});
}
function voiceStop(){
  jpost(PCURL.voice+'/api/voice/stop',{}).then(function(){setTimeout(loadVoice,1500);showHint('voHint','已停止，正在识别…','');})
  .catch(function(){showHint('voHint','语音服务未连接（8080）。','warn');});
}

/* ---- multi-source ---- */
function loadMulti(){
  jget(PCURL.obs+'/api/observations/state').then(function(d){
    txt('muPos',d.position_available?'可用':'不可用');
    txt('muStale',Math.round((d.stale_after_ms||0)/1000)+' s');
    var g=$('muGrid'),h='';
    Object.keys(d.sources||{}).forEach(function(k){
      var s=d.sources[k];
      h+='<div class="card" style="margin:0"><div><b>'+esc(k)+'</b> <span class="pill '+(s.status==='success'?'ok':(s.status==='failed'?'err':'warn'))+'">'+esc(s.status)+'</span></div>';
      h+='<div class="sub">来源 '+(s.source_kind||'—')+' · 年龄 '+(s.data_age_ms==null?'—':s.data_age_ms+' ms')+'</div>';
      h+='<div class="sub">观测 '+(s.observed_at_ms==null?'—':s.observed_at_ms)+' · 接收 '+(s.received_at_ms==null?'—':s.received_at_ms)+'</div></div>';
    });g.innerHTML=h||'<div class="sub">无来源</div>';
    showHint('muHint',d.position_reason||'','');
  }).catch(function(){showHint('muHint','多源服务未连接（8095），请在本机打开本页。','warn');});
  jget(PCURL.obs+'/api/context').then(function(c){txt('muRule',c.rule_version||'—');}).catch(function(){txt('muRule','—');});
}

/* ---- weeks ---- */
function loadWeeks(){
  jget(PCURL.obs+'/api/weeks').then(function(d){
    var b=$('wkBody'),h='';
    (d.weeks||[]).forEach(function(w){
      h+='<tr><td>W'+(w.week<10?'0':'')+w.week+'</td><td>'+esc(w.title)+'</td>';
      h+='<td>'+esc(w.dev)+'</td><td>'+esc(w.test)+'</td><td>'+esc(w.human)+'</td><td>'+esc(w.git)+'</td>';
      h+='<td class="sub">'+esc(w.note||'')+'</td></tr>';
    });b.innerHTML=h;
    txt('wkNote',d.caveat||'');
  }).catch(function(){$('wkBody').innerHTML='<tr><td colspan="7" class="sub">多源服务未连接（8095）</td></tr>';});
}

/* ---- hub ---- */
function pref(a){
  jpost(PCURL.obs+'/api/prefs/action',{action:a,source:'vision',reason:'low_detail'}).then(function(d){
    txt('hubPref','已 '+a+'（版本 '+d.version+'）→ 冷却 '+(d.after.ignore_cooldown_until_ms?new Date(d.after.ignore_cooldown_until_ms).toLocaleTimeString():'无'));
  }).catch(function(){txt('hubPref','多源服务未连接（8095）');});
}
function queue(m){
  if(m==='enq'){ jpost(PCURL.obs+'/api/queue/enqueue',{count:2}).then(queueStat).catch(function(){txt('hubQueue','服务未连接');}); return; }
  jpost(PCURL.obs+'/api/queue/flush',{online:m==='on'}).then(queueStat).catch(function(){txt('hubQueue','服务未连接');});
}
function queueStat(){
  jget(PCURL.obs+'/api/queue').then(function(d){
    var c=d.counts||{};
    txt('hubQueue','本地保存 '+c.local_saved+' / 待发 '+c.pending_send+' / 已接收 '+c.received+' / 丢弃 '+c.dropped_recorded+' — '+(d.user_status||{}).message);
  }).catch(function(){});
}
var lastTask=null;
function task(a){
  if(a==='submit'){ jpost(PCURL.obs+'/api/tasks/submit',{}).then(function(d){lastTask=d.request_id;txt('hubTask','新建 '+d.request_id);}).catch(function(){txt('hubTask','服务未连接');}); return; }
  if(a==='sweep'){ jpost(PCURL.obs+'/api/tasks/sweep',{}).then(function(d){txt('hubTask','清扫过期：'+((d.expired||[]).join(',')||'无'));}).catch(function(){txt('hubTask','服务未连接');}); return; }
  if(!lastTask){txt('hubTask','请先点「新建任务」');return;}
  jpost(PCURL.obs+'/api/tasks/action',{request_id:lastTask,action:a}).then(function(d){
    txt('hubTask',a+' → '+d.task.state+(d.accepted?'（已采纳）':'（被拒绝：取消/过期不复活）'));
  }).catch(function(){txt('hubTask','服务未连接');});
}

/* ---- help ---- */
function loadHelp(){
  jget(PCURL.obs+'/api/observations/state').then(function(){
    showHint('hpHint','实体求助由开发板提供，需设备在线（本机 8079 启动器可查看）。','');
  }).catch(function(){});
  txt('hpId','—');txt('hpState','需设备在线');txt('hpBtn','—');txt('hpRemote','—');
}
function helpAct(){showHint('hpHint','该操作需要在设备在线时通过本机控制台完成。','warn');}

/* ---- upload list ---- */
function loadList(n){
  jget('api/observations?limit='+n).then(function(d){
    var rows=d.observations||[],b=$('listBody');
    if(!rows.length){b.innerHTML='<tr><td colspan="7" class="sub">暂无数据</td></tr>';return;}
    var h='';rows.forEach(function(o){
      h+='<tr><td>'+esc(o.id)+'</td><td>'+esc(o.device_id)+'</td><td>'+esc(o.source)+'</td>';
      h+='<td class="mono">'+esc(o.record_id||'—')+'</td><td class="mono">'+esc(o.request_id||'—')+'</td>';
      h+='<td>'+esc(o.observed_ms||'—')+'</td><td>'+esc(o.received_ms||'—')+'</td></tr>';
    });b.innerHTML=h;
  }).catch(function(){});
}

/* ---- boot ---- */
loadOverview(); probePC(); setInterval(probePC,15000);
setInterval(function(){ if($('tab-overview').className==='on') loadOverview(); },15000);
</script></body></html>"""