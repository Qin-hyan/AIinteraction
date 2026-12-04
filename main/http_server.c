/**
 * @file http_server.c
 * @brief HTTP Server - Web Dashboard + REST API
 * Week 1: Basic dashboard + sensor API
 * Week 2: Remote collect + request_id + task status
 */
#include "http_server.h"
#include "esp_http_server.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"
#include "cJSON.h"
#include <string.h>
#include <stdio.h>
#include <stdlib.h>
static const char *TAG = "HTTP";
#ifndef CONFIG_PC_LAUNCHER_URL
#define CONFIG_PC_LAUNCHER_URL "http://127.0.0.1:8079"
#endif
static httpd_handle_t s_server = NULL;
static sensor_ctx_t  s_ctx = {0};
static const char *collect_status_name(collect_status_t s) {
 switch(s){case COLLECT_IDLE:return "idle";case COLLECT_SUBMITTED:return "submitted";case COLLECT_RECEIVED:return "received";case COLLECT_COMPLETED:return "completed";case COLLECT_FAILED:return "failed";case COLLECT_TIMEOUT:return "timeout";default:return "unknown";}
}
const char *capture_task_status_name(capture_task_status_t s) {
 switch(s){case CAPTURE_TASK_IDLE:return "idle";case CAPTURE_TASK_CAPTURING:return "capturing";case CAPTURE_TASK_OK:return "ok";case CAPTURE_TASK_UNUSABLE:return "unusable";case CAPTURE_TASK_FAILED:return "failed";default:return "unknown";}
}
/* ================================================================
 * Week 2: JSON 组装工具（观测 / 请求记录）
 * ================================================================ */

/** @brief 统一 JSON 响应 */
static esp_err_t send_json(httpd_req_t *req, cJSON *root)
{
    char *js = cJSON_PrintUnformatted(root);
    cJSON_Delete(root);
    if (!js) return ESP_FAIL;
    httpd_resp_set_type(req, "application/json");
    httpd_resp_send(req, js, strlen(js));
    cJSON_free(js);
    return ESP_OK;
}

/**
 * @brief 已存观测字段写入目标 JSON（字段保持平铺，便于前端复用）
 * @param[in] now_ms 当前相对时间，用于计算 data_age_ms
 */
static void obs_fill(cJSON *j, const observation_t *o, int64_t now_ms)
{
    if (!o || !o->valid) {
        cJSON_AddBoolToObject(j, "valid", false);
        cJSON_AddStringToObject(j, "source", OBS_SOURCE_NONE);
        cJSON_AddNumberToObject(j, "data_age_ms", -1);
        return;
    }
    cJSON_AddBoolToObject(j, "valid", true);
    cJSON_AddStringToObject(j, "record_id", o->record_id);
    cJSON_AddStringToObject(j, "request_id", o->request_id);
    cJSON_AddStringToObject(j, "source", o->source);
    cJSON_AddNumberToObject(j, "seq", o->seq);
    cJSON_AddNumberToObject(j, "accel_x", o->accel_x);
    cJSON_AddNumberToObject(j, "accel_y", o->accel_y);
    cJSON_AddNumberToObject(j, "accel_z", o->accel_z);
    cJSON_AddStringToObject(j, "button", o->button);
    cJSON_AddNumberToObject(j, "observed_ms", (double)o->observed_ms);
    cJSON_AddNumberToObject(j, "received_ms", (double)o->received_ms);
    cJSON_AddNumberToObject(j, "data_age_ms", (double)(now_ms - o->observed_ms));
    cJSON_AddStringToObject(j, "time_quality", "relative"); /* 板端无可靠墙钟 */
}

/** @brief 已存观测 → 嵌套在 "observation" 字段下 */
static void obs_to_json(cJSON *parent, const observation_t *o, int64_t now_ms)
{
    obs_fill(cJSON_AddObjectToObject(parent, "observation"), o, now_ms);
}

/** @brief 单条请求记录 → 追加到 JSON 数组 */
static void record_to_json(cJSON *arr, const collect_record_t *r)
{
    cJSON *j = cJSON_CreateObject();
    cJSON_AddStringToObject(j, "request_id", r->request_id);
    cJSON_AddStringToObject(j, "status", r->status);
    cJSON_AddBoolToObject(j, "has_observation", r->has_observation);
    cJSON_AddStringToObject(j, "source", r->source);
    cJSON_AddNumberToObject(j, "seq", r->seq);
    cJSON_AddNumberToObject(j, "accel_x", r->accel_x);
    cJSON_AddNumberToObject(j, "accel_y", r->accel_y);
    cJSON_AddNumberToObject(j, "accel_z", r->accel_z);
    cJSON_AddStringToObject(j, "button", r->button);
    cJSON_AddNumberToObject(j, "submitted_ms", r->submitted_ms);
    cJSON_AddNumberToObject(j, "received_ms", r->received_ms);
    cJSON_AddNumberToObject(j, "completed_ms", r->completed_ms);
    cJSON_AddNumberToObject(j, "elapsed_ms", r->elapsed_ms);
    cJSON_AddItemToArray(arr, j);
}

/** @brief 按请求号查找设备端记录（找到返回 1） */
static int find_record(const collect_task_t *t, const char *rid,
                       collect_record_t *out)
{
    for (int k = 0; k < t->record_count; k++) {
        int idx = (t->record_head - 1 - k + COLLECT_RECORD_MAX * 2)
                  % COLLECT_RECORD_MAX;
        if (strcmp(t->records[idx].request_id, rid) == 0) {
            if (out) *out = t->records[idx];
            return 1;
        }
    }
    return 0;
}

/** @brief 由请求记录还原观测视图（用于历史请求查询） */
static void record_to_obs(const collect_record_t *r, observation_t *o)
{
    memset(o, 0, sizeof(*o));
    if (!r->has_observation) return;
    o->valid = true;
    snprintf(o->record_id, sizeof(o->record_id), "obs-%05d", r->seq);
    snprintf(o->request_id, sizeof(o->request_id), "%s", r->request_id);
    snprintf(o->source, sizeof(o->source), "%s", r->source);
    o->seq = r->seq;
    o->accel_x = r->accel_x;
    o->accel_y = r->accel_y;
    o->accel_z = r->accel_z;
    snprintf(o->button, sizeof(o->button), "%s", r->button);
    o->observed_ms = r->completed_ms;  /* 观测时间与结果时间同一时钟 */
    o->received_ms = r->completed_ms;
}

