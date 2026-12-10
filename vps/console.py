"""The ONE console page. It talks to nothing but its own origin (the VPS).

Everything the page shows comes from the VPS hub; anything that must run on the
PC (ASR, DBCNN) is requested as a queued command that the PC worker picks up.
That is why there is no 127.0.0.1 reference anywhere in this file.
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
.dots{display:flex;gap:12px;flex-wrap:wrap;margin-left:auto;font-size:12px;color:var(--mut)}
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
.hint{margin-top:10px;padding:9px 12px;border-radius:8px;background:#1d2129;border:1px solid var(--line);color:var(--mut);font-size:12.5px;white-space:pre-wrap}
.hint.err{border-color:#6b2044;color:#f38ba8}
.hint.warn{border-color:#6b5620;color:#f0c674}
.hint.ok{border-color:#2a6b45;color:var(--ok)}
.grid{display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(240px,1fr))}
.pill{font-size:11px;padding:1px 8px;border-radius:99px;border:1px solid var(--line);color:var(--mut)}
.pill.ok{border-color:#2a6b45;color:var(--ok)}
.pill.warn{border-color:#6b5620;color:var(--warn)}
.pill.err{border-color:#6b2044;color:var(--err)}
</style></head><body>

<header>
  <div class="hrow">
    <div class="brand">AI 交互 · 一体化控制台<small>单一入口 · 数据与指令都经 VPS</small></div>
    <div class="dots">
      <span class="dot"><i id="dotHub"></i>VPS</span>
      <span class="dot"><i id="dotPC"></i>电脑执行端</span>
      <span class="dot"><i id="dotDev"></i>开发板</span>
    </div>
  </div>
  <nav id="nav"></nav>
</header>

<main>
  <section id="tab-overview" class="on">
    <div class="card"><h2>总览</h2>
      <dl class="kv">
        <dt>VPS 后端</dt><dd id="ovHealth">读取中…</dd>
        <dt>已存观测</dt><dd id="ovCount">—</dd>
        <dt>视觉记录</dt><dd id="ovVision">—</dd>
        <dt>语音任务</dt><dd id="ovVoice">—</dd>
        <dt>待执行指令</dt><dd id="ovCmds">—</dd>
        <dt>电脑执行端</dt><dd id="ovPC">—</dd>
        <dt>开发板</dt><dd id="ovDev">—</dd>
      </dl>
      <div class="actions"><button class="act" onclick="loadOverview()">刷新</button></div>
    </div>
    <div class="card"><h2>最近观测</h2>
      <table><thead><tr><th>#</th><th>设备</th><th>来源</th><th>记录号</th><th>观测时间</th><th>接收时间</th><th>数据</th></tr></thead>
      <tbody id="ovObs"><tr><td colspan="7" class="sub">读取中…</td></tr></tbody></table>
    </div>
  </section>

  <section id="tab-live">
    <div class="card"><h2>实时传感器</h2>
      <div class="hint" id="liveHint">数据由开发板或电脑执行端上报到 VPS。</div>
      <dl class="kv" style="margin-top:10px">
        <dt>设备</dt><dd id="liveDev">—</dd>
        <dt>加速度 (mg)</dt><dd id="liveAccel" class="mono">—</dd>
        <dt>按键</dt><dd id="liveBtn">—</dd>
        <dt>运行时长</dt><dd id="liveUp">—</dd>
        <dt>上报时间</dt><dd id="liveAge">—</dd>
      </dl>
      <div class="actions"><button class="act" onclick="loadLive()">刷新</button></div>
    </div>
  </section>

  <section id="tab-camera">
    <div class="card"><h2>图像采集与视觉分析</h2>
      <div class="hint" id="camHint">采集与推理在电脑执行端完成；这里下发指令并读取结果。</div>
      <div class="actions">
        <button class="act" onclick="cmd('camera.capture',{})">📸 采集一张</button>
        <button class="act ghost" onclick="cmd('vision.analyze_latest',{})">🔍 分析最新照片</button>
        <button class="act ghost" onclick="loadVision()">🔄 刷新</button>
      </div>
      <div class="hint" id="camOut">尚未操作</div>
    </div>
    <div class="card"><h2>视觉记录（DBCNN）</h2>
      <table><thead><tr><th>记录号</th><th>分数</th><th>判定</th><th>规则</th><th>时间</th></tr></thead>
      <tbody id="visBody"><tr><td colspan="5" class="sub">读取中…</td></tr></tbody></table>
    </div>
  </section>

  <section id="tab-voice">
    <div class="card"><h2>语音交互</h2>
      <div class="hint" id="voHint">录音与识别在电脑执行端完成。</div>
      <div class="actions">
        <button class="act" onclick="cmd('voice.start',{})">🎙 开始录音</button>
        <button class="act ghost" onclick="cmd('voice.stop',{})">⏹ 停止并识别</button>
        <button class="act ghost" onclick="cmd('voice.query_last',{})">🔎 查询上次数据</button>
        <button class="act ghost" onclick="loadVoice()">🔄 刷新</button>
      </div>
      <div class="hint" id="voOut">尚未操作</div>
    </div>
    <div class="card"><h2>语音任务记录</h2>
      <table><thead><tr><th>请求号</th><th>状态</th><th>识别文本</th><th>结果</th><th>时间</th></tr></thead>
      <tbody id="voBody"><tr><td colspan="5" class="sub">读取中…</td></tr></tbody></table>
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
    <div class="card"><h2>交互能力（W12 / W14 / W15）</h2>
      <h3>① 提醒偏好</h3>
      <div class="actions">
        <button class="act ghost" onclick="cmd('prefs.action',{action:'confirm'})">✅ 确认</button>
        <button class="act ghost" onclick="cmd('prefs.action',{action:'correct'})">✏️ 纠正</button>
        <button class="act ghost" onclick="cmd('prefs.action',{action:'ignore'})">🙈 忽略</button>
        <button class="act ghost" onclick="cmd('prefs.action',{action:'snooze'})">⏰ 稍后</button>
        <button class="act ghost" onclick="cmd('prefs.action',{action:'restore_default'})">↩️ 恢复默认</button>
      </div>
      <div class="hint" id="hubPref">—</div>
      <h3>② 补传队列</h3>
      <div class="actions">
        <button class="act ghost" onclick="cmd('queue.enqueue',{count:2})">➕ 入队 2 条</button>
        <button class="act ghost" onclick="cmd('queue.flush',{online:false})">📴 离线刷新</button>
        <button class="act ghost" onclick="cmd('queue.flush',{online:true})">📶 联网发送</button>
      </div>
      <div class="hint" id="hubQueue">—</div>
      <h3>③ 任务账本</h3>
      <div class="actions">
        <button class="act ghost" onclick="cmd('tasks.submit',{})">➕ 新建任务</button>
        <button class="act ghost" onclick="cmd('tasks.cancel',{})">⛔ 取消</button>
        <button class="act ghost" onclick="cmd('tasks.timeout',{})">⏱ 超时</button>
        <button class="act ghost" onclick="cmd('tasks.complete',{})">✅ 迟到结果</button>
        <button class="act ghost" onclick="cmd('tasks.sweep',{})">🧹 过期清扫</button>
      </div>
      <div class="hint" id="hubTask">—</div>
      <div class="actions"><button class="act" onclick="loadHub()">刷新快照</button></div>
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
        <button class="act" onclick="cmd('help.confirm',{})">✅ 确认回应</button>
        <button class="act ghost" onclick="cmd('help.cancel',{})">⛔ 取消事件</button>
        <button class="act ghost" onclick="loadHelp()">🔄 刷新</button>
      </div>
      <div class="hint" id="hpOut">按开发板 MENU 键触发；30 秒无响应会自动重置。</div>
    </div>
  </section>

  <section id="tab-upload">
    <div class="card"><h2>观测数据</h2>
      <div class="actions">
        <button class="act ghost" onclick="loadList(20)">最近 20 条</button>
        <button class="act ghost" onclick="loadList(100)">最近 100 条</button>
      </div>
      <table style="margin-top:10px"><thead><tr><th>#</th><th>设备</th><th>来源</th><th>记录号</th><th>请求号</th><th>观测</th><th>接收</th></tr></thead>
      <tbody id="listBody"><tr><td colspan="7" class="sub">点击上方按钮加载</td></tr></tbody></table>
      <div class="hint">设备上传：<span class="mono">POST api/observations</span>（需本组 Basic 认证）。</div>
    </div>
  </section>
</main>

<script>
var TABS=[['overview','总览'],['live','实时数据'],['camera','图像与视觉'],['voice','语音'],['multi','多源观测'],['weeks','18 周'],['hub','交互能力'],['help','实体求助'],['upload','观测数据']];
function $(id){return document.getElementById(id);}
function txt(id,v){var e=$(id);if(e)e.textContent=v;}
function esc(s){return String(s==null?'':s).replace(/[&<>"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];});}
function jget(u){return fetch(u,{cache:'no-store'}).then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();});}
function jpost(u,b){return fetch(u,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})}).then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();});}
function hint(id,msg,cls){var e=$(id);if(!e)return;e.textContent=msg;e.className='hint'+(cls?' '+cls:'');}
function ago(sec){if(sec==null)return '—';var d=Math.max(0,Math.round(Date.now()/1000-sec));if(d<60)return d+' 秒前';if(d<3600)return Math.floor(d/60)+' 分钟前';return Math.floor(d/3600)+' 小时前';}

(function(){
  var nav=$('nav');
  TABS.forEach(function(t,i){
    var b=document.createElement('button');
    b.textContent=t[1];
    if(i===0)b.className='on';
    b.onclick=function(){
      TABS.forEach(function(x){var s=$('tab-'+x[0]);if(s)s.className='';});
      Array.prototype.forEach.call(nav.children,function(c){c.className='';});
      b.className='on';$('tab-'+t[0]).className='on';
      var f=LOADERS[t[0]];if(f)f();
    };
    nav.appendChild(b);
  });
})();

/* ---------- command queue ---------- */
function cmd(kind,args){
  var outId={'camera.capture':'camOut','vision.analyze_latest':'camOut',
             'voice.start':'voOut','voice.stop':'voOut','voice.query_last':'voOut',
             'help.confirm':'hpOut','help.cancel':'hpOut'}[kind]||null;
  if(outId)hint(outId,'已下发指令 '+kind+' …正在等待电脑执行端处理','warn');
  jpost('api/commands',{kind:kind,args:args||{}}).then(function(d){
    poll(d.cmd_id,kind,outId);
  }).catch(function(e){
    if(outId)hint(outId,'下发失败：'+e.message,'err');
  });
}
function poll(cmdId,kind,outId){
  var tries=0;
  var t=setInterval(function(){
    tries++;
    jget('api/commands/'+encodeURIComponent(cmdId)).then(function(d){
      var c=d.command||{};
      if(c.status==='done'||c.status==='failed'){
        clearInterval(t);
        var res=c.result||'{}';
        var msg=kind+' → '+c.status+'\n'+res;
        if(outId)hint(outId,msg,c.status==='done'?'ok':'err');
        if(kind.indexOf('tasks.')===0||kind.indexOf('prefs.')===0||kind.indexOf('queue.')===0)loadHub();
        if(kind.indexOf('voice.')===0)loadVoice();
        if(kind.indexOf('camera')===0||kind.indexOf('vision')===0)loadVision();
      }else if(tries>40){
        clearInterval(t);
        if(outId)hint(outId,'超时：电脑执行端可能未运行（vps_reporter）','warn');
      }
    }).catch(function(){});
  },1000);
}

/* ---------- loaders ---------- */
function loadOverview(){
  jget('api/health').then(function(d){
    txt('ovHealth','正常 · '+d.version);
    txt('ovCount',d.observations_total); txt('ovVision',d.vision_total);
    txt('ovVoice',d.voice_total); txt('ovCmds',d.pending_commands);
    var hub=$('dotHub'); if(hub)hub.className='up';
  }).catch(function(){txt('ovHealth','异常');var hub=$('dotHub');if(hub)hub.className='down';});
  jget('api/device/status').then(function(d){
    var rows=d.status||[];
    var pc=rows.filter(function(r){return r.device_id==='pc-worker';})[0];
    var dev=rows.filter(function(r){return r.device_id!=='pc-worker';})[0];
    var pcd=$('dotPC'),dvd=$('dotDev');
    if(pcd)pcd.className=pc?'up':'down';
    if(dvd)dvd.className=dev?'up':'down';
    txt('ovPC',pc?('在线 · '+ago(pc.created_at)):'未上报（执行端未运行）');
    txt('ovDev',dev?('在线 · '+ago(dev.created_at)):'未上报');
  }).catch(function(){});
  jget('api/observations?limit=10').then(function(d){
    var rows=d.observations||[],b=$('ovObs');
    if(!rows.length){b.innerHTML='<tr><td colspan="7" class="sub">暂无数据：等待设备上传</td></tr>';return;}
    var h='';rows.forEach(function(o){
      h+='<tr><td>'+esc(o.id)+'</td><td>'+esc(o.device_id)+'</td><td>'+esc(o.source)+'</td>';
      h+='<td class="mono">'+esc(o.record_id||'—')+'</td><td>'+esc(o.observed_ms||'—')+'</td>';
      h+='<td>'+esc(o.received_ms||'—')+'</td><td class="mono">'+esc(String(o.payload||'').slice(0,100))+'</td></tr>';
    });b.innerHTML=h;
  }).catch(function(){});
}

function loadLive(){
  jget('api/device/status').then(function(d){
    var rows=(d.status||[]).filter(function(r){return r.device_id!=='pc-worker';});
    // 优先选带加速度的行（设备心跳与电脑辅助行都可能存在）
    var dev=null;
    for(var i=0;i<rows.length;i++){
      var q={}; try{q=JSON.parse(rows[i].payload||'{}');}catch(e){}
      if(q.accel_x!=null){dev=rows[i];break;}
    }
    if(!dev)dev=rows[0];
    if(!dev){hint('liveHint','开发板尚未上报状态','warn');return;}
    var p={}; try{p=JSON.parse(dev.payload||'{}');}catch(e){}
    txt('liveDev',dev.device_id);
    txt('liveAccel',(p.accel_x!=null)?(p.accel_x+' / '+p.accel_y+' / '+p.accel_z):'—');
    txt('liveBtn',p.button||'—');
    txt('liveUp',(p.uptime_ms!=null)?(Math.round(p.uptime_ms/1000)+' s'):'—');
    txt('liveAge',ago(dev.created_at));
    hint('liveHint','数据来源：开发板 → VPS；延迟取决于上报周期。','');
  }).catch(function(){hint('liveHint','VPS 读取失败','err');});
}

function loadVision(){
  jget('api/vision/records?limit=20').then(function(d){
    var rows=d.records||[],b=$('visBody');
    if(!rows.length){b.innerHTML='<tr><td colspan="5" class="sub">暂无视觉记录（点上方“分析最新照片”）</td></tr>';return;}
    var h='';rows.forEach(function(r){
      h+='<tr><td class="mono">'+esc(r.record_id)+'</td>';
      h+='<td>'+(r.score==null?'—':Number(r.score).toFixed(4))+'</td>';
      h+='<td>'+esc(r.decision||'—')+'</td><td>'+esc(r.rule||'—')+'</td>';
      h+='<td class="sub">'+esc(new Date((r.created_at||0)*1000).toLocaleString())+'</td></tr>';
    });b.innerHTML=h;
  }).catch(function(){});
}

function loadVoice(){
  jget('api/voice/tasks?limit=20').then(function(d){
    var rows=d.tasks||[],b=$('voBody');
    if(!rows.length){b.innerHTML='<tr><td colspan="5" class="sub">暂无语音任务</td></tr>';return;}
    var h='';rows.forEach(function(t){
      h+='<tr><td class="mono">'+esc(t.request_id)+'</td><td>'+esc(t.state||'—')+'</td>';
      h+='<td>'+esc((t.asr_text||'').slice(0,40))+'</td>';
      h+='<td class="mono">'+esc((t.message||'').slice(0,80))+'</td>';
      h+='<td class="sub">'+esc(new Date((t.created_at||0)*1000).toLocaleString())+'</td></tr>';
    });b.innerHTML=h;
  }).catch(function(){});
}

function loadMulti(){
  jget('api/meta/multi').then(function(d){
    var v=d.value||{};
    txt('muPos',v.position_available?'可用':'不可用');
    txt('muStale',(v.stale_after_ms?Math.round(v.stale_after_ms/1000)+' s':'—'));
    txt('muRule',v.rule_version||'—');
    var g=$('muGrid'),h='';
    Object.keys(v.sources||{}).forEach(function(k){
      var s=v.sources[k];
      h+='<div class="card" style="margin:0"><div><b>'+esc(k)+'</b> <span class="pill '+(s.status==='success'?'ok':(s.status==='failed'?'err':'warn'))+'">'+esc(s.status)+'</span></div>';
      h+='<div class="sub">来源 '+(s.source_kind||'—')+' · 年龄 '+(s.data_age_ms==null?'—':s.data_age_ms+' ms')+'</div>';
      h+='<div class="sub">观测 '+(s.observed_at_ms==null?'—':s.observed_at_ms)+' · 接收 '+(s.received_at_ms==null?'—':s.received_at_ms)+'</div></div>';
    });g.innerHTML=h||'<div class="sub">暂无来源数据</div>';
    hint('muHint',v.position_reason||'','');
  }).catch(function(){hint('muHint','电脑执行端尚未上报多源快照','warn');});
}

function loadWeeks(){
  jget('api/meta/weeks').then(function(d){
    var v=d.value||{},b=$('wkBody'),h='';
    (v.weeks||[]).forEach(function(w){
      h+='<tr><td>W'+(w.week<10?'0':'')+w.week+'</td><td>'+esc(w.title)+'</td>';
      h+='<td>'+esc(w.dev)+'</td><td>'+esc(w.test)+'</td><td>'+esc(w.human)+'</td><td>'+esc(w.git)+'</td>';
      h+='<td class="sub">'+esc(w.note||'')+'</td></tr>';
    });b.innerHTML=h||'<tr><td colspan="7" class="sub">尚无快照</td></tr>';
    txt('wkNote',v.caveat||'');
  }).catch(function(){$('wkBody').innerHTML='<tr><td colspan="7" class="sub">电脑执行端尚未上报 18 周快照</td></tr>';});
}

function loadHub(){
  jget('api/meta/hub').then(function(d){
    var v=d.value||{};
    txt('hubPref',v.prefs||'—'); txt('hubQueue',v.queue||'—'); txt('hubTask',v.tasks||'—');
  }).catch(function(){txt('hubPref','执行端尚未上报');});
}

function loadHelp(){
  jget('api/device/status').then(function(d){
    var rows=d.status||[];
    var helpRow=rows.filter(function(r){return /-help$/.test(r.device_id||'');})[0];
    var dev=helpRow||rows.filter(function(r){return r.device_id!=='pc-worker';})[0];
    var p={}; try{p=JSON.parse((dev||{}).payload||'{}');}catch(e){}
    var hp=p.help||{};
    txt('hpId',hp.help_id||'—'); txt('hpState',hp.status||'—');
    txt('hpBtn',hp.trigger_button||'—'); txt('hpRemote',hp.remote_confirmed?'是':'否');
  }).catch(function(){});
}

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

var LOADERS={overview:loadOverview,live:loadLive,camera:loadVision,voice:loadVoice,
             multi:loadMulti,weeks:loadWeeks,hub:loadHub,help:loadHelp,upload:function(){loadList(20);}};

loadOverview(); loadVision(); loadVoice();
setInterval(function(){ if($('tab-overview').className==='on')loadOverview(); },15000);
</script></body></html>"""