/* === Week 2 INDEX_HTML (CSS only) === */
static const char INDEX_HTML[] =
"<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"UTF-8\">"
"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
"<title>ESP32-S3-EYE Sensor Dashboard</title>"
"<style>"
"*{margin:0;padding:0;box-sizing:border-box}"
"body{font-family:'Segoe UI',sans-serif;background:#0d1117;color:#c9d1d9;"
"min-height:100vh;max-width:1200px;margin:0 auto;padding:24px 32px 48px;scroll-behavior:smooth}"
"h1{color:#58a6ff;margin-bottom:8px;font-size:1.6em}"
".sub{color:#8b949e;font-size:.85em;margin-bottom:24px}"
".topnav{display:flex;align-items:center;flex-wrap:nowrap;overflow-x:auto;background:#0d1117;border-bottom:1px solid #21262d;padding:0 32px;height:50px;margin:-24px -32px 24px;position:sticky;top:0;z-index:10;scrollbar-width:thin}"
".topnav .brand{display:flex;flex-direction:column;justify-content:center;line-height:1.15;color:#f0f6fc;font-weight:700;font-size:1em;margin-right:28px;white-space:nowrap;flex:0 0 auto}"
".topnav .brand-sub{color:#8b949e;font-size:.68em;font-weight:400;letter-spacing:.02em}"
".topnav a{color:#8b949e;text-decoration:none;padding:14px 18px;font-size:.88em;border-bottom:2px solid transparent;white-space:nowrap;flex:0 0 auto}"
".topnav a:hover{color:#c9d1d9}"
".topnav a.act{color:#58a6ff;border-bottom-color:#58a6ff;font-weight:600}"
".topnav a:focus-visible{outline:2px solid #58a6ff;outline-offset:-3px}"
".nav-dot{width:8px;height:8px;border-radius:50%;background:#484f58;display:inline-block;flex:0 0 auto}"
".nav-dot.ok{background:#3fb950}.nav-dot.warn{background:#d29922}.nav-dot.err{background:#f85149}"
".card{scroll-margin-top:66px}"
".card{background:#161b22;border:1px solid #30363d;border-radius:10px;padding:0;margin:0 0 22px;width:100%;overflow:hidden}"
".card h2{color:#f0f6fc;font-size:1em;font-weight:600;margin:0;padding:15px 24px;border-bottom:1px solid #21262d;display:flex;justify-content:space-between;align-items:center}"
".panel-badge{font-size:.73em;padding:4px 12px;border-radius:12px;background:#1a2332;color:#a5d6ff;border:1px solid #1f6feb;font-weight:400}"
".steps{display:none;align-items:center;justify-content:center;margin-top:16px;padding:12px 16px;background:#0d1117;border-radius:8px;border:1px solid #21262d}"
".steps.show{display:flex}"
".step{padding:5px 14px;border-radius:6px;font-size:.8em;font-weight:600;color:#30363d}"
".step.a{color:#58a6ff;background:#1a2332}.step.d{color:#7ee787;background:#12261e}.step.f{color:#f85149;background:#2d1216}"
".step-arrow{color:#21262d;margin:0 4px;font-size:.85em}"
".row{display:flex;justify-content:space-between;align-items:center;"
"padding:8px 0;border-bottom:1px solid #21262d}"
".row:last-child{border-bottom:none}"
".label{color:#8b949e;font-size:.9em}"
".value{font-size:1.3em;font-weight:bold;font-family:monospace}"
".value.x{color:#f78166}.value.y{color:#7ee787}.value.z{color:#a5d6ff}"
".btn-active{background:#238636;color:#fff;padding:4px 12px;border-radius:4px}"
".btn-none{color:#8b949e;font-style:italic}"
".status-bar{display:flex;align-items:center;gap:8px;font-size:.8em;color:#8b949e;"
"margin-top:16px;flex-wrap:wrap}"
".dot{width:8px;height:8px;border-radius:50%;background:#3fb950;animation:pulse 1s infinite}"
".dot.paused{background:#d29922;animation:none}"
"@keyframes pulse{0%,100%{opacity:1}50%{opacity:.3}}"
".error{color:#f85149;text-align:center;padding:24px}"
".collect-btn{display:block;width:100%;padding:14px 20px;margin:12px 0;"
"border:none;border-radius:6px;font-size:1.05em;font-weight:bold;cursor:pointer;"
"transition:background .2s}"
".collect-btn.ready{background:#238636;color:#fff}"
".collect-btn.ready:hover{background:#2ea043}"
".collect-btn.busy{background:#30363d;color:#8b949e;cursor:not-allowed}"
".task-status{display:inline-flex;align-items:center;gap:6px;padding:6px 14px;"
"border-radius:20px;font-size:.85em;font-weight:600;margin:4px 0}"
".task-status.submitted{background:#1a2332;color:#a5d6ff;border:1px solid #1f6feb}"
".task-status.received{background:#1a2332;color:#d2a8ff;border:1px solid #8256d0}"
".task-status.completed{background:#12261e;color:#7ee787;border:1px solid #238636}"
".task-status.failed{background:#2d1216;color:#f85149;border:1px solid #da3633}"
".task-status.timeout{background:#2d1c12;color:#d29922;border:1px solid #9e6a03}"
".task-spinner{width:14px;height:14px;border:2px solid #30363d;"
"border-top:2px solid #58a6ff;border-radius:50%;animation:spin .8s linear infinite}"
"@keyframes spin{to{transform:rotate(360deg)}}"
".rid{font-family:monospace;font-size:.75em;color:#484f58}"
".collect-result{margin-top:16px;padding:16px;background:#0d1117;"
"border:1px solid #30363d;border-radius:8px;display:none}"
".collect-result.show{display:block}"
".collect-result h3{color:#f0f6fc;font-size:.95em;margin-bottom:12px}"
".toggle-row{display:flex;align-items:center;justify-content:space-between;padding:10px 0}"
".toggle{position:relative;display:inline-block;width:44px;height:24px}"
".toggle input{opacity:0;width:0;height:0}"
".toggle-slider{position:absolute;cursor:pointer;top:0;left:0;right:0;bottom:0;"
"background:#30363d;border-radius:24px;transition:.3s}"
".toggle-slider:before{position:absolute;content:'';height:18px;width:18px;"
"left:3px;bottom:3px;background:#8b949e;border-radius:50%;transition:.3s}"
".toggle input:checked+.toggle-slider{background:#238636}"
".toggle input:checked+.toggle-slider:before{transform:translateX(20px);background:#fff}"
/* === Week 2 新增样式：对比区 / 记录表 / 信息条 === */
".card-body{padding:20px 24px}"
".infostrip{display:flex;flex-wrap:wrap;gap:10px;margin-bottom:18px}"
".info-item{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:9px 14px;font-size:.78em;color:#8b949e}"
".info-item b{color:#c9d1d9;font-weight:600;font-family:monospace}"
".actions{display:flex;gap:12px;flex-wrap:wrap}"
".act-btn{flex:1;min-width:250px;padding:14px 18px;border-radius:8px;border:1px solid transparent;font-size:.92em;font-weight:600;cursor:pointer;transition:.2s}"
".act-btn.ghost{background:#161b22;border-color:#30363d;color:#c9d1d9}"
".act-btn.ghost:hover{border-color:#58a6ff;color:#58a6ff}"
".act-btn.primary{background:#238636;color:#fff}"
".act-btn.primary:hover{background:#2ea043}"
".act-btn.busy{background:#30363d;color:#8b949e;cursor:not-allowed;border-color:transparent}"
".hint{color:#8b949e;font-size:.78em;line-height:1.75;margin-top:12px}"
".hint.warn{color:#d29922}.hint.ok{color:#7ee787}.hint.err{color:#f85149}"
".cmp{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-top:18px}"
"@media(max-width:820px){.cmp{grid-template-columns:1fr}"
"body{padding:16px 14px 40px}"
".topnav{padding:0 14px;margin:-16px -14px 16px}"
".topnav .brand{margin-right:14px}"
".topnav a{padding:14px 12px;font-size:.82em}"
".card-body{padding:16px}"
".info-item{font-size:.74em}"
".act-btn{min-width:0;font-size:.88em}}"
".cmp-col{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:14px 16px}"
".cmp-col h4{font-size:.82em;color:#8b949e;font-weight:600;margin-bottom:10px;display:flex;justify-content:space-between;align-items:center;gap:8px}"
".cmp-col.new{border-color:#238636}"
".kv{display:flex;justify-content:space-between;gap:10px;font-size:.78em;padding:5px 0;border-bottom:1px dashed #21262d}"
".kv:last-child{border-bottom:none}"
".kv span:first-child{color:#8b949e;white-space:nowrap}"
".kv span:last-child{font-family:monospace;color:#c9d1d9;text-align:right;word-break:break-all}"
".badge{font-size:.72em;padding:3px 10px;border-radius:10px;font-weight:600;white-space:nowrap}"
".badge.ok{background:#12261e;color:#7ee787;border:1px solid #238636}"
".badge.stale{background:#2d1c12;color:#d29922;border:1px solid #9e6a03}"
".badge.none{background:#21262d;color:#8b949e;border:1px solid #30363d}"
"table.log{width:100%;border-collapse:collapse;font-size:.76em}"
"table.log th{text-align:left;color:#8b949e;font-weight:600;padding:8px 10px;border-bottom:1px solid #30363d;white-space:nowrap}"
"table.log td{padding:8px 10px;border-bottom:1px solid #161b22;font-family:monospace;color:#c9d1d9;vertical-align:top}"
"table.log tr:last-child td{border-bottom:none}"
"table.log td.mut{color:#8b949e}"
".pill{font-size:.72em;padding:2px 9px;border-radius:10px;font-weight:600;white-space:nowrap}"
".pill.completed{background:#12261e;color:#7ee787}"
".pill.failed{background:#2d1216;color:#f85149}"
".pill.timeout{background:#2d1c12;color:#d29922}"
".pill.pending{background:#1a2332;color:#a5d6ff}"
".pill.none{background:#21262d;color:#8b949e}"
".table-wrap{overflow-x:auto}"
".gal-grid{display:grid;grid-template-columns:repeat(3,1fr);gap:14px;margin-top:16px}"
".gal-card{background:#0d1117;border:1px solid #21262d;border-radius:8px;overflow:hidden;transition:border-color .2s}"
".gal-card:hover{border-color:#58a6ff}"
".gal-card img{width:100%;height:160px;object-fit:cover;display:block;background:#010409}"
".gal-card .gal-meta{padding:10px 12px;font-size:.72em}"
".gal-card .gal-meta div{margin-bottom:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}"
".gal-card .gal-meta .fn{color:#c9d1d9;font-weight:600;font-size:.78em}"
".gal-card .gal-meta .kv{color:#8b949e}"
".gal-empty{grid-column:1/-1;text-align:center;color:#8b949e;padding:40px;font-size:.9em}"
"@media(max-width:820px){.gal-grid{grid-template-columns:repeat(2,1fr)}}"
"@media(max-width:500px){.gal-grid{grid-template-columns:1fr}}"
".gal-slider{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;gap:14px;margin-top:12px;scroll-behavior:smooth;-webkit-overflow-scrolling:touch;padding-bottom:6px}"
".gal-slider::-webkit-scrollbar{height:6px}.gal-slider::-webkit-scrollbar-thumb{background:#30363d;border-radius:3px}"
".gal-slide{flex:0 0 100%;scroll-snap-align:center;min-width:100%}"
".gal-slide .gal-card img{width:100%;height:auto;max-height:none;object-fit:contain;background:#010409}"
".gal-nav{display:flex;align-items:center;gap:10px;margin-top:12px;flex-wrap:wrap}"
".gal-nav .gal-count{color:#8b949e;font-size:.8em;margin-left:auto;font-variant-numeric:tabular-nums}"
".voice-row{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin:12px 0}"
".voice-btn{display:inline-block;padding:12px 28px;border:none;border-radius:8px;font-size:1em;font-weight:bold;cursor:pointer;transition:background .2s;color:#fff}"
".voice-btn.start{background:#238636}.voice-btn.start:hover{background:#2ea043}"
".voice-btn.stop{background:#da3633}.voice-btn.stop:hover{background:#f85149}"
".voice-btn:disabled{opacity:.45;cursor:not-allowed}"
".voice-btn.cancel{background:#d29922}.voice-btn.cancel:hover{background:#e3b341}"
".voice-task{font-size:.85em;color:#8b949e;margin:8px 0;min-height:1.4em}"
".voice-badge{font-size:.78em;padding:4px 14px;border-radius:12px;font-weight:600}"
".voice-badge.idle{background:#21262d;color:#8b949e}"
".voice-badge.recording{background:#2d1216;color:#f85149;animation:pulse 1.2s infinite}"
".voice-badge.running{background:#1a2332;color:#a5d6ff;animation:pulse 1.2s infinite}"
".voice-badge.success{background:#12261e;color:#7ee787}"
".voice-badge.failed{background:#2d1216;color:#f85149}"
".voice-asr{background:#0d1117;border:1px solid #21262d;border-radius:6px;padding:10px 14px;margin-top:10px;min-height:38px;font-size:.85em;color:#c9d1d9;white-space:pre-wrap;word-break:break-all}"
".voice-meta{font-size:.72em;color:#8b949e;margin-top:6px}"
/* === Week 7 图像采集任务四态标签 === */
".cap-task-status{display:inline-flex;align-items:center;gap:6px;padding:5px 12px;border-radius:14px;font-size:.82em;font-weight:600;margin-left:10px;white-space:nowrap}"
".cap-task-status.idle{background:#21262d;color:#8b949e;border:1px solid #30363d}"
".cap-task-status.capturing{background:#1a2332;color:#a5d6ff;border:1px solid #1f6feb;animation:pulse 1s infinite}"
".cap-task-status.ok{background:#12261e;color:#7ee787;border:1px solid #238636}"
".cap-task-status.unusable{background:#2d1c12;color:#d29922;border:1px solid #9e6a03}"
".cap-task-status.failed{background:#2d1216;color:#f85149;border:1px solid #da3633}"
/* === Week 8 视觉反馈面板：中文状态与可折叠详细信息 === */
".vision-details{margin-top:12px;padding-top:8px;border-top:1px dashed #21262d}"
".vision-details summary{cursor:pointer;color:#58a6ff;font-size:.78em}"
".vision-details summary:hover{color:#79c0ff}"
".vision-details[open] summary{margin-bottom:6px}"
".vision-details .kv{font-size:.74em}"
/* === PC 服务启动器：运行环境面板 === */
".svc-grid{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:14px}"
".svc-item{background:#0d1117;border:1px solid #21262d;border-radius:8px;padding:12px 14px}"
".svc-item h4{font-size:.82em;color:#c9d1d9;margin-bottom:6px;display:flex;align-items:center;gap:8px}"
".svc-item .svc-st{font-size:.78em;font-family:monospace;color:#8b949e;word-break:break-all}"
".svc-item .svc-detail{font-size:.72em;color:#8b949e;margin-top:6px;line-height:1.6}"
".svc-item.ok{border-color:#238636}.svc-item.warn{border-color:#9e6a03}"
".svc-item.err{border-color:#da3633}"
"@media(max-width:720px){.svc-grid{grid-template-columns:1fr}}"
"</style><meta http-equiv=\"Cache-Control\" content=\"no-cache,no-store,must-revalidate\"><meta http-equiv=\"Pragma\" content=\"no-cache\"><meta http-equiv=\"Expires\" content=\"0\"></head><body>"
"<div id=\"toast\" style=\"position:fixed;top:60px;left:50%;transform:translateX(-50%);background:#1a2332;color:#a5d6ff;padding:10px 24px;border-radius:8px;font-size:.88em;z-index:99;opacity:0;transition:opacity .3s;pointer-events:none;border:1px solid #1f6feb\"></div>"
"<nav class=\"topnav\" id=\"topnav\"><span class=\"brand\">ESP32-S3-EYE<span class=\"brand-sub\">AI 交互原型 · Week 09</span></span>"
"<a class=\"act\" href=\"#service-hub\">⚙️ 运行环境</a>"
"<a href=\"#obs-console\">🌐 多源观测</a>"
"<a href=\"#weeks-overview\">📊 18 周总览</a>"
"<a href=\"#hub-panel\">🧪 交互能力</a>"
"<a href=\"#help-panel\">🆘 实体求助</a>"
"<a href=\"#collect-console\">📡 控制中心</a><a href=\"#live-monitor\">📐 实时数据</a>"
"<a href=\"#camera-console\">📷 图像采集</a><a href=\"#auto-cap-panel\">⏱ 自动抓拍</a><a href=\"#gallery-panel\">🖼 照片画廊</a><a href=\"#voice-panel\">🎙 语音</a>"
"<a href=\"#vision-panel\">🔍 视觉反馈</a><a href=\"#evidence-log\">📋 报文监视</a></nav>"
"<div class=\"card\" id=\"service-hub\"><h2>⚙️ 运行环境与 PC 服务<span class=\"panel-badge\" id=\"pcHubBadge\">打开页面自动检查</span></h2><div class=\"card-body\">"
"<div class=\"infostrip\">"
"<div class=\"info-item\">本机启动器 <b id=\"pcLauncherState\">检查中…</b></div>"
"<div class=\"info-item\">语音服务 <b id=\"pcVoiceState\">—</b></div>"
"<div class=\"info-item\">视觉反馈服务 <b id=\"pcVisionState\">—</b></div>"
"<div class=\"info-item\">启动方式 <b>页面自动 ensure</b></div></div>"
"<div class=\"hint\" id=\"pcHubHint\">页面加载后会请求本机启动器（默认 127.0.0.1:8079），由它幂等启动语音与视觉服务；已经运行的服务不会被重复启动，也不会被强行杀掉。</div>"
"<div class=\"actions\" style=\"margin-top:12px\">"
"<button class=\"act-btn ghost\" id=\"pcEnsureBtn\" onclick=\"pcEnsureServices(true)\">🔄 启动/检查服务</button>"
"<button class=\"act-btn ghost\" onclick=\"pcOpenLauncher()\">⚙️ 打开启动器控制台</button></div>"
"<div class=\"svc-grid\" id=\"pcSvcGrid\"></div>"
"<div class=\"hint\" id=\"pcHubNote\"></div>"
"</div></div>"
"<div class=\"card\" id=\"obs-console\"><h2>🌐 多源观测与当前状态<span class=\"panel-badge\" id=\"obsBadge\">本地 8095</span></h2><div class=\"card-body\">"
"<div class=\"hint\">数据年龄按<b>观测时间</b>计算，与接收时间分开；<b>本地已保存不等于远端已接收</b>。本机没有真实定位源，位置一律显示不可用；回放/合成数据不会让位置变成可用。</div>"
"<div class=\"infostrip\">"
"<div class=\"info-item\">位置 <b id=\"obsPos\">—</b></div>"
"<div class=\"info-item\">陈旧阈值 <b id=\"obsStale\">—</b></div>"
"<div class=\"info-item\">规则版本 <b id=\"obsRule\">—</b></div></div>"
"<div class=\"actions\" style=\"margin-top:12px\">"
"<button class=\"act-btn ghost\" onclick=\"obsRefresh()\">🔄 刷新观测状态</button>"
"<button class=\"act-btn ghost\" onclick=\"obsOpenPage()\">🌐 打开多源状态页</button></div>"
"<div class=\"svc-grid\" id=\"obsGrid\" style=\"margin-top:12px\"></div>"
"<div class=\"hint\" id=\"obsNote\"></div>"
"</div></div>"
"<div class=\"card\" id=\"weeks-overview\"><h2>📊 18 周总览<span class=\"panel-badge\" id=\"weeksBadge\">本地 8095</span></h2><div class=\"card-body\">"
"<div class=\"hint\">全部 18 周的研发 / 自动化测试 / 人工验收 / Git 四个维度。"
"<b>测试为历史记录，人工验收多数未完成</b>；课程结论为 PARTIALLY_ACCEPTED。</div>"
"<div class=\"actions\" style=\"margin-top:10px\">"
"<button class=\"act-btn ghost\" onclick=\"weeksRefresh()\">🔄 刷新总览</button></div>"
"<table class=\"log\" style=\"margin-top:10px;width:100%\"><thead><tr>"
"<th>周</th><th>主题</th><th>研发</th><th>测试</th><th>人工</th><th>Git</th><th>备注</th>"
"</tr></thead><tbody id=\"weeksBody\"><tr><td colspan=\"7\" class=\"mut\">读取中…</td></tr></tbody></table>"
"<div class=\"hint\" id=\"weeksNote\"></div>"
"</div></div>"
"<div class=\"card\" id=\"hub-panel\"><h2>🧪 交互能力<span class=\"panel-badge\" id=\"hubBadge\">本地 8095</span></h2><div class=\"card-body\">"
"<div class=\"hint\">显式规则与显式偏好，<b>不做在线学习</b>；每次操作都会回显「前 → 后」。</div>"
"<div style=\"margin-top:14px\"><b>① 提醒偏好（W12）</b>"
"<div class=\"actions\" style=\"margin-top:8px\">"
"<button class=\"act-btn ghost\" onclick=\"hubPref('confirm')\">✅ 确认</button>"
"<button class=\"act-btn ghost\" onclick=\"hubPref('correct')\">✏️ 纠正</button>"
"<button class=\"act-btn ghost\" onclick=\"hubPref('ignore')\">🙈 忽略</button>"
"<button class=\"act-btn ghost\" onclick=\"hubPref('snooze')\">⏰ 稍后</button>"
"<button class=\"act-btn ghost\" onclick=\"hubPref('restore_default')\">↩️ 恢复默认</button>"
"<button class=\"act-btn ghost\" onclick=\"hubPrefCheck()\">🔍 模拟判定</button></div>"
"<div class=\"hint\" id=\"hubPrefOut\">尚未操作</div></div>"
"<div style=\"margin-top:14px\"><b>② 补传队列（W14）</b>"
"<div class=\"actions\" style=\"margin-top:8px\">"
"<button class=\"act-btn ghost\" onclick=\"hubQueue('enq')\">➕ 入队 2 条</button>"
"<button class=\"act-btn ghost\" onclick=\"hubQueue('off')\">📴 离线刷新（不得标已接收）</button>"
"<button class=\"act-btn ghost\" onclick=\"hubQueue('on')\">📶 联网发送</button></div>"
"<div class=\"hint\" id=\"hubQueueOut\">尚未操作</div></div>"
"<div style=\"margin-top:14px\"><b>③ 任务账本（W15）</b>"
"<div class=\"actions\" style=\"margin-top:8px\">"
"<button class=\"act-btn ghost\" onclick=\"hubTask('submit')\">➕ 新建任务</button>"
"<button class=\"act-btn ghost\" onclick=\"hubTask('cancel')\">⛔ 取消</button>"
"<button class=\"act-btn ghost\" onclick=\"hubTask('timeout')\">⏱ 超时</button>"
"<button class=\"act-btn ghost\" onclick=\"hubTask('complete')\">✅ 迟到结果</button>"
"<button class=\"act-btn ghost\" onclick=\"hubTask('sweep')\">🧹 过期清扫</button></div>"
"<div class=\"hint\" id=\"hubTaskOut\">尚未操作</div></div>"
"</div></div>"
"<div class=\"card\" id=\"help-panel\"><h2>🆘 实体求助事件<span class=\"panel-badge\" id=\"helpBadge\">轮询中</span></h2><div class=\"card-body\">""<div class=\"hint\">按开发板 <b>MENU</b> 键触发。事件 30 秒无响应会自动重置为 idle（W03 既有行为）。</div>""<div class=\"infostrip\" style=\"margin-top:10px\">""<div class=\"info-item\">事件号 <b id=\"helpId\">—</b></div>""<div class=\"info-item\">状态 <b id=\"helpState\">—</b></div>""<div class=\"info-item\">触发按键 <b id=\"helpBtn\">—</b></div>""<div class=\"info-item\">触发时刻 <b id=\"helpTs\">—</b></div>""<div class=\"info-item\">远端确认 <b id=\"helpRemote\">—</b></div></div>""<div class=\"actions\" style=\"margin-top:12px\">""<button class=\"act-btn ghost\" onclick=\"helpRefresh()\">🔄 刷新求助状态</button>""<button class=\"act-btn primary\" onclick=\"helpAct('confirm')\">✅ 确认回应</button>""<button class=\"act-btn ghost\" onclick=\"helpAct('cancel')\">⛔ 取消事件</button></div>""<div class=\"hint\" id=\"helpNote\"></div>""</div></div>"
"<div class=\"card\" id=\"collect-console\"><h2>📡 远程采集控制台<span class=\"panel-badge\" id=\"taskBadge\">手动指令 v2.0</span></h2><div class=\"card-body\">"
"<div class=\"infostrip\">"
"<div class=\"info-item\">目标设备 <b id=\"infoDev\">—</b></div>"
"<div class=\"info-item\">传感源 <b id=\"infoSrc\">—</b></div>"
"<div class=\"info-item\">完成条件 <b>收到与本请求号关联的新观测</b></div>"
"<div class=\"info-item\">超时窗口 <b id=\"infoTimeout\">—</b></div>"
"<div class=\"info-item\">手动请求编号 <b id=\"infoTaskSeq\">第 0 次</b></div></div>"
"<div class=\"actions\">"
"<button class=\"act-btn ghost\" id=\"refreshBtn\" onclick=\"refreshStored()\">🔄 刷新已存数据（只读板上已保存观测）</button>"
"<button class=\"act-btn ghost\" id=\"exportBtn\" onclick=\"exportCSV()\">📥 导出 CSV</button>"
"<button class=\"act-btn primary\" id=\"collectBtn\" onclick=\"triggerCollect()\">⚡ 采集一次最新数据（下发指令）</button></div>"
"<div class=\"hint\" id=\"actionHint\">两个动作的区别：<b>刷新已存数据</b>只读取板上已保存的观测，不触发采集，观测序号 seq 与采集时间都不会变；"
"<b>采集一次最新数据</b>会创建 request_id 并让开发板真正读一次传感器，返回与本请求号关联的新观测。</div>"
"<div id=\"taskInfo\" style=\"display:none\"><div class=\"steps show\" id=\"cmdProgress\">"
"<span class=\"step\" id=\"st1\">已提交·已受理</span><span class=\"step-arrow\">→</span>"
"<span class=\"step\" id=\"st2\">设备已接收</span><span class=\"step-arrow\">→</span>"
"<span class=\"step\" id=\"st3\">完成·新观测</span></div>"
"<div class=\"kv\"><span>Request ID</span><span id=\"reqId\">—</span></div>"
"<div class=\"kv\"><span>任务状态</span><span><span id=\"taskStatus\" class=\"pill pending\">—</span></span></div>"
"<div class=\"kv\"><span>受理 / 设备回执 / 结果（相对时间）</span><span id=\"taskTimes\">—</span></div></div>"
"<div class=\"hint\" id=\"statusNote\"></div>"
"<div class=\"cmp\">"
"<div class=\"cmp-col\" id=\"colStored\"><h4>🗄 已存观测（刷新已存数据得到）<span class=\"badge none\" id=\"storedBadge\">无数据</span></h4>"
"<div class=\"kv\"><span>观测标识 / 序号</span><span id=\"sRecId\">—</span></div>"
"<div class=\"kv\"><span>来源</span><span id=\"sSource\">—</span></div>"
"<div class=\"kv\"><span>关联请求号</span><span id=\"sReqId\">—</span></div>"
"<div class=\"kv\"><span>采集时间（相对）</span><span id=\"sObsTime\">—</span></div>"
"<div class=\"kv\"><span>数据年龄</span><span id=\"sAge\">—</span></div>"
"<div class=\"kv\"><span>X / Y / Z (mg)</span><span id=\"sAcc\">—</span></div>"
"<div class=\"kv\"><span>按键</span><span id=\"sBtn\">—</span></div></div>"
"<div class=\"cmp-col new\" id=\"colNew\"><h4>⚡ 本次新观测（须与本请求号关联）<span class=\"badge none\" id=\"newBadge\">等待下发</span></h4>"
"<div class=\"kv\"><span>观测标识 / 序号</span><span id=\"nRecId\">—</span></div>"
"<div class=\"kv\"><span>来源</span><span id=\"nSource\">—</span></div>"
"<div class=\"kv\"><span>关联请求号</span><span id=\"nReqId\">—</span></div>"
"<div class=\"kv\"><span>采集时间（相对）</span><span id=\"nObsTime\">—</span></div>"
"<div class=\"kv\"><span>受理 → 结果耗时</span><span id=\"nElapsed\">—</span></div>"
"<div class=\"kv\"><span>X / Y / Z (mg)</span><span id=\"nAcc\">—</span></div>"
"<div class=\"kv\"><span>按键</span><span id=\"nBtn\">—</span></div></div>"
"</div>"
"<div class=\"hint ok\">证明方式：观测序号 seq 每完成一次真实采集 +1，且新观测的关联请求号必须等于本次 request_id；刷新已存数据不会改变 seq 与采集时间，因此可以区分“页面重显旧值”与“开发板真的做了新采集”。时间均为板端相对时间（时间质量 relative），设备无可靠墙钟，页面不显示伪造的绝对时间。</div>"
"</div></div>"
"<div class=\"card\" id=\"live-monitor\"><h2>📐 实时传感器监控<span class=\"panel-badge\" id=\"liveBadge\">● 页面直读</span></h2><div class=\"card-body\">"
"<div class=\"row\"><span class=\"label\">X Axis</span><span class=\"value x\" id=\"accX\">--</span></div>"
"<div class=\"row\"><span class=\"label\">Y Axis</span><span class=\"value y\" id=\"accY\">--</span></div>"
"<div class=\"row\"><span class=\"label\">Z Axis</span><span class=\"value z\" id=\"accZ\">--</span></div>"
"<div class=\"row\"><span class=\"label\">Button</span><span id=\"btnState\"><span class=\"btn-none\">No press</span></span></div>"
"<div class=\"kv\"><span>页面直读次数（不产生观测）</span><span id=\"directCount\">—</span></div>"
"<div class=\"toggle-row\"><span class=\"label\">🔄 周期上报（板端每 1s 采样并保存观测 + 页面 500ms 刷新）</span>"
"<label class=\"toggle\"><input type=\"checkbox\" id=\"autoToggle\" checked "
"onchange=\"toggleAuto(this.checked)\"><span class=\"toggle-slider\"></span></label></div>"
"<div class=\"hint\" id=\"liveHint\">周期上报开启中：板上已存观测每 1s 更新一次。</div></div></div>"
"<div class=\"status-bar\"><span class=\"dot\" id=\"liveDot\"></span>"
"<span>Live &middot; <span id=\"ts\">--</span></span></div>"
"<div class=\"error\" id=\"error\" style=\"display:none\"></div>"
"<div class=\"card\" id=\"camera-console\"><h2>📷 相机远程抓拍控制台<span class=\"panel-badge\" id=\"camBadge\">OV2640</span><span class=\"cap-task-status idle\" id=\"capTaskStatus\">空闲</span></h2><div class=\"card-body\">"
"<div class=\"infostrip\">"
"<div class=\"info-item\">目标设备 <b id=\"infoCamDev\">—</b></div>"
"<div class=\"info-item\">摄像头 <b>OV2640 / SVGA</b></div>"
"<div class=\"info-item\">超时窗口 <b>5 s</b></div></div>"
"<div class=\"actions\" style=\"margin-top:14px\">"
"<button class=\"act-btn cam\" id=\"btnCamCapture\" onclick=\"doCameraCapture()\" style=\"min-width:200px\">📸 立即发送抓拍指令</button></div>"
"<div id=\"camStatus\" style=\"margin-top:12px\">"
"<div class=\"hint ok\">就绪：点击按钮通过现有任务链路下发抓拍指令</div></div>"
"<div id=\"capUnusableReason\" style=\"display:none;margin-top:10px;padding:10px 14px;background:#2d1c12;border:1px solid #9e6a03;border-radius:8px;color:#d29922;font-size:.85em\"></div>"
"<div class=\"kv\" style=\"margin-top:8px\"><span>上次请求号</span><span id=\"lastCapReq\">—</span></div>"
"<div class=\"kv\"><span>抓拍计数</span><span id=\"camCapCount\">0</span></div>"
"</div></div>"
"<div class=\"card\" id=\"auto-cap-panel\"><h2>⏱ 定时自动抓拍控制台<span class=\"panel-badge\" id=\"autoBadge\">已停用</span></h2><div class=\"card-body\">"
"<div class=\"infostrip\">"
"<div class=\"info-item\">抓拍周期 <b id=\"autoInterval\">10 s</b></div>"
"<div class=\"info-item\">批次上限 <b id=\"autoLimit\">100</b></div>"
"<div class=\"info-item\">已拍 <b id=\"autoCount\">0</b></div></div>"
"<div class=\"actions\" style=\"margin-top:14px\">"
"<button class=\"act-btn cam\" id=\"btnAutoEnable\" onclick=\"setAutoCapture(true)\" disabled style=\"min-width:120px;opacity:.5\">▶ 启用定时抓拍</button>"
"<button class=\"act-btn ghost\" id=\"btnAutoDisable\" onclick=\"setAutoCapture(false)\" disabled style=\"min-width:120px;opacity:.5\">⏸ 停用</button>"
"<span style=\"margin-left:10px;color:#8b949e;font-size:.85em\">按课程要求已禁用：只在请求后取图</span></div>"
"<div id=\"autoCapNote\" class=\"hint\" style=\"margin-top:10px\">定时自动抓拍已按课程要求禁用，仅保留按需抓拍（/api/camera/capture）。</div>"
"</div></div>"
"<div class=\"card\" id=\"gallery-panel\"><h2>🖼 照片画廊与完整性检验<span class=\"panel-badge\" id=\"galBadge\">0 张</span></h2><div class=\"card-body\">"
"<div class=\"actions\"><button class=\"act-btn ghost\" onclick=\"loadGallery()\" style=\"min-width:160px\">🔄 刷新画廊</button>"
"<button class=\"act-btn ghost\" onclick=\"clearPhotos()\" style=\"min-width:140px\">🗑 清空图像</button>"
"<span id=\"retainNote\" style=\"margin-left:10px;color:#8b949e;font-size:.85em\">最少保留：上限 3 张，超限自动覆盖</span></div>"
"<div class=\"gal-nav\"><button class=\"act-btn ghost\" onclick=\"galGo('galGrid',-1)\">← 上一张</button><button class=\"act-btn ghost\" onclick=\"galGo('galGrid',1)\">下一张 →</button><span class=\"gal-count\" id=\"galCount\">0 / 0</span></div>"
"<div class=\"gal-slider\" id=\"galGrid\"><div class=\"gal-empty\">暂无照片：先点击\"📸 立即发送抓拍指令\"拍摄一张。</div></div>"
"</div></div>"
"<div class=\"card\" id=\"voice-panel\"><h2>🎙 语音交互<span class=\"panel-badge\" id=\"voiceBadge\">浏览器端</span></h2><div class=\"card-body\">"
"<div class=\"infostrip\">"
"<div class=\"info-item\">本地服务 <b id=\"voiceSvc\">检查中…</b></div>"
"<div class=\"info-item\">ASR 模型 <b id=\"voiceAsrModel\">—</b></div>"
"<div class=\"info-item\">音频配置 <b id=\"voiceAudioCfg\">—</b></div></div>"
"<div class=\"voice-row\"><button class=\"act-btn ghost\" id=\"voiceHealthBtn\" onclick=\"voiceHealth()\" style=\"min-width:150px\">🩺 检查服务</button>"
"<button class=\"voice-btn start\" id=\"voiceBtn\" onclick=\"voiceToggle()\">开始录音</button>"
"<button class=\"voice-btn cancel\" id=\"voiceCancelBtn\" onclick=\"voiceCancel()\" style=\"display:none\">取消任务</button>"
"<span class=\"voice-badge idle\" id=\"voiceState\">空闲</span></div>"
"<div class=\"voice-task\" id=\"voiceTask\"></div>"
"<div class=\"voice-meta\" id=\"voiceMeta\">准备就绪 — 点击按钮开始或停止录音</div>"
"<div class=\"voice-asr\" id=\"voiceAsr\">（尚未识别语音）</div>"
"</div></div>"
"<div class=\"card\" id=\"vision-panel\"><h2>🔍 视觉反馈<span class=\"panel-badge\" id=\"visionBadge\">本地 DBCNN</span></h2><div class=\"card-body\">"
"<div class=\"infostrip\">"
"<div class=\"info-item\">本地服务 <b id=\"visionSvc\">检查中…</b></div>"
"<div class=\"info-item\">模型版本 <b id=\"visionModel\">—</b></div>"
"<div class=\"info-item\">判定 <b id=\"visionDecision\">—</b></div></div>"
"<div class=\"hint warn\" id=\"visionUncalibrated\">⚠️ 质量分数不代表准确率或正确概率；阈值未校准，不能自动判定图片是否可用。当前判定为「待人工确认（未校准）」，请以人工反馈为准。</div>"
"<div class=\"actions\" style=\"margin-top:12px\">"
"<button class=\"act-btn ghost\" onclick=\"visionHealth()\">🩺 检查服务</button>"
"<button class=\"act-btn ghost\" onclick=\"loadVisionGallery()\">🔄 刷新照片</button>"
"<button class=\"act-btn cam\" onclick=\"visionRecapture()\">📸 重新采集</button>"
"<label class=\"act-btn ghost\" style=\"cursor:pointer\">📁 本地图片<input type=\"file\" id=\"visionFile\" accept=\"image/jpeg\" onchange=\"analyzeLocalFile()\" style=\"display:none\"></label>"
"</div>"
"<div id=\"visionStatus\" class=\"hint\"></div>"
"<div class=\"cmp\">"
"<div class=\"cmp-col\">"
"<h4>🖼 待分析照片 <span class=\"badge none\" id=\"visionGalBadge\">0 张</span></h4>"
"<div id=\"visionShot\" style=\"display:none;background:#000;border:1px solid #21262d;border-radius:8px;text-align:center;margin-bottom:10px\"><img id=\"visionImg\" alt=\"\" style=\"max-width:100%;max-height:240px;display:block;margin:0 auto\"></div>"
"<div class=\"gal-nav\"><button class=\"act-btn ghost\" onclick=\"galGo('visionGal',-1)\">← 上一张</button><button class=\"act-btn ghost\" onclick=\"galGo('visionGal',1)\">下一张 →</button><span class=\"gal-count\" id=\"visionGalCount\">0 / 0</span></div>"
"<div class=\"gal-slider\" id=\"visionGal\"><div class=\"gal-empty\">暂无照片：点击「📸 重新采集」拍摄一张。</div></div>"
"</div>"
"<div class=\"cmp-col\">"
"<h4>图像质量分析结果</h4>"
"<div class=\"kv\"><span>质量分数</span><span id=\"visionScore\">—</span></div>"
"<div class=\"hint\">相对可用性原值，主区域保留四位小数；完整原始分数见「查看详细信息」。阈值未校准时不能自动判定图片是否可用。</div>"
"<div class=\"kv\"><span>判定状态</span><span id=\"visionDecision2\">—</span></div>"
"<div class=\"kv\"><span>Week 07 规则诊断</span><span id=\"visionRules\">—</span></div>"
"<details class=\"vision-details\"><summary>查看详细信息</summary>"
"<div class=\"kv\"><span>完整原始分数</span><span id=\"visionScoreRaw\">—</span></div>"
"<div class=\"kv\"><span>模型版本标识</span><span id=\"visionModelVer\">—</span></div>"
"<div class=\"kv\"><span>图片来源</span><span id=\"visionSource\">—</span></div>"
"<div class=\"kv\"><span>字节数</span><span id=\"visionBytes\">—</span></div>"
"<div class=\"kv\"><span>SHA-256</span><span id=\"visionSha\">—</span></div>"
"<div class=\"kv\"><span>记录 ID</span><span id=\"visionRecordIdDisplay\">—</span></div>"
"</details>"
"</div>"
"</div>"
"<div id=\"visionFeedbackBox\" style=\"display:none;margin-top:14px\">"
"<div class=\"cmp-col new\">"
"<h4>✍️ 人工反馈</h4>"
"<div class=\"voice-row\">"
"<button class=\"act-btn ghost\" id=\"vfV-usable\" onclick=\"setVisionVerdict('usable')\">可用</button>"
"<button class=\"act-btn ghost\" id=\"vfV-unusable\" onclick=\"setVisionVerdict('unusable')\">不可用</button>"
"<button class=\"act-btn ghost\" id=\"vfV-undetermined\" onclick=\"setVisionVerdict('undetermined')\">无法判断</button>"
"</div>"
"<div class=\"voice-row\">"
"<select id=\"visionReason\" style=\"background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:6px;padding:6px 8px\"><option value=\"\">原因（可选）</option><option value=\"score_mismatch\">分数与观察不符</option><option value=\"too_dark\">过暗</option><option value=\"too_bright\">过亮</option><option value=\"blurred\">模糊</option><option value=\"occluded\">遮挡</option><option value=\"wrong_scene\">场景不符</option><option value=\"other\">其他（需说明）</option></select>"
"<input id=\"visionNoteInput\" placeholder=\"说明（选择「其他」时必填）\" style=\"background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:6px;padding:6px 8px;flex:1;min-width:160px\">"
"<button class=\"act-btn primary\" onclick=\"submitVisionFeedback()\">提交反馈</button>"
"</div>"
"<div id=\"visionFeedbackStatus\" class=\"hint\"></div>"
"</div>"
"</div>"
"<div id=\"visionEventBox\" style=\"display:none;margin-top:14px;padding:14px 16px;background:#0d1117;border:1px solid #9e6a03;border-radius:8px\">"
"<h4 style=\"font-size:.86em;color:#d29922;margin-bottom:8px\">⏰ 主动询问 <span class=\"badge none\" id=\"visionEventBadge\">无待处理事件</span></h4>"
"<div class=\"hint warn\" id=\"visionEventMessage\">当前没有待响应的视觉事件。</div>"
"<div class=\"kv\"><span>优先级 / 原因</span><span id=\"visionEventPriority\">—</span></div>"
"<div class=\"kv\"><span>关联记录 / 设备请求号</span><span id=\"visionEventRef\">—</span></div>"
"<div class=\"kv\"><span>来源 / 运行位置</span><span id=\"visionEventSource\">—</span></div>"
"<div class=\"voice-row\" style=\"margin-top:10px\">"
"<button class=\"act-btn ghost\" id=\"veBtn-confirm\" onclick=\"respondVisionEvent('confirm')\">✅ 确认</button>"
"<button class=\"act-btn ghost\" id=\"veBtn-ignore\" onclick=\"respondVisionEvent('ignore')\">🙈 忽略（冷却 10 分钟）</button>"
"<button class=\"act-btn ghost\" id=\"veBtn-snooze\" onclick=\"respondVisionEvent('snooze')\">⏰ 稍后（5 分钟）</button>"
"<button class=\"act-btn ghost\" onclick=\"visionRecapture()\">📸 重新采集</button>"
"</div>"
"<input id=\"visionEventNote\" placeholder=\"可选说明（例如：环境确实太暗）\" style=\"background:#161b22;color:#c9d1d9;border:1px solid #30363d;border-radius:6px;padding:6px 8px;width:100%;margin-top:8px\">"
"<div id=\"visionEventStatus\" class=\"hint\"></div>"
"<div class=\"hint\">运行位置：设备 OV2640 或本地 JPEG → PC 本地 8090 DBCNN 推理 → 浏览器主动询问；不使用云端或 VPS。忽略/稍后按「来源 + 原因」冷却，确认不产生冷却。</div>"
"</div>"
"<div class=\"table-wrap\" style=\"margin-top:14px\"><table class=\"log\"><thead><tr><th>时间</th><th>优先级</th><th>原因</th><th>状态</th><th>记录 / 响应</th></tr></thead><tbody id=\"visionEventHistory\"><tr><td class=\"mut\" colspan=\"5\">暂无视觉事件</td></tr></tbody></table></div>"
"<div class=\"table-wrap\" style=\"margin-top:14px\"><table class=\"log\"><thead><tr><th>时间</th><th>质量分数</th><th>判定</th><th>规则</th><th>人工反馈</th></tr></thead><tbody id=\"visionHistory\"><tr><td class=\"mut\" colspan=\"5\">暂无记录</td></tr></tbody></table></div>"
"</div></div>"
"<div class=\"card\" id=\"evidence-log\"><h2>📋 报文监视 · 请求—回执—观测记录<span class=\"panel-badge\">设备端保留最近 6 条</span></h2><div class=\"card-body\">"
"<div class=\"actions\"><button class=\"act-btn ghost\" style=\"flex:0 0 auto;min-width:190px\" onclick=\"loadRecords()\">🔄 刷新记录</button></div>"
"<div class=\"table-wrap\"><table class=\"log\"><thead><tr>"
"<th>#</th><th>请求号</th><th>状态</th><th>来源</th><th>观测（seq / X,Y,Z mg）</th><th>受理→结果</th><th>记录来源</th></tr></thead>"
"<tbody id=\"recBody\"><tr><td class=\"mut\" colspan=\"7\">暂无记录：先点一次“采集一次最新数据”。</td></tr></tbody></table></div>"
"<div class=\"hint\">设备端记录由开发板保存（请求号、设备回执时间、新观测、耗时）；浏览器端记录用于“设备关机/离线”时页面仍能追踪本次尝试。超时记录明确标注“未收到设备结果”，不把旧值标成本次成功。</div>"
"</div></div>"

"<script>"
"function toast(msg){var t=document.getElementById('toast');t.textContent=msg;t.style.opacity='1';setTimeout(function(){t.style.opacity='0'},2000);}"
"function setActiveNav(href){var links=document.querySelectorAll('.topnav a[href^=\"#\"]');links.forEach(function(a){var on=a.getAttribute('href')===href;a.classList.toggle('act',on);if(on){a.setAttribute('aria-current','page');}else{a.removeAttribute('aria-current');}});}"
"function switchNav(e){setActiveNav(e.getAttribute('href'));}"
"function syncNav(){var links=Array.prototype.slice.call(document.querySelectorAll('.topnav a[href^=\"#\"]'));if(!links.length)return;if(window.innerHeight+window.scrollY>=document.documentElement.scrollHeight-4){setActiveNav(links[links.length-1].getAttribute('href'));return;}var y=window.scrollY+96;var current=links[0].getAttribute('href');for(var i=0;i<links.length;i++){var el=document.querySelector(links[i].getAttribute('href'));if(!el)continue;if(el.getBoundingClientRect().top+window.scrollY<=y)current=links[i].getAttribute('href');}setActiveNav(current);}"
"document.querySelectorAll('.topnav a[href^=\"#\"]').forEach(function(a){a.addEventListener('click',function(e){var href=this.getAttribute('href');var t=document.querySelector(href);if(t){e.preventDefault();switchNav(this);t.scrollIntoView({behavior:'smooth',block:'start'});if(history.replaceState)history.replaceState(null,'',href);}})});"
"window.addEventListener('scroll',syncNav,{passive:true});window.addEventListener('load',syncNav);"
"var autoRefresh=true,autoTimer=null,ageTimer=null,collectPolling=null,currentReqId=null,currentTaskSeq=0;"
"var storedObs=null,storedAt=0,webLog=[],deviceRecs=[],netFail=0,pendingTask=false,snapshotKept=false;"
"var errEl=document.getElementById('error');"
"function $(id){return document.getElementById(id);}"
"function txt(id,v){var e=$(id);if(e)e.textContent=v;}"
"function orDash(x){return (x===undefined||x===null||x==='')?'—':x;}"
"function xyz(x,y,z){return (x==null&&y==null&&z==null)?'—':(orDash(x)+' / '+orDash(y)+' / '+orDash(z));}"
"function p2(n){return (n<10?'0':'')+n;}"
"function fmtRel(ms){if(ms==null||ms<0)return '—';var s=Math.floor(ms/1000);"
"return 'T+'+p2(Math.floor(s/3600))+':'+p2(Math.floor(s%3600/60))+':'+p2(s%60)+'.'+('00'+Math.floor(ms%1000)).slice(-3);}"
"function setNote(msg,cls){var e=$('statusNote');if(e){e.textContent=msg;e.className='hint '+(cls||'');}}"
"function setBadge(id,text,cls){var e=$(id);if(e){e.textContent=text;e.className='badge '+cls;}}"
"function setHint(msg,cls){var e=$('liveHint');if(e){e.textContent=msg;e.className='hint '+(cls||'');}}"
"function step(n,cls){var e=$('st'+n);if(e)e.className='step '+(cls||'');}"
"function persistObs(d){if(!d||!d.valid||(d.source!=='live'&&d.source!=='cadence'))return;try{var raw=localStorage.getItem('__dashObs_v1__');var list=raw?JSON.parse(raw):[];if(!Array.isArray(list))list=[];var key=d.record_id||'s'+d.seq;var found=false;for(var i=0;i<list.length;i++){var k=list[i].record_id||'s'+list[i].seq;if(k===key){list[i]=d;found=true;break;}}if(!found)list.push(d);if(list.length>50)list=list.slice(list.length-50);localStorage.setItem('__dashObs_v1__',JSON.stringify(list));}catch(e){}}"
"function restoreLatest(){try{var raw=localStorage.getItem('__dashObs_v1__');if(!raw)return;var list=JSON.parse(raw);if(!Array.isArray(list))return;list.sort(function(a,b){return((b.received_ms||b.observed_ms||0)-((a.received_ms||a.observed_ms||0)))});for(var i=0;i<list.length;i++){if(list[i].valid===true&&(list[i].source==='live'||list[i].source==='cadence')){storedObs=list[i];storedAt=Date.now();snapshotKept=false;renderStored();return;}}}catch(e){}}"
"function exportCSV(){try{var raw=localStorage.getItem('__dashObs_v1__');if(!raw){setNote('本地无持久化的观测数据，无法导出 CSV。先等待页面从设备获取有效观测。','warn');return;}var list=JSON.parse(raw);if(!Array.isArray(list)){setNote('存储数据格式异常，无法导出。','err');return;}var valid=[];for(var i=0;i<list.length;i++){var x=list[i];if(x&&x.valid===true&&(x.source==='live'||x.source==='cadence'))valid.push(x);}if(!valid.length){setNote('本地无有效观测记录（需 valid=true, source=live/cadence），无法导出 CSV。','warn');return;}valid.sort(function(a,b){return((b.received_ms||b.observed_ms||0)-((a.received_ms||a.observed_ms||0)))});var cols=['record_id','request_id','source','seq','accel_x','accel_y','accel_z','button','observed_ms','received_ms','data_age_ms','time_quality'];function esc(v){if(v===undefined||v===null)return'';var s=String(v);if(s.indexOf(',')>=0||s.indexOf('\"')>=0||s.indexOf('\\n')>=0||s.indexOf('\\r')>=0){return'\"'+s.replace(/\"/g,'\"\"')+'\"';}return s;}var csv=cols.join(',')+'\\r\\n';for(var i=0;i<valid.length;i++){var row=[];for(var j=0;j<cols.length;j++){row.push(esc(valid[i][cols[j]]));}csv+=row.join(',')+'\\r\\n';}var bom=String.fromCharCode(0xFEFF);var blob=new Blob([bom+csv],{type:'text/csv;charset=utf-8;'});var now=new Date();var ds=now.getFullYear()+'-'+('0'+(now.getMonth()+1)).slice(-2)+'-'+('0'+now.getDate()).slice(-2)+'_'+('0'+now.getHours()).slice(-2)+'-'+('0'+now.getMinutes()).slice(-2)+'-'+('0'+now.getSeconds()).slice(-2);var fn='esp32_obs_'+ds+'.csv';var url=URL.createObjectURL(blob);var a=document.createElement('a');a.href=url;a.download=fn;document.body.appendChild(a);a.click();document.body.removeChild(a);URL.revokeObjectURL(url);setNote('成功导出 '+valid.length+' 条有效观测到 CSV：'+fn,'ok');}catch(e){setNote('导出 CSV 失败：'+e.message,'err');}}"
"function fetchLive(){"
"fetch('/api/sensor').then(function(r){"
"if(!r.ok)throw new Error('HTTP '+r.status);return r.json();"
"}).then(function(d){errEl.style.display='none';"
"txt('infoDev',d.device_id||'—');"
"txt('infoSrc',d.sensor_source||'—');"
"txt('infoTimeout',(d.timeout_ms||0)+' ms');"
"txt('infoTaskSeq','第 '+(d.task_seq||0)+' 次');"
"txt('directCount',(d.direct_read_count||0)+' 次');"
"txt('accX',(d.accel_x!=null?d.accel_x+' mg':'--'));"
"txt('accY',(d.accel_y!=null?d.accel_y+' mg':'--'));"
"txt('accZ',(d.accel_z!=null?d.accel_z+' mg':'--'));"
"var bs=$('btnState');"
"if(d.button&&d.button!=='NONE')bs.innerHTML='<span class=\"btn-active\">'+d.button+'</span>';"
"else bs.innerHTML='<span class=\"btn-none\">No press</span>';"
"txt('ts',new Date().toLocaleTimeString());"
"var tg=$('autoToggle');if(tg&&tg.checked!==!!d.auto_refresh)tg.checked=!!d.auto_refresh;"
"}).catch(function(ex){errEl.style.display='block';errEl.textContent='Error: '+ex.message;});}"
"function startAuto(){stopAuto();if(autoRefresh){fetchLive();autoTimer=setInterval(fetchLive,500);}}"
"function stopAuto(){if(autoTimer){clearInterval(autoTimer);autoTimer=null;}}"
"function triggerCollect(){"
"var btn=$('collectBtn');if(btn.disabled)return;"
"btn.disabled=true;btn.className='act-btn busy';btn.textContent='提交中…';"
"setNote('正在创建 request_id 并下发采集指令…','');"
"netFail=0;pendingTask=true;"
"fetch('/api/collect',{method:'POST'}).then(function(r){"
"if(!r.ok)throw new Error('HTTP '+r.status);return r.json();}).then(function(d){"
"currentReqId=d.request_id;currentTaskSeq=d.task_seq||currentTaskSeq;"
"if(d.message==='Task in progress'){toast('已有任务进行中，沿用请求号 '+orDash(currentReqId));}"
"else{toast('已下发请求 '+orDash(d.request_id)+'（第 '+(d.task_seq||0)+' 次手动采集）');}"
"$('taskInfo').style.display='block';"
"txt('reqId',orDash(currentReqId));"
"txt('infoTaskSeq','第 '+(d.task_seq||0)+' 次');"
"resetNewObs();"
"setBadge('newBadge','等待设备回执','none');"
"$('cmdProgress').className='steps show';"
"updateTaskStatus(d.status);btn.textContent='等待设备…';startPolling();"
"}).catch(function(ex){"
"errEl.style.display='block';errEl.textContent='Error: '+ex.message;"
"setNote('下发失败：'+ex.message+'（设备可能已关机或不在同一网络）','err');"
"webLog.unshift({request_id:currentReqId||'(请求未创建)',status:'timeout',source:'none',seq:0,acc:'',elapsed_ms:null,from:'web'});"
"pendingTask=false;loadRecords();resetCollectBtn();}"
");}"
"function updateTaskStatus(st){"
"var el=$('taskStatus');if(!el)return;"
"var label={idle:'空闲',submitted:'已提交·已受理',received:'设备已接收',completed:'完成·新观测',failed:'失败',timeout:'超时·未收到设备结果',unknown:'未找到该请求号'};"
"var cls=(st==='completed')?'completed':(st==='failed')?'failed':(st==='timeout')?'timeout':((st==='submitted'||st==='received')?'pending':'none');"
"el.className='pill '+cls;el.textContent=label[st]||orDash(st);"
"if(st==='submitted'){step(1,'a');}"
"else if(st==='received'){step(1,'d');step(2,'a');}"
"else if(st==='completed'){step(1,'d');step(2,'d');step(3,'d');}"
"else if(st==='failed'||st==='timeout'||st==='unknown'){step(3,'f');}"
"}"
"function startPolling(){"
"if(collectPolling)clearInterval(collectPolling);"
"var attempts=0;netFail=0;"
"collectPolling=setInterval(function(){"
"if(!currentReqId){clearInterval(collectPolling);collectPolling=null;return;}"
"attempts++;"
"fetch('/api/collect/status?request_id='+encodeURIComponent(currentReqId))"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){netFail=0;updateTaskStatus(d.status);"
"txt('taskTimes','受理 '+fmtRel(d.submitted_ms)+' · 设备回执 '+(d.received_ms>=0?fmtRel(d.received_ms):'未回执')+' · 结果 '+(d.completed_ms?fmtRel(d.completed_ms):'—'));"
"if(d.status==='completed'){clearInterval(collectPolling);collectPolling=null;pendingTask=false;"
"renderNewObs(d);loadRecords();resetCollectBtn();}"
"else if(d.status==='failed'||d.status==='timeout'||d.status==='unknown'){"
"clearInterval(collectPolling);collectPolling=null;pendingTask=false;"
"setBadge('newBadge',d.status==='timeout'?'超时·无新观测':'无新观测',d.status==='timeout'?'stale':'none');"
"setNote(d.note||'本次未收到新观测：已存观测保持原采集时间与序号，未改标为本次完成。','warn');"
"loadRecords();resetCollectBtn();}"
"else if(attempts>=30){clearInterval(collectPolling);collectPolling=null;pendingTask=false;"
"updateTaskStatus('timeout');"
"setNote('超过等待窗口仍未收到设备结果；这不等于硬件故障，请检查供电与网络后重试。','warn');"
"loadRecords();resetCollectBtn();}"
"}).catch(function(ex){"
"netFail++;"
"setNote('暂未连接上设备（第 '+netFail+' 次重试）…若设备已关机，页面会等待并进入超时，不会把旧值当作本次结果。','warn');"
"if(netFail>=8||attempts>=30){clearInterval(collectPolling);collectPolling=null;pendingTask=false;"
"updateTaskStatus('timeout');"
"setNote('暂未收到设备结果（连接失败 '+netFail+' 次）。这不代表硬件故障；旧观测保持原采集时间，未被标成本次成功。','warn');"
"webLog.unshift({request_id:orDash(currentReqId),status:'timeout',source:'none',seq:0,acc:'',elapsed_ms:null,from:'web'});"
"loadRecords();resetCollectBtn();}});},500);}"
"function resetNewObs(){txt('nRecId','—');txt('nSource','—');txt('nReqId','—');txt('nObsTime','—');txt('nElapsed','—');txt('nAcc','—');txt('nBtn','—');}"
"function renderNewObs(d){"
"var o=d.observation;"
"if(!o||o.valid!==true){setBadge('newBadge','无新观测','none');setNote(d.note||'本次未带回新观测。','warn');resetNewObs();return;}"
"txt('nRecId',orDash(o.record_id)+' / seq '+orDash(o.seq));"
"txt('nSource',o.source==='live'?'live（手动采集的真实读取）':orDash(o.source));"
"txt('nReqId',orDash(o.request_id)+(o.request_id===currentReqId?' ✓ 与本次请求一致':' ⚠ 与本次请求不一致'));"
"txt('nObsTime',fmtRel(o.observed_ms));"
"txt('nElapsed',(d.elapsed_ms!=null?d.elapsed_ms+' ms':'—'));"
"txt('nAcc',xyz(o.accel_x,o.accel_y,o.accel_z));"
"txt('nBtn',orDash(o.button));"
"setBadge('newBadge','新观测已关联本次请求','ok');persistObs(o);"
"setNote('完成：请求 '+orDash(currentReqId)+' 已收到设备新观测 '+orDash(o.record_id)+'（seq '+orDash(o.seq)+'）。左侧保留采集前快照，点“刷新已存数据”可看到它已更新为本次观测；对比两者的 seq 与采集时间即可确认不是重显旧值。','ok');"
"snapshotKept=true;updateAge();}"
"function resetCollectBtn(){var btn=$('collectBtn');"
"btn.disabled=false;btn.className='act-btn primary';"
"btn.textContent=pendingTask?'等待设备…':'⚡ 采集一次最新数据（下发指令）';}"
"function toggleAuto(on){autoRefresh=on;"
"var dot=$('liveDot');"
"if(on){dot.className='dot';startAuto();setHint('周期上报开启中：板上已存观测每 1s 更新一次。','');}"
"else{dot.className='dot paused';stopAuto();"
"setHint('周期上报已暂停：板端停止周期采样，命令通道保持可用；已存观测保留原采集时间（数据未更新 ≠ 硬件故障）。','warn');}"
"fetch('/api/auto_refresh?on='+(on?'1':'0'),{method:'POST'}).catch(function(){});}"
"function refreshStored(){"
"fetch('/api/observation/last').then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){storedObs=d;storedAt=Date.now();snapshotKept=false;renderStored();persistObs(d);})"
".catch(function(ex){setNote('读取已存数据失败：'+ex.message,'err');});}"
"function renderStored(){"
"var d=storedObs;if(!d)return;"
"if(!d.valid){setBadge('storedBadge','无数据','none');"
"txt('sRecId','—');txt('sSource','—');txt('sReqId','—');txt('sObsTime','—');txt('sAcc','—');txt('sBtn','—');txt('sAge','—');return;}"
"txt('sRecId',orDash(d.record_id)+' / seq '+orDash(d.seq));"
"txt('sSource',d.source==='cadence'?'cadence（周期上报的真实读取）':(d.source==='live'?'live（手动采集的真实读取）':orDash(d.source)));"
"txt('sReqId',orDash(d.request_id));"
"txt('sObsTime',fmtRel(d.observed_ms));"
"txt('sAcc',xyz(d.accel_x,d.accel_y,d.accel_z));"
"txt('sBtn',orDash(d.button));"
"updateAge();}"
"function updateAge(){"
"var d=storedObs;if(!d||!d.valid)return;"
"var age=(d.data_age_ms||0)+(Date.now()-storedAt);"
"var stale=age>(d.fresh_window_ms||3000);"
"txt('sAge',(age/1000).toFixed(1)+' s'+(snapshotKept?'（采集前快照，点“刷新已存数据”更新）':(stale?'（数据未更新，保留旧采集时间）':'')));"
"setBadge('storedBadge',snapshotKept?'采集前快照':(stale?'未更新 · 保旧采集时间':'新鲜'),snapshotKept?'none':(stale?'stale':'ok'));}"
"function loadRecords(){"
"fetch('/api/collect/history').then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){deviceRecs=d.records||[];renderRecords();})"
".catch(function(){});}"
"function renderRecords(){"
"var rows=webLog.slice();var i;"
"for(i=0;i<deviceRecs.length;i++){var r=deviceRecs[i];"
"rows.push({request_id:orDash(r.request_id),status:r.status,source:orDash(r.source),seq:r.seq,"
"acc:(r.has_observation&&r.accel_x!=null&&r.accel_y!=null&&r.accel_z!=null)?(r.accel_x+'/'+r.accel_y+'/'+r.accel_z):'',elapsed_ms:r.elapsed_ms,"
"submitted_ms:r.submitted_ms,received_ms:r.received_ms,completed_ms:r.completed_ms,from:'device'});}"
"var body=$('recBody');if(!body)return;"
"if(!rows.length){body.innerHTML='<tr><td class=\"mut\" colspan=\"7\">暂无记录：先点一次“采集一次最新数据”。</td></tr>';return;}"
"var html='';"
"for(i=0;i<Math.min(rows.length,12);i++){var x=rows[i];"
"var st=x.status;"
"var cls=st==='completed'?'completed':(st==='failed'?'failed':(st==='timeout'?'timeout':'none'));"
"var label=st==='completed'?'完成':(st==='failed'?'失败':(st==='timeout'?'超时·未收到设备结果':'—'));"
"var tstr=(x.from==='device')?(fmtRel(x.submitted_ms)+' → '+(x.received_ms>=0?('回执 '+fmtRel(x.received_ms)+' → '):'')+fmtRel(x.completed_ms)):'—';"
"html+='<tr><td>'+(i+1)+'</td><td>'+orDash(x.request_id)+'</td>';"
"html+='<td><span class=\"pill '+cls+'\">'+label+'</span></td>';"
"html+='<td>'+orDash(x.source)+((x.seq)?(' / seq '+x.seq):'')+'</td>';"
"html+='<td>'+(x.acc||'—')+'</td>';"
"html+='<td>'+tstr+((x.elapsed_ms!=null)?(' ('+x.elapsed_ms+' ms)'):'')+'</td>';"
"html+='<td>'+(x.from==='device'?'设备端（板端记录）':'浏览器端（页面追踪）')+'</td></tr>';}"
"body.innerHTML=html;}"
"function tick(){"
"if(!snapshotKept&&!pendingTask){refreshStored();}else{updateAge();}}"
"/* ==== Camera Capture JS ==== */"
"function updateCapTaskStatus(st,reason){"
"var el=$('capTaskStatus'),reasonEl=$('capUnusableReason');if(!el)return;"
"var labels={idle:'空闲',capturing:'采集中',ok:'采集成功',unusable:'画面不可用',failed:'采集失败'};"
"el.textContent=labels[st]||orDash(st);el.className='cap-task-status '+(st||'idle');"
"if(st==='unusable'&&reason){reasonEl.style.display='';reasonEl.textContent='具体原因：'+reason;}"
"else if(st==='failed'&&reason){reasonEl.style.display='';reasonEl.textContent='失败：'+reason;reasonEl.style.background='#2d1216';reasonEl.style.borderColor='#da3633';reasonEl.style.color='#f85149';}"
"else{reasonEl.style.display='none';reasonEl.textContent='';}}"
"function doCameraCapture(){"
"var btn=$('btnCamCapture');btn.disabled=true;btn.textContent='⏳ 采集中...';"
"updateCapTaskStatus('capturing');"
"$('camStatus').innerHTML='<div class=\"hint\">下发抓拍指令...</div>';"
"fetch('/api/camera/capture',{method:'POST'}).then(function(r){return r.json();})"
".then(function(d){if(!d||!d.request_id)throw new Error('No request_id');"
"txt('lastCapReq',d.request_id);"
"updateCapTaskStatus(d.cap_task_status||'capturing');"
"$('camStatus').innerHTML='<div class=\"hint warn\">请求号: '+d.request_id+' (等待回执)</div>';"
"pollCamStatus(d.request_id,Date.now());})"
".catch(function(e){updateCapTaskStatus('failed',e.message);"
"$('camStatus').innerHTML='<div class=\"hint err\">抓拍失败: '+e.message+'</div>';"
"$('btnCamCapture').disabled=false;$('btnCamCapture').textContent='📸 立即发送抓拍指令';});}"
"function pollCamStatus(reqId,startTime){var dl=startTime+8000;var timer=null;"
"function chk(){if(Date.now()>dl){if(timer)clearTimeout(timer);$('camStatus').innerHTML='<div class=\"hint err\">超时：未收到设备抓拍结果</div>';"
"updateCapTaskStatus('failed','等待设备结果超时');"
"$('btnCamCapture').disabled=false;$('btnCamCapture').textContent='📸 立即发送抓拍指令';loadGallery();return;}"
"fetch('/api/camera/status').then(function(r){return r.json();}).then(function(st){"
"var cst=st.cap_task_status||'idle';updateCapTaskStatus(cst,(cst==='unusable'?st.last_img_status:null));"
"if(cst==='ok'||cst==='unusable'||cst==='failed'){"
"var note=(cst==='ok')?'✓ 抓拍完成':(cst==='unusable')?'画面不可用（'+st.last_img_status+'）':'采集失败';"
"$('camStatus').innerHTML='<div class=\"hint '+(cst==='ok'?'ok':(cst==='unusable'?'warn':'err'))+'\">'+note+'</div>';"
"$('btnCamCapture').disabled=false;$('btnCamCapture').textContent='📸 立即发送抓拍指令';"
"txt('camCapCount',st.total);loadGallery();refreshAutoCapStatus();return;}"
"timer=setTimeout(chk,500);}).catch(function(){timer=setTimeout(chk,500);});}"
"timer=setTimeout(chk,300);}"
"function loadGallery(){"
"fetch('/api/camera/gallery').then(function(r){return r.json();})"
".then(function(d){var g=$('galGrid'),b=$('galBadge');b.textContent=(d.retained||0)+' 张';"
"$('retainNote').textContent='最少保留：上限 '+(d.retain_limit||0)+' 张，当前保留 '+(d.retained||0)+' 张，累计释放 '+(d.evicted||0)+' 张';"
"if(!d.photos||!d.photos.length){g.innerHTML='<div class=\"gal-empty\">暂无照片：先点击抓拍指令拍摄一张。</div>';return;}"
"var h='';for(var i=0;i<d.photos.length;i++){var p=d.photos[i];"
"var statusLabel=p.usable?'可用':(p.img_status==='invalid'?'失败':p.img_status);"
"h+='<div class=\"gal-slide\"><div class=\"gal-card\"><img src=\"/api/camera/photo?index='+p.index+'&_t='+Date.now()+'\" alt=\"'+p.file_name+'\" onerror=\"this.hidden=true\">';"
"h+='<div class=\"gal-meta\"><div class=\"fn\">'+p.file_name+'</div>';"
"h+='<div class=\"kv\">请求号: '+orDash(p.request_id)+'</div>';"
"h+='<div class=\"kv\">尺寸: '+p.width+'x'+p.height+' | '+(p.size_bytes/1024).toFixed(1)+' KB</div>';"
"h+='<div class=\"kv\">时间: '+(p.captured_ms?(p.captured_ms/1000).toFixed(1)+'s':'—')+' | 来源: '+(p.source==='manual'?'手动':(p.source==='auto'?'自动':'—'))+'</div>';"
"h+='<div class=\"kv\">状态: '+statusLabel+' | luma='+(p.mean_luma!=null?p.mean_luma.toFixed(1):'—')+' c='+(p.contrast!=null?p.contrast.toFixed(1):'—')+' d='+(p.detail!=null?p.detail.toFixed(1):'—')+'</div></div></div></div>';}"
"g.innerHTML=h;GAL_STATE['galGrid']=0;g.scrollLeft=0;galBind('galGrid');galCount('galGrid');}).catch(function(e){$('galGrid').innerHTML='<div class=\"gal-empty\">画廊加载失败</div>';});}"
"function setAutoCapture(on){return;}"
"function clearPhotos(){if(!confirm('清空本机已保存的图像？此操作不可恢复。'))return;"
"fetch('/api/camera/clear',{method:'POST'}).then(function(r){return r.json();})"
".then(function(d){toast('已清除 '+(d.cleared||0)+' 张图像');loadGallery();})"
".catch(function(){toast('清除失败');});}"
"function refreshAutoCapStatus(){fetch('/api/auto_capture').then(function(r){return r.json();}).then(function(d){"
"txt('autoInterval',(d.interval_s||10)+' s');txt('autoLimit',d.batch_limit||100);txt('autoCount',d.batch_count||0);"
"$('autoCapNote').textContent='定时自动抓拍已按课程要求禁用，仅保留按需抓拍（/api/camera/capture）。';}).catch(function(){});}"
"var VOICE_URL=\"__VOICE_BROWSER_URL__\";var voicePolling=null;var voiceBusy=false;var voiceTaskGen=0;var voiceCancelBusy=false;"
"function voiceHealth(){"
"var btn=$('voiceHealthBtn');"
"if(!VOICE_URL||VOICE_URL.indexOf('__')===0){txt('voiceSvc','未配置');txt('voiceAsrModel','—');txt('voiceAudioCfg','—');txt('voiceMeta','未配置语音服务地址（CONFIG_VOICE_PC_URL 为空）。');return;}"
"if(btn){btn.disabled=true;btn.textContent='检查中…';}"
"fetch(VOICE_URL+'/api/voice/health')"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){var a=d.asr||{},au=d.audio||{};txt('voiceSvc','已连接');txt('voiceAsrModel',(a.model||'—')+' / '+(a.language||'—'));txt('voiceAudioCfg',(au.samplerate||'—')+' Hz · '+(au.channels||'—')+' ch');var p=d.pipeline||{};txt('voiceMeta','语音服务已连接；任务链路 '+(p.nl_to_task?'NL→JSON 已接入':'NL→JSON 缺失')+'；TTS '+(p.tts?'已实现':'未实现'));})"
".catch(function(e){txt('voiceSvc','未连接');txt('voiceAsrModel','—');txt('voiceAudioCfg','—');txt('voiceMeta','无法连接语音服务：'+e.message+'。请确认启动器已启动（scripts/start_services.cmd）。');})"
".then(function(){if(btn){btn.disabled=false;btn.textContent='🩺 检查服务';}});}"
"function voiceToggle(){"
"if(voiceBusy||!VOICE_URL||VOICE_URL.indexOf('__')===0)return;"
"var btn=$('voiceBtn');var isRec=$('voiceState').classList.contains('recording');"
"voiceBusy=true;btn.disabled=true;btn.textContent=isRec?'停止中…':'启动中…';"
"fetch(VOICE_URL+'/api/voice/'+(isRec?'stop':'start'),{method:'POST'})"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){voiceRefresh();})"
".catch(function(e){$('voiceMeta').textContent='请求失败：'+e.message;voiceBusy=false;voiceRefresh();});}"
"function voiceCancel(){"
"if(voiceCancelBusy||!VOICE_URL||VOICE_URL.indexOf('__')===0)return;"
"var cb=$('voiceCancelBtn');voiceCancelBusy=true;cb.disabled=true;cb.textContent='取消中…';"
"fetch(VOICE_URL+'/api/voice/cancel',{method:'POST'})"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){"
"if(d.ok){toast('任务已取消');voiceTaskGen=0;}"
"else{toast('取消失败: '+(d.error||'未知'));}"
"voiceRefresh();})"
".catch(function(e){"
"var code=e.message||'';"
"if(code.indexOf('409')>=0){toast('无活跃任务可取消');}"
"else{toast('取消请求失败: '+e.message);}"
"voiceCancelBusy=false;voiceRefresh();});}"
"function voiceRefresh(){"
"if(!VOICE_URL||VOICE_URL.indexOf('__')===0)return;"
"fetch(VOICE_URL+'/api/voice/status')"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){"
"txt('voiceSvc','已连接');"
"var st=$('voiceState'),btn=$('voiceBtn'),cb=$('voiceCancelBtn'),vt=$('voiceTask'),meta=$('voiceMeta'),asr=$('voiceAsr');"
"if(d.state==='recording'){st.textContent='录音中';st.className='voice-badge recording';"
"btn.textContent='停止录音';btn.className='voice-btn stop';btn.disabled=false;"
"meta.textContent='已录 '+d.frames_recorded+' 帧 \\u00b7 '+d.elapsed_seconds.toFixed(1)+' 秒';}"
"else{st.textContent='空闲';st.className='voice-badge idle';"
"btn.textContent='开始录音';btn.className='voice-btn start';btn.disabled=false;"
"meta.textContent='准备就绪';}"
"if(d.asr&&d.asr.status==='running'){asr.textContent='识别中…';}"
"else if(d.asr&&d.asr.status==='success'){asr.textContent=d.asr.text||'(空)';meta.textContent+=' \\u00b7 ASR '+d.asr.model+' '+d.asr.duration_seconds+'s';}"
"else if(d.asr&&d.asr.status==='failed'){asr.textContent='识别失败：'+(d.asr.error||'未知');}"
"if(d.task){var ts=d.task.state,gen=d.task.generation||0,rid=d.task.request_id||'';"
"if(gen>=voiceTaskGen){voiceTaskGen=gen;"
"var labels={recording:'🎙 录音中',processing:'⏳ 处理中',clarifying:'❓ 需澄清',completed:'✅ 已完成',failed:'❌ 失败',cancelling:'⏹ 取消中',cancelled:'⊘ 已取消'};"
"vt.textContent=(labels[ts]||'任务: '+ts)+' - '+rid;"
"if(ts==='recording'||ts==='processing'||ts==='clarifying'){cb.style.display='';cb.disabled=false;cb.textContent='取消任务';}"
"else{cb.style.display='none';}}}"
"else{cb.style.display='none';}"
"voiceBusy=false;voiceCancelBusy=false;})"
".catch(function(e){"
"txt('voiceSvc','未连接');"
"var m=$('voiceMeta'),cb2=$('voiceCancelBtn');"
"if(m)m.textContent='无法连接语音服务 — PC 服务可能未运行';"
"if(cb2)cb2.style.display='none';"
"voiceBusy=false;voiceCancelBusy=false;});}"
"function voicePollStart(){if(voicePolling)return;voiceRefresh();voicePolling=setInterval(voiceRefresh,1500);}"
"function voicePollStop(){if(voicePolling){clearInterval(voicePolling);voicePolling=null;}}"
"function refreshCapStatus(){fetch('/api/camera/status').then(function(r){return r.json();}).then(function(d){updateCapTaskStatus(d.cap_task_status,(d.cap_task_status==='unusable'?d.last_img_status:null));}).catch(function(){});}"
"var VISION_URL=\"__VISION_API_URL__\";var visionRecordId=null;var visionVerdict=null;"
"/* Week 10-11 多源观测面板 */"
"var OBS_URL=\"__OBS_API_URL__\";"
"var OBSS={success:'成功',stale:'陈旧',failed:'失败',not_attempted:'未尝试'};"
"var OBSK={live:'实时 live',replay:'回放 replay',synthetic:'合成 synthetic'};"
"var OBSN={accel:'惯性加速度',network:'网络可达性',location:'定位'};"
"function obsAge(ms){if(ms===null||ms===undefined)return '—';if(ms<1000)return ms+' ms';"
"if(ms<60000)return (ms/1000).toFixed(1)+' s';return Math.floor(ms/60000)+' min';}"
"function obsOpenPage(){window.open(OBS_URL+'/','_blank');}"
"function obsRefresh(){fetch(OBS_URL+'/api/observations/state',{cache:'no-store'}).then(function(r){return r.json();}).then(function(d){"
"document.getElementById('obsPos').textContent=d.position_available?'可用':'不可用';"
"document.getElementById('obsStale').textContent=Math.round((d.stale_after_ms||0)/1000)+' s';"
"var g='';var ks=Object.keys(d.sources||{});"
"for(var i=0;i<ks.length;i++){var k=ks[i];var s=d.sources[k];var kind=s.source_kind?' ['+(OBSK[s.source_kind]||s.source_kind)+']':'';"
"g+='<div class=\"svc-item\"><h4>'+(OBSN[k]||k)+kind+'</h4><div class=\"svc-st\">'+(OBSS[s.status]||s.status)+'</div>';"
"g+='<div class=\"svc-detail\">数据年龄 '+obsAge(s.data_age_ms)+(s.last_error?'<br>错误: '+s.last_error:'')+'</div></div>';}"
"document.getElementById('obsGrid').innerHTML=g;"
"document.getElementById('obsNote').textContent=d.position_available?'':(d.position_reason||'');"
"fetch(OBS_URL+'/api/context',{cache:'no-store'}).then(function(r){return r.json();}).then(function(c){document.getElementById('obsRule').textContent=c.rule_version||'—';}).catch(function(){});"
"}).catch(function(){document.getElementById('obsNote').textContent='多源观测服务未运行（'+OBS_URL+'）。可在「运行环境」中启动，或执行 python -m service.observations_server';});}"
"obsRefresh();setInterval(obsRefresh,10000);"
"/* Week 01-18 总览 */"
"var WK_DEV={DEV_COMPLETE:'完成',IN_PROGRESS:'进行中',NOT_STARTED:'未开始',BLOCKED:'阻塞'};"
"var WK_TEST={PASS:'PASS',FAIL:'FAIL',PARTIAL:'PARTIAL',NOT_RUN:'未跑'};"
"var WK_HUMAN={PASS:'PASS',FAIL:'FAIL',PARTIAL:'PARTIAL',NOT_VERIFIED:'未验证',NOT_REQUIRED:'不需要',BLOCKED:'阻塞'};"
"var WK_GIT={MERGED:'已合并',PUSHED:'已推送',LOCAL_COMMITTED:'本地已提交',AWAITING_PUSH_AUTHORIZATION:'待授权',PR_PENDING:'PR 待审'};"
"function wkCell(map,v){var t=(map&&map[v])||v||'—';var cls='';"
"if(v==='PASS'||v==='MERGED'||v==='DEV_COMPLETE')cls=' style=\"color:#6ee7a8\"';"
"else if(v==='NOT_VERIFIED'||v==='PARTIAL'||v==='LOCAL_COMMITTED')cls=' style=\"color:#f0c674\"';"
"return '<td'+cls+'>'+t+'</td>';}"
"function weeksRefresh(){fetch(OBS_URL+'/api/weeks',{cache:'no-store'})"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){var b=document.getElementById('weeksBody');var h='';"
"for(var i=0;i<d.weeks.length;i++){var w=d.weeks[i];"
"h+='<tr><td>W'+(w.week<10?'0':'')+w.week+'</td><td>'+w.title+'</td>';"
"h+=wkCell(WK_DEV,w.dev)+wkCell(WK_TEST,w.test)+wkCell(WK_HUMAN,w.human)+wkCell(WK_GIT,w.git);"
"h+='<td class=\"mut\">'+(w.note||'')+'</td></tr>';}"
"if(b)b.innerHTML=h;"
"document.getElementById('weeksBadge').textContent=d.total+' 周';"
"document.getElementById('weeksNote').textContent=d.caveat||'';"
"})"
".catch(function(){var b=document.getElementById('weeksBody');"
"if(b)b.innerHTML='<tr><td colspan=\"7\" class=\"mut\">多源观测服务未运行（'+OBS_URL+'）</td></tr>';"
"document.getElementById('weeksBadge').textContent='不可用';});}"
"weeksRefresh();setInterval(weeksRefresh,30000);"
"/* Week 12/14/15 interactive hub */"
"var hubLastTask=null;"
"function hubSet(id,t){var e=document.getElementById(id);if(e)e.textContent=t;}"
"function hubPost(path,body,cb){fetch(OBS_URL+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body||{})})"
".then(function(r){return r.json();}).then(cb)"
".catch(function(e){hubSet('hubBadge','服务不可用');});}"
"function hubGet(path,cb){fetch(OBS_URL+path,{cache:'no-store'}).then(function(r){return r.json();}).then(cb).catch(function(){});}"
"function fmtTs(ms){if(!ms)return '无';var d=new Date(ms);return d.toLocaleTimeString('zh-CN',{hour12:false});}"
"function hubPref(a){hubPost('/api/prefs/action',{action:a,source:'vision',reason:'low_detail'},function(d){"
"var cd=d.after.ignore_cooldown_until_ms?('冷却至 '+fmtTs(d.after.ignore_cooldown_until_ms)):'无冷却';"
"var sn=d.after.snooze_until_ms?(' / 稍后至 '+fmtTs(d.after.snooze_until_ms)):'';"
"hubSet('hubPrefOut','已'+a+'（版本 '+d.version+'）→ '+cd+sn+' | 上限 '+d.after.max_reminders+' 次');});}"
"function hubPrefCheck(){hubPost('/api/prefs/check',{event_id:'demo-'+Date.now(),source:'vision',reason:'low_detail'},function(d){"
"hubSet('hubPrefOut',(d.remind?'会提醒':'被抑制（'+d.suppressed_by+'）')+' · 原因 '+d.reason);});}"
"function hubQueue(m){if(m==='enq'){hubPost('/api/queue/enqueue',{count:2},function(d){hubQueueState();});return;}"
"hubPost('/api/queue/flush',{online:m==='on'},function(d){hubQueueState('flush 结果：发送 '+d.sent+' / 待发 '+d.pending+' / 失败 '+d.failed);});}"
"function hubQueueState(msg){hubGet('/api/queue',function(d){var c=d.counts;"
"hubSet('hubQueueOut',(msg?msg+' | ':'')+'本地保存 '+c.local_saved+' / 待发 '+c.pending_send+' / 已接收 '+c.received+' / 丢弃 '+c.dropped_recorded+' | '+d.user_status.caveat);});}"
"function hubTask(a){if(a==='submit'){hubPost('/api/tasks/submit',{},function(d){hubLastTask=d.request_id;hubTaskState('新建 '+d.request_id);});return;}"
"if(a==='sweep'){hubPost('/api/tasks/sweep',{},function(d){hubTaskState('清扫过期：'+(d.expired.length?d.expired.join(','):'无'));});return;}"
"if(!hubLastTask){hubSet('hubTaskOut','请先点「新建任务」');return;}"
"hubPost('/api/tasks/action',{request_id:hubLastTask,action:a},function(d){hubTaskState(a+' → '+d.task.state+(d.accepted?'（已采纳）':'（被拒绝：取消/过期不复活）'));});}"
"function hubTaskState(msg){hubSet('hubTaskOut',(msg?msg+' | ':'')+'当前任务 '+(hubLastTask||'—'));}"
"hubQueueState();"
"/* Week 03/09 physical help event panel */"
"var HELP_ZH={idle:'空闲',triggered:'已触发',sending:'发送中',sent:'已发送',remote_received:'远端已收',cancelled:'已取消',failed:'发送失败'};"
"function helpSet(id,t){var e=document.getElementById(id);if(e)e.textContent=t;}"
"function helpRender(d){var st=d.status||'—';"
"helpSet('helpId',d.help_id||'—');"
"helpSet('helpState',HELP_ZH[st]||st);"
"helpSet('helpBtn',d.trigger_button||'—');"
"helpSet('helpTs',(d.triggered_at_ms&&d.triggered_at_ms>0)?(d.triggered_at_ms/1000).toFixed(1)+' s':'—');"
"helpSet('helpRemote',d.remote_confirmed?'是':'否');"
"helpSet('helpBadge',st==='idle'?'空闲':(st==='cancelled'?'已取消':'活跃'));"
"var n='';if(st==='idle'){n='等待按键触发（事件计数 '+(d.event_counter||0)+'）';}else{n=(d.note||'');}"
"helpSet('helpNote',n);}"
"function helpRefresh(){fetch('/api/help/status',{cache:'no-store'}).then(function(r){return r.json();}).then(helpRender)"
".catch(function(){helpSet('helpBadge','不可用');});}"
"function helpAct(a){var url=(a==='confirm')?'/api/help/confirm':'/api/help/cancel';"
"fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})"
".then(function(r){return r.json();}).then(function(d){helpSet('helpNote','已'+(a==='confirm'?'确认':'取消')+'：'+(d.status||d.ok||''));helpRefresh();})"
".catch(function(e){helpSet('helpNote','操作失败：'+e.message);});}"
"helpRefresh();setInterval(helpRefresh,3000);"
"var PC_LAUNCHER_URL=\"__PC_LAUNCHER_URL__\";var pcPolling=null,pcEnsureInFlight=false,pcDown=false;"
"function pcEnabled(){return PC_LAUNCHER_URL&&PC_LAUNCHER_URL.indexOf('__')!==0;}"
"function pcLabel(state){var m={running:'运行中',running_external:'运行中（外部启动）',starting:'启动中',stopped:'未运行',failed:'启动失败',port_conflict:'端口冲突',missing_python:'缺少解释器',unhealthy:'端口占用/未就绪'};return m[state]||state||'未知';}"
"function pcClass(state){if(state==='running'||state==='running_external')return 'ok';if(state==='starting'||state==='stopped')return 'warn';return 'err';}"
"function pcSetNav(state,text){var d=$('pcNavDot'),t=$('pcNavText');if(d)d.className='nav-dot '+(state||'');if(t)t.textContent=text;}"
"function pcEsc(v){return String(v==null?'':v).replace(/[&<>\"']/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[c];});}"
"function pcServiceCard(s){var cls=pcClass(s.state);return '<div class=\"svc-item '+cls+'\"><h4><span class=\"nav-dot '+cls+'\"></span>'+pcEsc(s.name)+(s.degraded?' <span class=\"hint warn\">功能受限</span>':'')+'</h4><div class=\"svc-st\">'+pcEsc(pcLabel(s.state))+' · 端口 '+pcEsc(s.port)+(s.pid?' · PID '+pcEsc(s.pid):'')+'</div><div class=\"svc-detail\">'+pcEsc(s.detail||'')+'</div><div class=\"svc-detail\">日志：'+pcEsc(s.log_file||'—')+'</div></div>';}"
"function pcRenderServices(list){var grid=$('pcSvcGrid');if(!grid)return;if(!list||!list.length){grid.innerHTML='';return;}var h='',m={};for(var i=0;i<list.length;i++){m[list[i].name]=list[i];h+=pcServiceCard(list[i]);}grid.innerHTML=h;var v=m.voice,vi=m.vision;txt('pcVoiceState',v?pcLabel(v.state)+'（'+(v.port||8080)+'）':'—');txt('pcVisionState',vi?pcLabel(vi.state)+'（'+(vi.port||8090)+'）':'—');var okAll=list.every(function(s){return s.state==='running'||s.state==='running_external';});var degraded=list.some(function(s){return s.degraded===true;});var badge=okAll?(degraded?'进程就绪·功能受限':'服务就绪'):'需要处理';txt('pcHubBadge',badge);pcSetNav(okAll&&!degraded?'ok':(okAll?'warn':'warn'),okAll&&!degraded?'PC 服务就绪':(okAll?'PC 服务受限':'PC 服务待处理'));}"
"function pcEnsureServices(manual){"
"if(!pcEnabled()){txt('pcLauncherState','未配置');txt('pcHubHint','未配置启动器地址，需手动启动语音与视觉服务。');pcSetNav('err','PC 服务未配置');return;}"
"if(pcEnsureInFlight)return;pcEnsureInFlight=true;"
"var btn=$('pcEnsureBtn');if(btn){btn.disabled=true;btn.textContent='检查中…';}"
"txt('pcLauncherState','连接中…');if(manual)txt('pcHubNote','正在请求本机启动器…');"
"fetch(PC_LAUNCHER_URL+'/api/services/ensure',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'})"
".then(function(r){return r.json();})"
".then(function(d){var list=d.results||[];txt('pcLauncherState','已连接');pcDown=false;pcRenderServices(list);"
"var allRunning=list.every(function(s){return s.state==='running'||s.state==='running_external';});var degraded=list.some(function(s){return s.degraded===true;});"
"if(allRunning&&!degraded){txt('pcHubNote','语音与视觉服务均已就绪，页面功能可直接使用。');}"
"else if(allRunning&&degraded){txt('pcHubNote','进程已启动，但健康检查显示模型/功能未就绪；请查看上方状态或启动器控制台。');}"
"else{txt('pcHubNote','部分服务未就绪，请查看上方状态或打开启动器控制台。');}"
"if(typeof visionHealth==='function')visionHealth();if(typeof voiceHealth==='function')voiceHealth();})"
".catch(function(e){pcDown=true;txt('pcLauncherState','未连接');pcSetNav('err','PC 服务未启动');"
"txt('pcHubNote','无法连接本机启动器。请先在仓库根目录运行 scripts/start_services.cmd（或 python -m service.service_launcher），再点“启动/检查服务”。浏览器不能自行拉起本机进程。');"
"if(manual)toast('启动器未运行');})"
".then(function(){pcEnsureInFlight=false;if(btn){btn.disabled=false;btn.textContent='🔄 启动/检查服务';}});}"
"function pcRefreshStatus(){if(!pcEnabled()||pcEnsureInFlight)return;"
"fetch(PC_LAUNCHER_URL+'/api/services').then(function(r){return r.json();}).then(function(d){pcDown=false;txt('pcLauncherState','已连接');var list=d.services||[];pcRenderServices(list);"
"if(list.some(function(s){return s.state==='stopped';})&&!pcEnsureInFlight){pcEnsureServices(false);}})"
".catch(function(){if(!pcDown){txt('pcLauncherState','未连接');pcSetNav('err','PC 服务未启动');}pcDown=true;});}"
"function pcOpenLauncher(){if(!pcEnabled()){toast('未配置启动器地址');return;}window.open(PC_LAUNCHER_URL,'_blank','noopener');}"
"function pcPollStart(){if(pcPolling)return;pcPolling=setInterval(pcRefreshStatus,15000);}"
"function visionEnabled(){return VISION_URL&&VISION_URL.indexOf('__')!==0;}"
"function setVisionHint(msg,cls){var e=$('visionStatus');if(e){e.textContent=msg;e.className='hint '+(cls||'');}}"
"function visionHealth(){"
"var s=$('visionSvc'),m=$('visionModel');"
"if(!visionEnabled()){if(s)s.textContent='未配置';if(m)m.textContent='—';return;}"
"fetch(VISION_URL+'/api/vision/health')"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.json();})"
".then(function(d){"
"if(s)s.textContent='运行中';"
"var mo=d.model||{},th=d.threshold||{};"
"if(m)m.textContent=mo.model_version||'—';"
"var dt=$('visionDecision');"
"if(dt)dt.textContent=(th.status==='not_configured')?'待人工确认（未校准）':((th.status==='configured')?'已配置阈值':'—');"
"setVisionHint('本地视觉服务已就绪。','ok');if(typeof loadVisionEvents==='function')loadVisionEvents();})"
".catch(function(e){"
"if(s)s.textContent='本地视觉服务未启动';"
"if(m)m.textContent='—';"
"setVisionHint('无法连接本地视觉服务：请点上方「🔄 启动/检查服务」；启动器未运行时先执行 scripts/start_services.cmd（默认端口 8090）。','err');});}"
"function visionPhotoStatus(p){"
"if(p.usable===true)return '可用';"
"if(p.img_status)return zhMap(VISION_RULE_ZH,p.img_status);"
"return (p.usable===false)?'不可用':'—';}"
"function loadVisionGallery(){"
"fetch('/api/camera/gallery').then(function(r){return r.json();})"
".then(function(d){"
"var g=$('visionGal'),b=$('visionGalBadge');"
"if(b)b.textContent=(d.retained||0)+' 张';"
"if(!d.photos||!d.photos.length){g.innerHTML='<div class=\"gal-empty\">暂无照片：点击「📸 重新采集」拍摄一张。</div>';return;}"
"var h='';for(var i=0;i<d.photos.length;i++){var p=d.photos[i];"
"h+='<div class=\"gal-slide\"><div class=\"gal-card\"><img src=\"/api/camera/photo?index='+p.index+'&_t='+Date.now()+'\" alt=\"'+p.file_name+'\" onerror=\"this.hidden=true\">';"
"h+='<div class=\"gal-meta\"><div class=\"fn\">'+p.file_name+'</div>';"
"h+='<div class=\"kv\">'+orDash(p.request_id)+'</div>';"
"h+='<div class=\"kv\">'+visionPhotoStatus(p)+'</div>';"
"h+='<div class=\"kv\"><button class=\"act-btn primary\" style=\"margin-top:6px\" onclick=\"analyzeDevicePhoto('+p.index+')\">🔍 分析此图</button></div></div></div></div>';}"
"g.innerHTML=h;GAL_STATE['visionGal']=0;g.scrollLeft=0;galBind('visionGal');galCount('visionGal');})"
".catch(function(e){var g=$('visionGal');if(g)g.innerHTML='<div class=\"gal-empty\">照片加载失败</div>';});}"
"function visionRecapture(){doCameraCapture();setVisionHint('已下发抓拍指令，稍后自动刷新照片列表。','ok');setTimeout(loadVisionGallery,2500);}"
"function analyzeLocalFile(){"
"var f=$('visionFile');if(!f||!f.files||!f.files.length)return;"
"var file=f.files[0];var rd=new FileReader();"
"rd.onload=function(e){visionAnalyzeBytes(new Uint8Array(e.target.result),'本地图片 '+file.name);};"
"rd.readAsArrayBuffer(file);}"
"function analyzeDevicePhoto(index){"
"fetch('/api/camera/photo?index='+index)"
".then(function(r){if(!r.ok)throw new Error('HTTP '+r.status);return r.arrayBuffer();})"
".then(function(buf){visionAnalyzeBytes(new Uint8Array(buf),'设备照片 index='+index);})"
".catch(function(e){setVisionHint('读取设备照片失败：'+e.message,'err');});}"
"function visionAnalyzeBytes(bytes,label){"
"if(!visionEnabled()){setVisionHint('本地视觉服务未配置。','err');return;}"
"var blob=new Blob([bytes],{type:'image/jpeg'});"
"var img=$('visionImg'),shot=$('visionShot');"
"if(img)img.src=URL.createObjectURL(blob);"
"if(shot)shot.style.display='';"
"setVisionHint('分析中：'+label+' …','');"
"fetch(VISION_URL+'/api/vision/analyze',{method:'POST',headers:{'Content-Type':'image/jpeg'},body:blob})"
".then(function(r){return r.json();})"
".then(function(rec){"
"if(rec.error)throw new Error(rec.error);"
"renderVisionRecord(rec);setVisionHint('分析完成。','ok');loadVisionHistory();})"
".catch(function(e){setVisionHint('分析失败：'+e.message,'err');});}"
"var VISION_DECISION_ZH={ok:'可采纳（规则检查未发现明显问题）',low_score:'低分（建议重新采集）',needs_review:'待人工确认（未校准）',unknown:'无法判断'};"
"var VISION_RULE_ZH={ok:'规则检查未发现明显问题',too_dark:'画面过暗',too_bright:'画面过亮',low_contrast:'对比度不足',low_detail:'画面细节不足',invalid:'图像无效'};"
"var VISION_REASON_ZH={no_result:'模型无输出',parse_error:'解析失败',missing_label:'缺少标签',unsupported_label:'不支持的标签',missing_score:'缺少分数',invalid_score:'分数非法',image_invalid:'图像无效',score_below_threshold:'分数低于阈值',threshold_not_configured:'阈值未配置'};"
"var VISION_VERDICT_ZH={usable:'可用',unusable:'不可用',undetermined:'无法判断'};"
"var VISION_SOURCE_ZH={local_upload:'本地图片',device_gallery:'设备照片'};"
"function zhMap(map,v){if(v===undefined||v===null||v==='')return '—';return Object.prototype.hasOwnProperty.call(map,v)?map[v]:String(v);}"
"function score4(v){if(v===undefined||v===null||v==='')return '—';return (typeof v==='number'&&isFinite(v))?v.toFixed(4):String(v);}"
"function decisionLabel(a){"
"if(!a||!a.decision)return '—';"
"var base=zhMap(VISION_DECISION_ZH,a.decision);"
"if(a.decision==='unknown'&&a.reject_reason)return base+'（'+zhMap(VISION_REASON_ZH,a.reject_reason)+'）';"
"return base;}"
"function ruleLabel(r){"
"if(!r)return '—';"
"if(!r.available)return '规则检查不可用';"
"return zhMap(VISION_RULE_ZH,r.label);}"
"function renderVisionRecord(rec){"
"var a=rec.analysis||{};"
"txt('visionScore',score4(a.score));"
"txt('visionScoreRaw',(a.score!=null?a.score:'—'));"
"txt('visionDecision2',decisionLabel(a));"
"txt('visionRules',ruleLabel(a.rule_diagnostics||{}));"
"var inp=rec.input||{},ir=inp.image_ref||{};"
"txt('visionModelVer',a.model_version||'—');"
"txt('visionSource',zhMap(VISION_SOURCE_ZH,inp.source));"
"txt('visionBytes',(ir.bytes_len!=null?ir.bytes_len+' B':'—'));"
"txt('visionSha',ir.sha256||'—');"
"visionRecordId=rec.record_id||null;"
"txt('visionRecordIdDisplay',visionRecordId||'—');"
"var box=$('visionFeedbackBox');if(box)box.style.display='';"
"visionVerdict=null;updateVisionVerdictButtons();"
"var fs=$('visionFeedbackStatus');if(fs)fs.textContent='';loadVisionEvents();}"
"function updateVisionVerdictButtons(){"
"var vs=['usable','unusable','undetermined'];"
"for(var i=0;i<vs.length;i++){var b=$('vfV-'+vs[i]);if(b)b.className='act-btn '+(visionVerdict===vs[i]?'primary':'ghost');}}"
"function setVisionVerdict(v){visionVerdict=v;updateVisionVerdictButtons();}"
"function submitVisionFeedback(){"
"if(!visionEnabled()){setVisionHint('本地视觉服务未配置。','err');return;}"
"var fs=$('visionFeedbackStatus');"
"if(!visionRecordId){if(fs)fs.textContent='请先分析一张图片。';return;}"
"if(!visionVerdict){if(fs)fs.textContent='请选择「可用 / 不可用 / 无法判断」。';return;}"
"var reason=$('visionReason').value||null;"
"var note=$('visionNoteInput').value||'';"
"if(reason==='other'&&!note){if(fs)fs.textContent='选择「其他」时必须填写说明。';return;}"
"var payload={record_id:visionRecordId,verdict:visionVerdict,reason:reason,note:note};"
"fetch(VISION_URL+'/api/vision/feedback',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)})"
".then(function(r){return r.json();})"
".then(function(d){"
"if(d.error){if(fs)fs.textContent='提交失败：'+(d.message||d.error);return;}"
"if(fs)fs.textContent='反馈已保存（revision '+((d.feedback&&d.feedback.revision)||1)+'）。';"
"loadVisionHistory();})"
".catch(function(e){if(fs)fs.textContent='提交失败：'+e.message;});}"
"function loadVisionHistory(){"
"if(!visionEnabled()){var t=$('visionHistory');if(t)t.innerHTML='<tr><td class=\"mut\" colspan=\"5\">本地视觉服务未配置</td></tr>';return;}"
"fetch(VISION_URL+'/api/vision/records?limit=20')"
".then(function(r){return r.json();})"
".then(function(d){"
"var t=$('visionHistory');if(!t)return;"
"if(!d.records||!d.records.length){t.innerHTML='<tr><td class=\"mut\" colspan=\"5\">暂无记录</td></tr>';return;}"
"var h='';for(var i=0;i<d.records.length;i++){var rec=d.records[i],a=rec.analysis||{},fb=(rec.feedback&&rec.feedback.latest)||{};"
"h+='<tr><td>'+orDash((rec.created_at||'').slice(11,19))+'</td>';"
"h+='<td>'+score4(a.score)+'</td>';"
"h+='<td>'+decisionLabel(a)+'</td>';"
"h+='<td>'+ruleLabel(a.rule_diagnostics||{})+'</td>';"
"h+='<td>'+zhMap(VISION_VERDICT_ZH,fb.verdict)+'</td></tr>';}"
"t.innerHTML=h;})"
".catch(function(e){var t=$('visionHistory');if(t)t.innerHTML='<tr><td class=\"mut\" colspan=\"5\">历史加载失败</td></tr>';});}"
"var visionEventActive=null;"
"var VISION_PRIORITY_ZH={high:'高',normal:'中',low:'低'};"
"var VISION_EVENT_STATE_ZH={pending:'待响应',confirmed:'已确认',ignored:'已忽略',snoozed:'已稍后',suppressed:'冷却中'};"
"var VISION_EVENT_ACTION_ZH={confirm:'确认',ignore:'忽略',snooze:'稍后'};"
"var VISION_EVENT_REASON_ZH={visual_result_unknown:'视觉结果无法判断',score_below_threshold:'质量分数较低',invalid:'图像无效',too_dark:'画面过暗',too_bright:'画面过亮',low_contrast:'对比度不足',low_detail:'细节不足'};"
"function setVisionEventButtons(on){['confirm','ignore','snooze'].forEach(function(a){var b=$('veBtn-'+a);if(b)b.disabled=!on;});}"
"function renderVisionEvents(d){"
"var box=$('visionEventBox');if(box)box.style.display='';"
"var active=d&&d.active?d.active:null;visionEventActive=active;"
"var badge=$('visionEventBadge'),msg=$('visionEventMessage');"
"if(!active){if(badge){badge.textContent='无待处理事件';badge.className='badge none';}"
"if(msg){msg.textContent='当前没有待响应的视觉事件。';msg.className='hint warn';}"
"txt('visionEventPriority','—');txt('visionEventRef','—');txt('visionEventSource','—');setVisionEventButtons(false);}"
"else{if(badge){badge.textContent='待响应';badge.className='badge stale';}"
"if(msg){msg.textContent=active.message||'检测到需要确认的视觉事件。';msg.className='hint warn';}"
"var tr=active.task_ref||{};var loc=(tr.source==='device_gallery')?'设备 OV2640 取图':'浏览器上传 JPEG（设备照片同路径）';"
"txt('visionEventPriority',zhMap(VISION_PRIORITY_ZH,active.priority)+' / '+zhMap(VISION_EVENT_REASON_ZH,active.reason_code));"
"txt('visionEventRef',(tr.record_id||'—')+' / '+(tr.request_id||'—'));"
"txt('visionEventSource',loc+' · PC 本地 DBCNN 8090 · 浏览器询问');setVisionEventButtons(true);}"
"var t=$('visionEventHistory');if(!t)return;"
"var list=d&&d.events?d.events:[];"
"if(!list.length){t.innerHTML='<tr><td class=\"mut\" colspan=\"5\">暂无视觉事件</td></tr>';return;}"
"var h='';for(var i=0;i<list.length;i++){var e=list[i]||{},tr2=e.task_ref||{};var last=(e.responses&&e.responses.length)?e.responses[e.responses.length-1].action:'';"
"h+='<tr><td>'+pcEsc((e.created_at||'').slice(11,19))+'</td>';"
"h+='<td>'+pcEsc(zhMap(VISION_PRIORITY_ZH,e.priority))+'</td>';"
"h+='<td>'+pcEsc(zhMap(VISION_EVENT_REASON_ZH,e.reason_code))+'</td>';"
"h+='<td>'+pcEsc(zhMap(VISION_EVENT_STATE_ZH,e.state))+'</td>';"
"h+='<td>'+pcEsc((tr2.record_id||'—')+' / '+zhMap(VISION_EVENT_ACTION_ZH,last))+'</td></tr>';}"
"t.innerHTML=h;}"
"function loadVisionEvents(){"
"if(!visionEnabled()){var b=$('visionEventBox');if(b)b.style.display='none';var t=$('visionEventHistory');if(t)t.innerHTML='<tr><td class=\"mut\" colspan=\"5\">本地视觉服务未配置</td></tr>';return;}"
"fetch(VISION_URL+'/api/vision/events?limit=20').then(function(r){return r.json();})"
".then(renderVisionEvents)"
".catch(function(e){var t=$('visionEventHistory');if(t)t.innerHTML='<tr><td class=\"mut\" colspan=\"5\">视觉事件加载失败</td></tr>';});}"
"function respondVisionEvent(action){"
"if(!visionEventActive){toast('当前没有待响应事件');return;}"
"var noteEl=$('visionEventNote'),st=$('visionEventStatus');var note=noteEl?noteEl.value:'';"
"setVisionEventButtons(false);if(st){st.textContent='提交中…';st.className='hint';}"
"fetch(VISION_URL+'/api/vision/events/respond',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({event_id:visionEventActive.event_id,action:action,note:note})})"
".then(function(r){return r.json();})"
".then(function(d){if(d.error){if(st){st.textContent='提交失败：'+orDash(d.error);st.className='hint err';}setVisionEventButtons(true);return;}"
"var ev=d.event||{};if(noteEl)noteEl.value='';"
"if(st){var extra=ev.cooldown_until?('，冷却至 '+ev.cooldown_until):'';st.textContent='已'+zhMap(VISION_EVENT_ACTION_ZH,action)+extra;st.className='hint ok';}"
"toast('视觉事件已处理');visionEventActive=null;loadVisionEvents();})"
".catch(function(e){if(st){st.textContent='提交失败：'+e.message;st.className='hint err';}setVisionEventButtons(true);});}"
"var GAL_STATE={};"
"function galCount(id){var el=$(id);if(!el)return;var n=el.children.length;"
"var cid=(id==='galGrid')?'galCount':'visionGalCount';var c=$(cid);"
"if(!n){if(c)c.textContent='0 / 0';GAL_STATE[id]=0;return;}"
"var w=el.clientWidth||1;var idx=Math.round(el.scrollLeft/w);"
"if(idx<0)idx=0;if(idx>n-1)idx=n-1;GAL_STATE[id]=idx;"
"if(c)c.textContent=(idx+1)+' / '+n;}"
"function galGo(id,dir){var el=$(id);if(!el)return;var n=el.children.length;if(!n)return;"
"var cur=GAL_STATE[id]||0;var idx=cur+dir;if(idx<0)idx=0;if(idx>n-1)idx=n-1;"
"var w=el.clientWidth||el.scrollWidth;el.scrollTo({left:idx*w,behavior:'smooth'});"
"GAL_STATE[id]=idx;galCount(id);}"
"function galBind(id){var el=$(id);if(!el||el.dataset.galBound==='1')return;"
"el.dataset.galBound='1';el.addEventListener('scroll',function(){galCount(id);},{passive:true});"
"el.addEventListener('touchstart',function(){},{passive:true});galCount(id);}"
"function init(){startAuto();restoreLatest();refreshStored();loadRecords();loadGallery();refreshAutoCapStatus();refreshCapStatus();voicePollStart();voiceHealth();pcEnsureServices(false);pcPollStart();visionHealth();loadVisionGallery();loadVisionHistory();loadVisionEvents();ageTimer=setInterval(tick,1000);}"
"init();</script></body></html>";
/* ================================================================
 * HTTP Request Handlers
 * ================================================================ */

static esp_err_t root_handler(httpd_req_t *req)
{
    httpd_resp_set_type(req, "text/html; charset=utf-8");

    /* 依次替换三个模板占位符：
     * __VOICE_BROWSER_URL__ / __VISION_API_URL__ / __PC_LAUNCHER_URL__。
     * 语音页使用浏览器侧回环地址；ESP32 实体按键仍使用 CONFIG_VOICE_PC_URL。
     * 一次性拼装到堆缓冲后整体发送，避免多次分块发送的复杂度。 */
    const char *src = INDEX_HTML;
    size_t src_len = strlen(src);

    static const char *placeholders[4] = {
        "__VOICE_BROWSER_URL__",
        "__VISION_API_URL__",
        "__OBS_API_URL__",
        "__PC_LAUNCHER_URL__",
    };
    const char *values[4] = {
        CONFIG_VOICE_BROWSER_URL,
        CONFIG_VISION_API_URL,
        CONFIG_OBS_API_URL,
        CONFIG_PC_LAUNCHER_URL,
    };

    size_t total = src_len;
    for (int i = 0; i < 4; i++) {
        if (strstr(src, placeholders[i]) != NULL) {
            size_t value_len = strlen(values[i]);
            size_t placeholder_len = strlen(placeholders[i]);
            if (value_len >= placeholder_len) {
                total += value_len - placeholder_len;
            } else {
                total -= placeholder_len - value_len;
            }
        }
    }

    char *buf = heap_caps_malloc(total + 1, MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (buf == NULL) {
        buf = malloc(total + 1);
    }
    if (buf == NULL) {
        const char *oom = "memory allocation failed";
        httpd_resp_set_status(req, HTTPD_500_INTERNAL_SERVER_ERROR);
        httpd_resp_send(req, oom, strlen(oom));
        return ESP_FAIL;
    }

    size_t out = 0;
    const char *cursor = src;
    for (int i = 0; i < 4; i++) {
        const char *pos = strstr(cursor, placeholders[i]);
        if (pos == NULL) {
            continue;
        }
        size_t seg = (size_t)(pos - cursor);
        memcpy(buf + out, cursor, seg);
        out += seg;
        size_t vlen = strlen(values[i]);
        memcpy(buf + out, values[i], vlen);
        out += vlen;
        cursor = pos + strlen(placeholders[i]);
    }
    size_t tail = src_len - (size_t)(cursor - src);
    memcpy(buf + out, cursor, tail);
    out += tail;
    buf[out] = '\0';

    httpd_resp_send(req, buf, out);
    free(buf);
    return ESP_OK;
}

static esp_err_t favicon_handler(httpd_req_t *req)
{
    httpd_resp_set_status(req, "204 No Content");
    httpd_resp_send(req, NULL, 0);
    return ESP_OK;
}

static esp_err_t sensor_api_handler(httpd_req_t *req)
{
    cJSON *root = cJSON_CreateObject();
    bool direct_read = false;   /* 页面直读：真实读一次，但不产生"已存观测" */
    cJSON_AddStringToObject(root, "device_id",
        s_ctx.device_id ? s_ctx.device_id : "esp32s3-eye");
    cJSON_AddStringToObject(root, "sensor_source",
        s_ctx.sensor_src ? s_ctx.sensor_src : "unknown");
    cJSON_AddStringToObject(root, "source", "direct_read");
    cJSON_AddStringToObject(root, "time_quality", "relative");
    if (s_ctx.imu) {
        qma6100p_acce_value_t val;
        if (qma6100p_get_acce(s_ctx.imu, &val) == ESP_OK) {
            cJSON_AddNumberToObject(root, "accel_x", (int)(val.acce_x * 1000));
            cJSON_AddNumberToObject(root, "accel_y", (int)(val.acce_y * 1000));
            cJSON_AddNumberToObject(root, "accel_z", (int)(val.acce_z * 1000));
            direct_read = true;
        } else {
            cJSON_AddNullToObject(root, "accel_x");
            cJSON_AddNullToObject(root, "accel_y");
            cJSON_AddNullToObject(root, "accel_z");
        }
    } else {
        cJSON_AddNullToObject(root, "accel_x");
        cJSON_AddNullToObject(root, "accel_y");
        cJSON_AddNullToObject(root, "accel_z");
    }
    if (s_ctx.btn) {
        adc_button_t btn = adc_button_read(s_ctx.btn);
        cJSON_AddStringToObject(root, "button", adc_button_name(btn));
    } else {
        cJSON_AddStringToObject(root, "button", "disabled");
    }
    cJSON_AddNumberToObject(root, "uptime_ms",
                             (double)esp_timer_get_time() / 1000.0);
    if (s_ctx.task) {
        if (direct_read) s_ctx.task->direct_read_count++;  /* 直读计数留证 */
        cJSON_AddBoolToObject(root, "auto_refresh", s_ctx.task->auto_refresh);
        cJSON_AddNumberToObject(root, "timeout_ms", COLLECT_TIMEOUT_MS);
        cJSON_AddNumberToObject(root, "task_seq", s_ctx.task->task_seq);
        cJSON_AddNumberToObject(root, "obs_seq", s_ctx.task->obs_seq);
        cJSON_AddNumberToObject(root, "direct_read_count",
                                s_ctx.task->direct_read_count);
        cJSON_AddNumberToObject(root, "poll_count", s_ctx.task->poll_count);
    }
    return send_json(req, root);
}
/* ================================================================
 * Week 2: POST /api/collect
 * ================================================================ */
static esp_err_t collect_api_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    ESP_LOGI(TAG, "[DIAG-COLLECT] >>> ENTER status=%s req=%s capture_camera=%d",
             collect_status_name(s_ctx.task->status),
             s_ctx.task->request_id[0] ? s_ctx.task->request_id : "(empty)",
             (int)s_ctx.task->capture_camera);
    if (s_ctx.task->status == COLLECT_SUBMITTED ||
        s_ctx.task->status == COLLECT_RECEIVED) {
        ESP_LOGW(TAG, "[DIAG-COLLECT] REJECTED: task in progress (%s)",
                 collect_status_name(s_ctx.task->status));
        cJSON *root = cJSON_CreateObject();
        cJSON_AddStringToObject(root, "request_id", s_ctx.task->request_id);
        cJSON_AddStringToObject(root, "status",
                                collect_status_name(s_ctx.task->status));
        cJSON_AddStringToObject(root, "message", "Task in progress");
        cJSON_AddNumberToObject(root, "task_seq", s_ctx.task->task_seq);
        cJSON_AddNumberToObject(root, "timeout_ms", COLLECT_TIMEOUT_MS);
        char *js = cJSON_PrintUnformatted(root);
        cJSON_Delete(root);
        httpd_resp_set_type(req, "application/json");
        httpd_resp_send(req, js, strlen(js));
        cJSON_free(js);
        return ESP_OK;
    }
    static int s_counter = 0;
    s_counter++;
    int64_t now = esp_timer_get_time();
    snprintf(s_ctx.task->request_id, sizeof(s_ctx.task->request_id),
             "req-%lld-%04d", (long long)(now / 1000), s_counter % 10000);
    s_ctx.task->status = COLLECT_SUBMITTED;
    s_ctx.task->submitted_at_us = now;
    s_ctx.task->received_at_us = 0;                              /* 设备尚未回执 */
    s_ctx.task->completed_at_us = 0;
    s_ctx.task->deadline_us = now + (int64_t)COLLECT_TIMEOUT_MS * 1000;
    s_ctx.task->task_seq++;                    /* 逐次编号：重复点击也可区分 */
    ESP_LOGI(TAG, "[COLLECT] New #%d: %s (完成条件窗口 %d ms)",
             s_ctx.task->task_seq, s_ctx.task->request_id, COLLECT_TIMEOUT_MS);
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "request_id", s_ctx.task->request_id);
    cJSON_AddStringToObject(root, "status", "submitted");
    cJSON_AddNumberToObject(root, "task_seq", s_ctx.task->task_seq);
    cJSON_AddNumberToObject(root, "timeout_ms", COLLECT_TIMEOUT_MS);
    cJSON_AddStringToObject(root, "message", "submitted");
    return send_json(req, root);
}
/* ================================================================
 * Week 2: GET /api/collect/status
 * ================================================================ */
static esp_err_t collect_status_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    char qbuf[128] = {0};
    char rid[64] = {0};
    if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) == ESP_OK) {
        char v[64] = {0};
        if (httpd_query_key_value(qbuf, "request_id", v, sizeof(v)) == ESP_OK) {
            strncpy(rid, v, sizeof(rid) - 1);
        }
    }
    collect_task_t *t = s_ctx.task;
    int64_t now_ms = esp_timer_get_time() / 1000;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "request_id", t->request_id);
    cJSON_AddNumberToObject(root, "task_seq", t->task_seq);
    cJSON_AddNumberToObject(root, "timeout_ms", COLLECT_TIMEOUT_MS);

    /* ---- 请求号校验：不把别次请求的结果当作"本次完成" ---- */
    bool rid_matches = (rid[0] == '\0' || strcmp(rid, t->request_id) == 0);
    bool linked_now = t->last.valid && strcmp(t->last.request_id, t->request_id) == 0;
    /* 当前请求已结束（idle/completed/failed/timeout）但 last 已被后续周期观测覆盖时，
     * 必须回查设备端请求记录；否则同一个 request_id 会一直返回 idle+linked=false，
     * 让轮询方误判超时。 */
    bool use_history = rid[0] != '\0'
        && (!rid_matches
            || (!linked_now && t->status != COLLECT_SUBMITTED
                && t->status != COLLECT_RECEIVED));
    if (use_history) {
        cJSON *j = cJSON_CreateObject();
        cJSON_AddStringToObject(j, "request_id", rid);
        cJSON_AddNumberToObject(j, "task_seq", 0);
        collect_record_t rec;
        if (find_record(t, rid, &rec)) {
            cJSON_AddStringToObject(j, "status", rec.status);
            cJSON_AddBoolToObject(j, "from_history", true);
            cJSON_AddBoolToObject(j, "matches_current", false);
            cJSON_AddBoolToObject(j, "linked", rec.has_observation);
            cJSON_AddNumberToObject(j, "submitted_ms", rec.submitted_ms);
            cJSON_AddNumberToObject(j, "received_ms", rec.received_ms);
            cJSON_AddNumberToObject(j, "completed_ms", rec.completed_ms);
            cJSON_AddNumberToObject(j, "elapsed_ms", rec.elapsed_ms);
            observation_t o;
            record_to_obs(&rec, &o);
            obs_to_json(j, &o, now_ms);
            cJSON_AddStringToObject(j, "note",
                "该请求号已结束，结果来自设备端请求记录；不影响当前任务状态。");
        } else {
            cJSON_AddStringToObject(j, "status", "unknown");
            cJSON_AddBoolToObject(j, "from_history", false);
            cJSON_AddBoolToObject(j, "matches_current", false);
            cJSON_AddBoolToObject(j, "linked", false);
            cJSON_AddStringToObject(j, "note",
                "未找到该请求号（设备可能已重启）；绝不会把当前数值当作本次采集结果。");
        }
        return send_json(req, j);
    }

    /* ---- 当前请求：状态 → 设备回执 → 新观测 ---- */
    cJSON_AddBoolToObject(root, "matches_current", true);
    cJSON_AddBoolToObject(root, "from_history", false);
    const char *st = collect_status_name(t->status);
    cJSON_AddStringToObject(root, "status", st);
    cJSON_AddNumberToObject(root, "submitted_ms", (double)t->submitted_at_us / 1000.0);
    cJSON_AddNumberToObject(root, "received_ms",
                            t->received_at_us ? (double)t->received_at_us / 1000.0 : -1);
    cJSON_AddNumberToObject(root, "completed_ms",
                            t->completed_at_us ? (double)t->completed_at_us / 1000.0 : 0);
    if (t->completed_at_us) {
        cJSON_AddNumberToObject(root, "elapsed_ms",
            (double)(t->completed_at_us - t->submitted_at_us) / 1000.0);
    }
    /* 只有"观测的关联请求号 = 本次请求号"才算本次带回结果 */
    bool linked = linked_now;
    cJSON_AddBoolToObject(root, "linked", linked);
    obs_to_json(root, linked ? &t->last : NULL, now_ms);

    if (t->status == COLLECT_TIMEOUT) {
        cJSON_AddStringToObject(root, "note",
            "超时：窗口内未收到设备结果。这不代表硬件故障；已存观测保持原采集时间与序号，未被改标为本次完成。");
    } else if (t->status == COLLECT_FAILED) {
        cJSON_AddStringToObject(root, "note",
            "失败：设备执行了但传感器读取未成功，本次未产生新观测。");
    } else if (t->status == COLLECT_COMPLETED && linked) {
        cJSON_AddStringToObject(root, "note",
            "完成：已收到与本请求号关联的新观测。");
    } else {
        cJSON_AddStringToObject(root, "note", "已受理，等待设备执行与回执…");
    }
    return send_json(req, root);
}

/* ================================================================
 * Week 2: GET /api/observation/last —— "刷新已存数据"
 *   只读取板上已保存观测，绝不触发采集（与"采集一次最新数据"相对照）
 * ================================================================ */
static esp_err_t observation_last_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    int64_t now_ms = esp_timer_get_time() / 1000;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "action", "refresh_stored");
    cJSON_AddBoolToObject(root, "triggered_read", false);  /* 明确：未触发采集 */
    cJSON_AddNumberToObject(root, "fresh_window_ms", 3000);
    obs_fill(root, &s_ctx.task->last, now_ms);
    cJSON *age = cJSON_GetObjectItem(root, "data_age_ms");
    cJSON_AddBoolToObject(root, "stale",
        !(age && age->valuedouble >= 0 && age->valuedouble <= 3000));
    cJSON_AddStringToObject(root, "note",
        "读取的是板上已保存观测，本次未读取传感器（观测序号与采集时间不会变化）。");
    return send_json(req, root);
}

/* ================================================================
 * Week 2: GET /api/collect/history —— 请求—回执—观测记录（设备端）
 * ================================================================ */
static esp_err_t history_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    collect_task_t *t = s_ctx.task;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddNumberToObject(root, "count", t->record_count);
    cJSON *arr = cJSON_AddArrayToObject(root, "records");
    for (int k = 0; k < t->record_count; k++) {   /* 最新的在前 */
        int idx = (t->record_head - 1 - k + COLLECT_RECORD_MAX * 2)
                  % COLLECT_RECORD_MAX;
        record_to_json(arr, &t->records[idx]);
    }
    cJSON_AddStringToObject(root, "note",
        "设备端请求记录（请求→设备回执→新观测）；超时/失败记录不含新观测。");
    return send_json(req, root);
}

/* ================================================================
 * Week 2: POST /api/auto_refresh?on=0|1 —— 周期上报开关
 *   暂停后板端停止周期采样，但命令通道（/api/collect）保持可用
 * ================================================================ */
static esp_err_t auto_refresh_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    char qbuf[64] = {0};
    bool on = !s_ctx.task->auto_refresh;    /* 无参数时切换 */
    if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) == ESP_OK) {
        char v[8] = {0};
        if (httpd_query_key_value(qbuf, "on", v, sizeof(v)) == ESP_OK) {
            on = (v[0] == '1');
        }
    }
    s_ctx.task->auto_refresh = on;
    ESP_LOGI(TAG, "[CADENCE] 周期上报 %s", on ? "开启" : "暂停（命令通道保持可用）");
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "auto_refresh", on);
    cJSON_AddStringToObject(root, "note",
        on ? "周期上报已开启：板端每 1s 采样并保存观测。"
           : "周期上报已暂停：板端停止周期采样，命令通道仍可用；已存观测保留原采集时间。");
    return send_json(req, root);
}

/* ================================================================
 * Week 3: POST /api/camera/capture —— 触发一次摄像头抓拍
 *   创建 request_id，通过现有 collect 任务链路下发
 * ================================================================ */
static esp_err_t camera_capture_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    collect_task_t *t = s_ctx.task;

    /* ── DIAG: 请求入口 ── */
    ESP_LOGI(TAG, "[DIAG-CAP] >>> ENTER status=%s req_id=%s task_seq=%d capture_camera=%d deadline=%lld",
             collect_status_name(t->status),
             t->request_id[0] ? t->request_id : "(empty)",
             t->task_seq, (int)t->capture_camera,
             (long long)t->deadline_us);

    if (t->status == COLLECT_SUBMITTED || t->status == COLLECT_RECEIVED) {
        ESP_LOGW(TAG, "[DIAG-CAP] REJECTED: status=%s (task in progress)",
                 collect_status_name(t->status));
        cJSON *root = cJSON_CreateObject();
        cJSON_AddStringToObject(root, "request_id", t->request_id);
        cJSON_AddStringToObject(root, "status", "in_progress");
        cJSON_AddStringToObject(root, "message",
            "相机抓拍任务进行中，沿用当前请求号");
        return send_json(req, root);
    }
    if (t->status == COLLECT_TIMEOUT || t->status == COLLECT_FAILED) {
        ESP_LOGW(TAG, "[DIAG-CAP] RECOVERING: status=%s → auto-reset to IDLE", collect_status_name(t->status));
    }
    /* 确保清除上一轮残留的 capture_camera 标志 */
    if (t->capture_camera) {
        ESP_LOGW(TAG, "[CAM-CAP] stale capture_camera flag, clearing");
        t->capture_camera = false;
    }
    int64_t now_us = esp_timer_get_time();
    int64_t now_ms = now_us / 1000;
    t->task_seq++;
    snprintf(t->request_id, sizeof(t->request_id), "req-%lld-%04d",
             (long long)now_ms, t->task_seq % 10000);
    t->status = COLLECT_SUBMITTED;
    t->submitted_at_us = now_us;
    t->deadline_us = now_us + COLLECT_TIMEOUT_MS * 1000;
    t->received_at_us = 0;
    t->completed_at_us = 0;
    t->capture_camera = true;

    ESP_LOGI(TAG, "[DIAG-CAP] ACCEPTED: new req_id=%s task_seq=%d status=SUBMITTED deadline=%lld",
             t->request_id, t->task_seq, (long long)t->deadline_us);

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "request_id", t->request_id);
    cJSON_AddStringToObject(root, "status", collect_status_name(t->status));
    cJSON_AddStringToObject(root, "cap_task_status", capture_task_status_name(t->cap_task_status));
    cJSON_AddNumberToObject(root, "task_seq", t->task_seq);
    cJSON_AddNumberToObject(root, "timeout_ms", COLLECT_TIMEOUT_MS);
    cJSON_AddStringToObject(root, "message", "相机抓拍指令已下发");
    ESP_LOGI(TAG, "[DIAG-CAP] <<< EXIT OK: %s cap_task_status=%s", t->request_id,
             capture_task_status_name(t->cap_task_status));
    return send_json(req, root);
}

/* ================================================================
 * Week 3: GET /api/camera/gallery —— 照片列表（元数据）
 * ================================================================ */

/** @brief 当前实际保留的图像张数 */
static int capture_retained_count(const collect_task_t *t)
{
    if (!t) return 0;
    int n = 0;
    for (int i = 0; i < CAPTURE_SLOTS_MAX; i++) {
        if (t->cap_slots[i].valid && t->cap_slots[i].jpeg_buf) n++;
    }
    return n;
}

static esp_err_t camera_gallery_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    collect_task_t *t = s_ctx.task;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddNumberToObject(root, "total", t->cap_count);
    cJSON_AddNumberToObject(root, "slots", CAPTURE_SLOTS_MAX);
    /* Week 7: 最少保留策略状态 */
    cJSON_AddNumberToObject(root, "retain_limit", t->cap_retain_limit);
    cJSON_AddNumberToObject(root, "retained", capture_retained_count(t));
    cJSON_AddNumberToObject(root, "evicted", t->cap_evicted_count);
    cJSON *arr = cJSON_AddArrayToObject(root, "photos");
    /* 从最新到最旧遍历 */
    for (int k = 0; k < CAPTURE_SLOTS_MAX; k++) {
        int idx = (t->cap_head - 1 - k + CAPTURE_SLOTS_MAX * 2)
                  % CAPTURE_SLOTS_MAX;
        capture_slot_t *s = &t->cap_slots[idx];
        if (!s->valid || !s->jpeg_buf) continue;
        cJSON *p = cJSON_CreateObject();
        cJSON_AddNumberToObject(p, "index", k);
        cJSON_AddStringToObject(p, "file_name", s->file_name);
        cJSON_AddStringToObject(p, "request_id", s->request_id);
        cJSON_AddStringToObject(p, "source", s->source);
        cJSON_AddNumberToObject(p, "task_seq", s->task_seq);
        cJSON_AddNumberToObject(p, "width", s->width);
        cJSON_AddNumberToObject(p, "height", s->height);
        cJSON_AddNumberToObject(p, "size_bytes", (double)s->size_bytes);
        cJSON_AddNumberToObject(p, "captured_ms",
                               (double)(s->captured_us / 1000));
        cJSON_AddBoolToObject(p, "valid", s->valid);
        cJSON_AddBoolToObject(p, "uploaded", s->uploaded);
        /* Week 7: 暴露画面可用性评估结果 */
        cJSON_AddStringToObject(p, "img_status", image_quality_status_name(s->img_status));
        cJSON_AddBoolToObject(p, "usable", s->usable);
        cJSON_AddNumberToObject(p, "mean_luma", s->mean_luma);
        cJSON_AddNumberToObject(p, "contrast", s->contrast);
        cJSON_AddNumberToObject(p, "detail", s->detail);
        cJSON_AddItemToArray(arr, p);
    }
    return send_json(req, root);
}

/* ================================================================
 * Week 7: GET /api/camera/status —— 当前图像采集任务四态
 * ================================================================ */
static esp_err_t camera_status_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    collect_task_t *t = s_ctx.task;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "cap_task_status", capture_task_status_name(t->cap_task_status));
    cJSON_AddStringToObject(root, "last_request_id",
        t->last_cap_request_id[0] ? t->last_cap_request_id : "");
    cJSON_AddNumberToObject(root, "updated_ms",
        t->cap_task_updated_us ? (double)(t->cap_task_updated_us / 1000) : 0);
    cJSON_AddStringToObject(root, "last_img_status",
        image_quality_status_name(t->last_cap_status));
    cJSON_AddBoolToObject(root, "usable", t->last_cap_usable);
    /* Week 7: 质量指标与槽位解耦，清除图像后仍保留最近一次评估结果 */
    cJSON_AddNumberToObject(root, "mean_luma", t->last_cap_mean_luma);
    cJSON_AddNumberToObject(root, "contrast", t->last_cap_contrast);
    cJSON_AddNumberToObject(root, "detail", t->last_cap_detail);
    cJSON_AddNumberToObject(root, "slots", CAPTURE_SLOTS_MAX);
    cJSON_AddNumberToObject(root, "total", t->cap_count);
    cJSON_AddNumberToObject(root, "retain_limit", t->cap_retain_limit);
    cJSON_AddNumberToObject(root, "retained", capture_retained_count(t));
    cJSON_AddNumberToObject(root, "evicted", t->cap_evicted_count);
    return send_json(req, root);
}

/* ================================================================
 * Week 3: GET /api/camera/photo?index=N —— 返回真实 JPEG
 * ================================================================ */
static esp_err_t camera_photo_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    char qbuf[32] = {0};
    int idx = 0;
    if (httpd_req_get_url_query_str(req, qbuf, sizeof(qbuf)) == ESP_OK) {
        char v[8] = {0};
        if (httpd_query_key_value(qbuf, "index", v, sizeof(v)) == ESP_OK)
            idx = atoi(v);
    }
    collect_task_t *t = s_ctx.task;
    int slot = (t->cap_head - 1 - idx + CAPTURE_SLOTS_MAX * 2)
               % CAPTURE_SLOTS_MAX;
    if (idx < 0 || idx >= CAPTURE_SLOTS_MAX ||
        !t->cap_slots[slot].valid || !t->cap_slots[slot].jpeg_buf) {
        httpd_resp_send_err(req, HTTPD_404_NOT_FOUND, "Photo not found");
        return ESP_FAIL;
    }
    httpd_resp_set_type(req, "image/jpeg");
    httpd_resp_set_hdr(req, "Cache-Control", "no-cache");
    httpd_resp_send(req, (const char *)t->cap_slots[slot].jpeg_buf,
                    (int)t->cap_slots[slot].jpeg_len);
    return ESP_OK;
}

/* ================================================================
 * Week 7: GET/POST /api/camera/retention —— 最少保留上限
 * ================================================================ */
static esp_err_t camera_retention_get_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    collect_task_t *t = s_ctx.task;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "policy", "minimal_retention");
    cJSON_AddNumberToObject(root, "limit", t->cap_retain_limit);
    cJSON_AddNumberToObject(root, "max_slots", CAPTURE_SLOTS_MAX);
    cJSON_AddNumberToObject(root, "retained", capture_retained_count(t));
    cJSON_AddNumberToObject(root, "total", t->cap_count);
    cJSON_AddNumberToObject(root, "evicted", t->cap_evicted_count);
    return send_json(req, root);
}

static esp_err_t camera_retention_post_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    char body[128] = {0};
    int recv = httpd_req_recv(req, body, sizeof(body) - 1);
    if (recv <= 0) {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Empty body");
        return ESP_FAIL;
    }
    body[recv] = 0;
    cJSON *in = cJSON_Parse(body);
    if (!in) {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Invalid JSON");
        return ESP_FAIL;
    }
    cJSON *jl = cJSON_GetObjectItem(in, "limit");
    bool has_limit = (jl && cJSON_IsNumber(jl));
    int limit = has_limit ? jl->valueint : 0;
    cJSON_Delete(in);
    if (!has_limit || limit < 1 || limit > CAPTURE_SLOTS_MAX) {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "limit must be 1..9");
        return ESP_FAIL;
    }

    collect_task_t *t = s_ctx.task;
    t->cap_retain_limit = limit;
    capture_retention_apply(t);
    ESP_LOGI(TAG, "[DIAG-RETAIN] limit set to %d, retained=%d",
             limit, capture_retained_count(t));

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "result", "ok");
    cJSON_AddNumberToObject(root, "limit", limit);
    cJSON_AddNumberToObject(root, "retained", capture_retained_count(t));
    cJSON_AddNumberToObject(root, "evicted", t->cap_evicted_count);
    return send_json(req, root);
}

/* ================================================================
 * Week 7: POST /api/camera/clear —— 显式清除已保存图像
 * ================================================================ */
static esp_err_t camera_clear_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    collect_task_t *t = s_ctx.task;
    int cleared = 0;
    for (int i = 0; i < CAPTURE_SLOTS_MAX; i++) {
        capture_slot_t *s = &t->cap_slots[i];
        if (!s->valid && !s->jpeg_buf) continue;
        if (s->jpeg_buf) heap_caps_free(s->jpeg_buf);
        memset(s, 0, sizeof(*s));
        cleared++;
    }
    t->cap_evicted_count += cleared;
    ESP_LOGW(TAG, "[DIAG-RETAIN] explicit clear: cleared=%d retained=%d",
             cleared, capture_retained_count(t));

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "result", "ok");
    cJSON_AddNumberToObject(root, "cleared", cleared);
    cJSON_AddNumberToObject(root, "retained", capture_retained_count(t));
    cJSON_AddNumberToObject(root, "evicted", t->cap_evicted_count);
    return send_json(req, root);
}

/* ================================================================
 * Week 3: GET/POST /api/auto_capture —— 定时自动抓拍配置
 * ================================================================ */
static esp_err_t auto_capture_get_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    auto_capture_cfg_t *ac = &s_ctx.task->auto_cap;
    cJSON *root = cJSON_CreateObject();
    cJSON_AddBoolToObject(root, "enabled", ac->enabled);
    cJSON_AddNumberToObject(root, "interval_s", ac->interval_s);
    cJSON_AddNumberToObject(root, "batch_limit", ac->batch_limit);
    cJSON_AddNumberToObject(root, "batch_count", ac->batch_count);
    return send_json(req, root);
}

static esp_err_t auto_capture_post_handler(httpd_req_t *req)
{
    if (!s_ctx.task) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No task");
        return ESP_FAIL;
    }
    char body[256] = {0};
    int recv = httpd_req_recv(req, body, sizeof(body) - 1);
    if (recv <= 0) {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "");
        return ESP_FAIL;
    }
    body[recv] = 0;
    cJSON *in = cJSON_Parse(body);
    if (!in) {
        httpd_resp_send_err(req, HTTPD_400_BAD_REQUEST, "Invalid JSON");
        return ESP_FAIL;
    }
    auto_capture_cfg_t *ac = &s_ctx.task->auto_cap;
    cJSON *je = cJSON_GetObjectItem(in, "enabled");

    /* Week 7: 课程要求只在请求或教学事件触发后取图，明确禁用定时自动抓拍 */
    if (je && cJSON_IsTrue(je)) {
        cJSON_Delete(in);
        httpd_resp_set_status(req, "400 Bad Request");
        httpd_resp_set_type(req, "application/json; charset=utf-8");
        const char *err_body = "{\"result\":\"error\",\"error\":\"course_policy_disabled\",\"message\":\"课程要求只在请求触发后取图，定时自动抓拍已禁用\"}";
        httpd_resp_send(req, err_body, strlen(err_body));
        return ESP_OK;
    }

    if (je) ac->enabled = false;
    cJSON *ji = cJSON_GetObjectItem(in, "interval_s");
    if (ji) ac->interval_s = ji->valueint;
    cJSON *jb = cJSON_GetObjectItem(in, "batch_limit");
    if (jb) ac->batch_limit = jb->valueint;
    if (ac->interval_s < 2) ac->interval_s = 2;
    if (ac->batch_limit < 1) ac->batch_limit = 10;
    cJSON_Delete(in);
    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "result", "ok");
    cJSON_AddBoolToObject(root, "enabled", ac->enabled);
    cJSON_AddNumberToObject(root, "interval_s", ac->interval_s);
    cJSON_AddNumberToObject(root, "batch_limit", ac->batch_limit);
    return send_json(req, root);
}

/* ================================================================
 * Week 03: GET /api/help/status —— 查询教学测试消息状态
 * ================================================================ */
static esp_err_t help_status_handler(httpd_req_t *req)
{
    if (!s_ctx.help) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No help event");
        return ESP_FAIL;
    }
    help_event_t *h = s_ctx.help;

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "help_id",
        h->help_id[0] ? h->help_id : "");
    cJSON_AddStringToObject(root, "status", help_status_name(h->status));
    cJSON_AddNumberToObject(root, "event_counter", h->event_counter);
    cJSON_AddStringToObject(root, "trigger_button",
        adc_button_name(h->trigger_button));
    cJSON_AddNumberToObject(root, "triggered_at_ms",
        h->triggered_at_us ? (double)h->triggered_at_us / 1000.0 : 0);
    cJSON_AddNumberToObject(root, "sent_at_ms",
        h->sent_at_us ? (double)h->sent_at_us / 1000.0 : 0);
    cJSON_AddBoolToObject(root, "remote_confirmed", h->remote_confirmed);
    cJSON_AddStringToObject(root, "remote_note", h->remote_note);
    cJSON_AddStringToObject(root, "note",
        h->status == HELP_IDLE ? "等待按键触发" :
        h->status == HELP_TRIGGERED ? "按键已触发（本地确认）" :
        h->status == HELP_SENDING ? "正在发送…" :
        h->status == HELP_SENT ? "已发送，等待远端确认" :
        h->status == HELP_REMOTE_RECEIVED ? "远端已确认接收 ✓" :
        h->status == HELP_CANCELLED ? "已取消" :
        h->status == HELP_FAILED ? "发送失败" : "");
    return send_json(req, root);
}

/* ================================================================
 * Week 03: POST /api/help/confirm —— Web 页面确认远端接收
 * ================================================================ */
static esp_err_t help_confirm_handler(httpd_req_t *req)
{
    if (!s_ctx.help) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No help event");
        return ESP_FAIL;
    }
    help_event_t *h = s_ctx.help;

    char body[128] = {0};
    int recv = httpd_req_recv(req, body, sizeof(body) - 1);
    if (recv > 0) body[recv] = 0;
    char note[64] = "web-confirmed";
    if (recv > 0 && body[0] == '{') {
        cJSON *in = cJSON_Parse(body);
        if (in) {
            cJSON *jn = cJSON_GetObjectItem(in, "note");
            if (jn && jn->valuestring)
                snprintf(note, sizeof(note), "%s", jn->valuestring);
            cJSON_Delete(in);
        }
    }

    if (h->status == HELP_SENT || h->status == HELP_SENDING ||
        h->status == HELP_TRIGGERED) {
        help_event_mark_remote_received(h, note);
        ESP_LOGI(TAG, "[W3-REMOTE] received id=%s note=%s",
                 h->help_id, note);
    }

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "help_id", h->help_id);
    cJSON_AddStringToObject(root, "status", help_status_name(h->status));
    cJSON_AddBoolToObject(root, "remote_confirmed", h->remote_confirmed);
    cJSON_AddStringToObject(root, "result",
        h->remote_confirmed ? "confirmed" : "not_confirmed");
    return send_json(req, root);
}

/* ================================================================
 * Week 03: POST /api/help/cancel —— 取消教学测试消息
 * ================================================================ */
static esp_err_t help_cancel_handler(httpd_req_t *req)
{
    if (!s_ctx.help) {
        httpd_resp_send_err(req, HTTPD_500_INTERNAL_SERVER_ERROR, "No help event");
        return ESP_FAIL;
    }
    help_event_t *h = s_ctx.help;

    if (h->status != HELP_IDLE && h->status != HELP_CANCELLED) {
        help_event_cancel(h);
        ESP_LOGI(TAG, "[W3-REMOTE] cancelled id=%s", h->help_id);
    }

    cJSON *root = cJSON_CreateObject();
    cJSON_AddStringToObject(root, "help_id", h->help_id);
    cJSON_AddStringToObject(root, "status", help_status_name(h->status));
    cJSON_AddStringToObject(root, "result", "cancelled");
    return send_json(req, root);
}

/* ================================================================
 * URI Routing
 * ================================================================ */
static const httpd_uri_t uri_root = {
    .uri = "/", .method = HTTP_GET,
    .handler = root_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_favicon = {
    .uri = "/favicon.ico", .method = HTTP_GET,
    .handler = favicon_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_sensor = {
    .uri = "/api/sensor", .method = HTTP_GET,
    .handler = sensor_api_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_collect = {
    .uri = "/api/collect", .method = HTTP_POST,
    .handler = collect_api_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_collect_st = {
    .uri = "/api/collect/status", .method = HTTP_GET,
    .handler = collect_status_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_obs_last = {   /* Week 2: 刷新已存数据（只读） */
    .uri = "/api/observation/last", .method = HTTP_GET,
    .handler = observation_last_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_history = {    /* Week 2: 请求—回执—观测记录 */
    .uri = "/api/collect/history", .method = HTTP_GET,
    .handler = history_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_auto = {       /* Week 2: 周期上报开关 */
    .uri = "/api/auto_refresh", .method = HTTP_POST,
    .handler = auto_refresh_handler, .user_ctx = NULL,
};

/* Week 3: Camera URI routes */
static const httpd_uri_t uri_cam_capture = {
    .uri = "/api/camera/capture", .method = HTTP_POST,
    .handler = camera_capture_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_cam_gallery = {
    .uri = "/api/camera/gallery", .method = HTTP_GET,
    .handler = camera_gallery_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_cam_status = {   /* Week 7: 采集任务四态 */
    .uri = "/api/camera/status", .method = HTTP_GET,
    .handler = camera_status_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_cam_photo = {
    .uri = "/api/camera/photo", .method = HTTP_GET,
    .handler = camera_photo_handler, .user_ctx = NULL,
};
/* Week 7: 最少保留策略与显式清除 */
static const httpd_uri_t uri_cam_retention_get = {
    .uri = "/api/camera/retention", .method = HTTP_GET,
    .handler = camera_retention_get_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_cam_retention_post = {
    .uri = "/api/camera/retention", .method = HTTP_POST,
    .handler = camera_retention_post_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_cam_clear = {
    .uri = "/api/camera/clear", .method = HTTP_POST,
    .handler = camera_clear_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_auto_cap_get = {
    .uri = "/api/auto_capture", .method = HTTP_GET,
    .handler = auto_capture_get_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_auto_cap_post = {
    .uri = "/api/auto_capture", .method = HTTP_POST,
    .handler = auto_capture_post_handler, .user_ctx = NULL,
};

/* Week 3: Help event URI routes */
static const httpd_uri_t uri_help_status = {
    .uri = "/api/help/status", .method = HTTP_GET,
    .handler = help_status_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_help_confirm = {
    .uri = "/api/help/confirm", .method = HTTP_POST,
    .handler = help_confirm_handler, .user_ctx = NULL,
};
static const httpd_uri_t uri_help_cancel = {
    .uri = "/api/help/cancel", .method = HTTP_POST,
    .handler = help_cancel_handler, .user_ctx = NULL,
};

/* ================================================================
 * Public API
 * ================================================================ */
esp_err_t http_server_start(const sensor_ctx_t *ctx)
{
    if (!ctx) return ESP_ERR_INVALID_ARG;
    s_ctx = *ctx;
    if (s_ctx.task) {
        s_ctx.task->status = COLLECT_IDLE;
        s_ctx.task->request_id[0] = '\0';
        s_ctx.task->auto_refresh = true;
        s_ctx.task->deadline_us = 0;
        s_ctx.task->received_at_us = 0;
    }
    httpd_config_t config = HTTPD_DEFAULT_CONFIG();
    config.lru_purge_enable = true;
    /* Week 7: 基础 14 + help 3 + 保留/清除 3，留足余量 */
    config.max_uri_handlers = 24;
    esp_err_t ret = httpd_start(&s_server, &config);
    if (ret != ESP_OK) { ESP_LOGE(TAG, "HTTP start fail"); return ret; }
    httpd_register_uri_handler(s_server, &uri_root);
    httpd_register_uri_handler(s_server, &uri_favicon);
    httpd_register_uri_handler(s_server, &uri_sensor);
    httpd_register_uri_handler(s_server, &uri_collect);
    httpd_register_uri_handler(s_server, &uri_collect_st);
    httpd_register_uri_handler(s_server, &uri_obs_last);
    httpd_register_uri_handler(s_server, &uri_history);
    httpd_register_uri_handler(s_server, &uri_auto);
    httpd_register_uri_handler(s_server, &uri_cam_capture);
    httpd_register_uri_handler(s_server, &uri_cam_gallery);
    httpd_register_uri_handler(s_server, &uri_cam_status);
    httpd_register_uri_handler(s_server, &uri_cam_photo);
    httpd_register_uri_handler(s_server, &uri_cam_retention_get);
    httpd_register_uri_handler(s_server, &uri_cam_retention_post);
    httpd_register_uri_handler(s_server, &uri_cam_clear);
    httpd_register_uri_handler(s_server, &uri_auto_cap_get);
    httpd_register_uri_handler(s_server, &uri_auto_cap_post);
    if (s_ctx.help) {
        httpd_register_uri_handler(s_server, &uri_help_status);
        httpd_register_uri_handler(s_server, &uri_help_confirm);
        httpd_register_uri_handler(s_server, &uri_help_cancel);
    }
    if (s_ctx.task) {
        s_ctx.task->capture_camera = false;
        s_ctx.task->cap_count = 0;
        s_ctx.task->cap_head = 0;
    }
    ESP_LOGI(TAG, "HTTP ready (Week 2: +collect/status) Week 3: +camera port %d",
             config.server_port);
    return ESP_OK;
}

void http_server_stop(void)
{
    if (s_server) { httpd_stop(s_server); s_server = NULL; }
}
