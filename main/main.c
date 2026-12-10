/**
 * @file main.c
 * @brief 第1-2周：传感数据采集与 Web 展示 + 远程采集指令
 *
 * ESP32-S3-EYE v2.2 + SUB v1.1
 * - QMA6100P 三轴加速度计 (I2C: SDA=GPIO4, SCL=GPIO5, addr=0x12)
 * - ADC 按键检测 (GPIO1 / ADC1_CH0)
 * - Wi-Fi STA 连接
 * - HTTP 服务器 + Web 仪表盘 (500ms 刷新)
 * - Week 2: 手动采集指令 + request_id 追踪 + 任务状态反馈
 *
 * 初始化顺序: UART → PSRAM → I2C(QMA6100P) → ADC → LED → Wi-Fi → HTTP
 */

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_system.h"
#include "esp_log.h"
#include "esp_psram.h"
#include "esp_timer.h"
#include "nvs_flash.h"
#include "driver/i2c_master.h"
#include "driver/gpio.h"
#include "esp_mac.h"
#include <string.h>

#include "qma6100p.h"
#include "adc_button.h"
#include "wifi_app.h"
#include "http_server.h"
#include "vps_uplink.h"
#include "camera_app.h"
#include "image_quality.h"
#include "esp_heap_caps.h"
#include "help_event.h"
#include "help_uplink.h"
#include "voice_button.h"

static const char *TAG = "MAIN";

/* ---- 硬件引脚定义 ---- */
#define I2C_SDA_GPIO        GPIO_NUM_4
#define I2C_SCL_GPIO        GPIO_NUM_5
#define QMA6100P_I2C_ADDR   0x12
#define CAM_PWDN_GPIO       GPIO_NUM_42  /* 摄像头/传感器电源使能 */

#define LED_GPIO            GPIO_NUM_38
#define MODULE_PWR_LED      GPIO_NUM_3

#define DEVICE_ID           "esp32s3-eye-wk01"

/* ================================================================
 * PSRAM 测试
 * ================================================================ */
static void psram_test(void)
{
    size_t psram_size = esp_psram_get_size();
    ESP_LOGI(TAG, "PSRAM size: %d bytes", (int)psram_size);
    if (psram_size > 0) {
        void *ptr = heap_caps_malloc(1024, MALLOC_CAP_SPIRAM);
        if (ptr) {
            memset(ptr, 0xA5, 1024);
            ESP_LOGI(TAG, "PSRAM test: PASS");
            free(ptr);
        } else {
            ESP_LOGW(TAG, "PSRAM alloc failed");
        }
    }
}

/* ================================================================
 * LED 测试 (GPIO38 RGB LED + GPIO3 模组电源 LED)
 * ================================================================ */
static void led_test(void)
{
    gpio_config_t led_cfg = {
        .pin_bit_mask = BIT64(LED_GPIO),
        .mode         = GPIO_MODE_OUTPUT,
        .pull_up_en   = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type    = GPIO_INTR_DISABLE,
    };
    gpio_config(&led_cfg);
    gpio_set_level(LED_GPIO, 1);

    gpio_config_t pwr_cfg = {
        .pin_bit_mask = BIT64(MODULE_PWR_LED),
        .mode         = GPIO_MODE_OUTPUT_OD,
        .pull_up_en   = GPIO_PULLUP_DISABLE,
        .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type    = GPIO_INTR_DISABLE,
    };
    gpio_config(&pwr_cfg);
    gpio_set_level(MODULE_PWR_LED, 1);

    for (int i = 0; i < 3; i++) {
        gpio_set_level(LED_GPIO, 0);
        gpio_set_level(MODULE_PWR_LED, 0);
        vTaskDelay(pdMS_TO_TICKS(150));
        gpio_set_level(LED_GPIO, 1);
        gpio_set_level(MODULE_PWR_LED, 1);
        vTaskDelay(pdMS_TO_TICKS(150));
    }
    ESP_LOGI(TAG, "LED test: PASS");
}

/* ================================================================
 * I2C 总线初始化
 * ================================================================ */
static esp_err_t i2c_bus_init(i2c_master_bus_handle_t *bus_handle)
{
    i2c_master_bus_config_t bus_cfg = {
        .clk_source    = I2C_CLK_SRC_DEFAULT,
        .i2c_port      = I2C_NUM_0,
        .scl_io_num    = I2C_SCL_GPIO,
        .sda_io_num    = I2C_SDA_GPIO,
        .flags.enable_internal_pullup = true,
    };
    return i2c_new_master_bus(&bus_cfg, bus_handle);
}

/* ================================================================
 * Week 2: 观测与记录工具
 *   已存观测（板上缓存）＝第 1 周"已存数据"；请求记录＝请求→回执→新观测
 * ================================================================ */

/** @brief 传感源说明（随界面显示，避免用型号推测单位） */
#define SENSOR_SRC  "QMA6100P 三轴加速度 (mg, I2C 0x12)"

/** @brief 相对时间（ms since boot）——板端无可靠墙钟，统一相对时间轴 */
static int64_t ms_since_boot(void)
{
    return esp_timer_get_time() / 1000;
}

/**
 * @brief 保存一条"已存观测"（板上缓存）
 *
 * 只有真实传感器读取成功时才调用本函数，因此观测序号 seq +1 即代表
 * "板端又完成了一次真实采集"，用于在页面上证明不是重显旧值。
 *
 * @param[in] t      任务上下文
 * @param[in] src    来源：OBS_SOURCE_LIVE（手动指令）/ OBS_SOURCE_CADENCE（周期采样）
 * @param[in] req_id 关联请求号（证明观测属于哪一次请求）
 */
static void save_observation(collect_task_t *t, const char *src,
                             const char *req_id, int x, int y, int z,
                             const char *btn)
{
    t->obs_seq++;
    observation_t *o = &t->last;
    o->valid = true;
    snprintf(o->record_id, sizeof(o->record_id), "obs-%05d", t->obs_seq);
    snprintf(o->request_id, sizeof(o->request_id), "%s", req_id);
    snprintf(o->source, sizeof(o->source), "%s", src);
    o->seq = t->obs_seq;
    o->accel_x = x;
    o->accel_y = y;
    o->accel_z = z;
    snprintf(o->button, sizeof(o->button), "%s", btn);
    o->observed_ms = ms_since_boot();   /* 采集时间（相对） */
    o->received_ms = o->observed_ms;    /* 板端"服务端"与设备同一时钟 */

    /* 真实采集才上行；刷新已存数据不会走到这里 */
    vps_uplink_report_observation(o);
}

/**
 * @brief 写入一条请求记录：请求 → 设备回执 → 新观测
 *
 * 超时/失败也写记录，但 has_observation=false，绝不把旧观测改标为本次完成。
 */
static void push_record(collect_task_t *t)
{
    int i = t->record_head;
    collect_record_t *r = &t->records[i];
    memset(r, 0, sizeof(*r));
    snprintf(r->request_id, sizeof(r->request_id), "%s", t->request_id);
    snprintf(r->status, sizeof(r->status), "%s",
             t->status == COLLECT_COMPLETED ? "completed" :
             t->status == COLLECT_TIMEOUT   ? "timeout"   : "failed");
    r->submitted_ms = (int)(t->submitted_at_us / 1000);
    r->received_ms  = t->received_at_us ? (int)(t->received_at_us / 1000) : -1;
    r->completed_ms = (int)(t->completed_at_us / 1000);
    r->elapsed_ms   = r->completed_ms - r->submitted_ms;

    /* 只有"新观测确实关联本次请求号"才认为带回结果 */
    bool linked = (t->status == COLLECT_COMPLETED) && t->last.valid &&
                  strcmp(t->last.request_id, t->request_id) == 0;
    r->has_observation = linked;
    if (linked) {
        snprintf(r->source, sizeof(r->source), "%s", t->last.source);
        r->seq = t->last.seq;
        r->accel_x = t->last.accel_x;
        r->accel_y = t->last.accel_y;
        r->accel_z = t->last.accel_z;
        snprintf(r->button, sizeof(r->button), "%s", t->last.button);
    } else {
        snprintf(r->source, sizeof(r->source), "%s", OBS_SOURCE_NONE);
        r->seq = 0;
    }
    t->record_head = (i + 1) % COLLECT_RECORD_MAX;
    if (t->record_count < COLLECT_RECORD_MAX) t->record_count++;
}

/* ================================================================
 * Week 7: 最少保留策略——只保留最近 N 张图像
 * ================================================================ */
void capture_retention_apply(collect_task_t *t)
{
    if (!t) return;

    int limit = t->cap_retain_limit;
    if (limit < 1) limit = 1;
    if (limit > CAPTURE_SLOTS_MAX) limit = CAPTURE_SLOTS_MAX;

    int retained = 0;
    for (int i = 0; i < CAPTURE_SLOTS_MAX; i++) {
        if (t->cap_slots[i].valid && t->cap_slots[i].jpeg_buf) retained++;
    }

    /* 从环形缓冲最旧的一端释放，直到只剩 limit 张 */
    for (int k = CAPTURE_SLOTS_MAX - 1; k >= 0 && retained > limit; k--) {
        int idx = (t->cap_head - 1 - k + CAPTURE_SLOTS_MAX * 2)
                  % CAPTURE_SLOTS_MAX;
        capture_slot_t *s = &t->cap_slots[idx];
        if (!s->valid || !s->jpeg_buf) continue;
        ESP_LOGW(TAG, "[DIAG-RETAIN] evict file=%s req=%s limit=%d retained=%d",
                 s->file_name, s->request_id, limit, retained - 1);
        heap_caps_free(s->jpeg_buf);
        s->jpeg_buf = NULL;
        s->jpeg_len = 0;
        s->valid = false;
        t->cap_evicted_count++;
        retained--;
    }
}

/* ================================================================
 * Week 3: 保存摄像头抓拍到照片槽位（环形缓冲）
 * ================================================================ */
static void save_capture_slot(collect_task_t *t, camera_frame_t *f,
                               const char *source)
{
    if (!t || !f || !f->buf) {
        ESP_LOGE(TAG, "[DIAG-CAP] save_capture_slot: invalid args t=%p f=%p f->buf=%p",
                 (void*)t, (void*)f, f ? (void*)f->buf : NULL);
        return;
    }
    int idx = t->cap_head % CAPTURE_SLOTS_MAX;
    capture_slot_t *s = &t->cap_slots[idx];
    ESP_LOGI(TAG, "[DIAG-CAP] save begin: slot=%d req=%s source=%s size=%zu",
             idx, t->request_id, source, f->len);

    /* 释放旧缓冲区 */
    if (s->jpeg_buf) {
        ESP_LOGI(TAG, "[DIAG-CAP] freeing old jpeg_buf at %p (%zu bytes)",
                 (void*)s->jpeg_buf, s->jpeg_len);
        heap_caps_free(s->jpeg_buf);
        s->jpeg_buf = NULL;
    }

    /* 拷贝 JPEG 数据 (PSRAM) */
    s->jpeg_buf = (uint8_t *)heap_caps_malloc(f->len,
        MALLOC_CAP_SPIRAM | MALLOC_CAP_8BIT);
    if (!s->jpeg_buf) {
        ESP_LOGE(TAG, "[DIAG-CAP] OOM saving capture slot (needed %zu bytes)", f->len);
        return;
    }
    ESP_LOGI(TAG, "[DIAG-CAP] heap_caps_malloc OK: new jpeg_buf at %p", (void*)s->jpeg_buf);
    memcpy(s->jpeg_buf, f->buf, f->len);
    s->jpeg_len = f->len;
    s->width    = f->width;
    s->height   = f->height;
    s->size_bytes = f->len;
    s->captured_us = f->timestamp_us;
    s->valid    = true;
    s->uploaded = false;
    s->task_seq = t->task_seq;
    snprintf(s->request_id, sizeof(s->request_id), "%s", t->request_id);
    snprintf(s->source, sizeof(s->source), "%s", source);
    snprintf(s->file_name, sizeof(s->file_name), "cap-%05d.jpg",
             t->cap_count + 1);
    snprintf(t->last_cap_request_id, sizeof(t->last_cap_request_id),
             "%s", t->request_id);

    /* Week 7: 对本次 JPEG 做画面可用性评估，结果写入槽位 */
    image_quality_t q = {0};
    image_quality_assess(s->jpeg_buf, s->jpeg_len, &q);
    s->img_status = q.status;
    s->usable     = q.usable;
    s->mean_luma  = q.mean_luma;
    s->contrast   = q.contrast;
    s->detail     = q.detail;

    t->last_cap_status  = q.status;
    t->last_cap_usable  = q.usable;
    t->last_cap_mean_luma = q.mean_luma;
    t->last_cap_contrast  = q.contrast;
    t->last_cap_detail    = q.detail;

    /* Week 7: 设置图像采集任务四态 */
    t->cap_task_status = (q.status == IMG_STATUS_OK) ? CAPTURE_TASK_OK
                                                     : CAPTURE_TASK_UNUSABLE;
    t->cap_task_updated_us = esp_timer_get_time();

    t->cap_head++;
    t->cap_count++;
    ESP_LOGI(TAG, "[DIAG-CAP] save done: #%d file=%s req=%s %dx%d %d bytes "
             "img_status=%s usable=%d cap_task_status=%s cap_head=%d cap_count=%d",
             t->cap_count, s->file_name, s->request_id,
             s->width, s->height, (int)s->size_bytes,
             image_quality_status_name(s->img_status), (int)s->usable,
             capture_task_status_name(t->cap_task_status),
             t->cap_head, t->cap_count);
    ESP_LOGI(TAG, "[DIAG-CAP] quality: mean_luma=%.2f contrast=%.2f detail=%.2f score=%.3f",
             s->mean_luma, s->contrast, s->detail, q.score);

    /* Week 7: 最少保留——超出上限的旧图像立即释放 */
    capture_retention_apply(t);
}

/* ================================================================
 * 主入口
 * ================================================================ */
void app_main(void)
{
    ESP_LOGI(TAG, "Week 1-2: Sensor Data + Remote Collect");
    ESP_LOGI(TAG, "ESP32-S3-EYE v2.2 / SUB v1.1");

    /* NVS */
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES ||
        ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        nvs_flash_erase();
        nvs_flash_init();
    }

    /* 按顺序初始化: PSRAM → LED → I2C → QMA6100P → ADC → Wi-Fi → HTTP */
    psram_test();
    led_test();

    /* 使能摄像头电源域（QMA6100P 共享供电） */
    gpio_set_direction(CAM_PWDN_GPIO, GPIO_MODE_OUTPUT);
    gpio_set_level(CAM_PWDN_GPIO, 0);  /* 拉低使能 */
    ESP_LOGI(TAG, "Camera power enabled (GPIO42=0)");

    /* I2C 总线 */
    i2c_master_bus_handle_t i2c_bus = NULL;
    ESP_ERROR_CHECK(i2c_bus_init(&i2c_bus));

    /* QMA6100P */
    qma6100p_handle_t imu = NULL;
    ret = qma6100p_create(i2c_bus, QMA6100P_I2C_ADDR, &imu);
    if (ret != ESP_OK) {
        ESP_LOGW(TAG, "QMA6100P not found at 0x12, trying 0x13...");
        ret = qma6100p_create(i2c_bus, 0x13, &imu);
    }
    if (ret == ESP_OK && imu) {
        uint8_t devid;
        ret = qma6100p_get_deviceid(imu, &devid);
        ESP_LOGI(TAG, "QMA6100P CHIP_ID=0x%02X", devid);
        if (ret != ESP_OK || devid != 0x90) {
            ESP_LOGE(TAG, "QMA6100P wrong chip (ret=0x%X devid=0x%02X)", ret, devid);
            imu = NULL;
        }
        if (imu) {
            uint8_t diag_pre[4];
            qma6100p_read_reg(imu, 0x10, &diag_pre[0], 1);
            qma6100p_read_reg(imu, 0x11, &diag_pre[1], 1);
            qma6100p_read_reg(imu, 0x0F, &diag_pre[2], 1);
            qma6100p_read_reg(imu, 0x00, &diag_pre[3], 1);
            ESP_LOGI(TAG, "[DIAG] PRE-INIT: 00=%02X 0F=%02X 10=%02X 11=%02X(MODE=%s)",
                     diag_pre[3], diag_pre[2], diag_pre[0], diag_pre[1],
                     (diag_pre[1] & 0x80) ? "ACTIVE" : "STANDBY");

            esp_err_t wake_ret = qma6100p_wake_up(imu);
            if (wake_ret != ESP_OK) {
                ESP_LOGE(TAG, "INIT failed: 0x%X", wake_ret);
                imu = NULL;
            } else {
                vTaskDelay(pdMS_TO_TICKS(10));

                uint8_t diag_post[4];
                qma6100p_read_reg(imu, 0x00, &diag_post[0], 1);
                qma6100p_read_reg(imu, 0x0F, &diag_post[1], 1);
                qma6100p_read_reg(imu, 0x10, &diag_post[2], 1);
                qma6100p_read_reg(imu, 0x11, &diag_post[3], 1);
                ESP_LOGI(TAG, "[DIAG] POST-INIT: 00=%02X 0F=%02X 10=%02X 11=%02X(MODE=%s)",
                         diag_post[0], diag_post[1], diag_post[2], diag_post[3],
                         (diag_post[3] & 0x80) ? "ACTIVE" : "STANDBY");

                if (!(diag_post[3] & 0x80)) {
                    ESP_LOGE(TAG, "FATAL: MODE=STANDBY after init!");
                    imu = NULL;
                } else {
                    ESP_LOGI(TAG, "QMA6100P ready — MODE = ACTIVE ✓");
                }
            }
        }
    } else {
        ESP_LOGW(TAG, "QMA6100P not found");
    }

    /* Camera (OV2640) init — Week 3 */
    camera_handle_t cam_handle = NULL;
    {
        esp_err_t cam_ret = camera_app_init(&cam_handle);
        if (cam_ret != ESP_OK) {
            ESP_LOGW(TAG, "Camera init failed: 0x%X — camera features disabled", cam_ret);
            cam_handle = NULL;
        } else {
            ESP_LOGI(TAG, "Camera (OV2640) ready ✓");
        }
    }

    /* ADC 按键 */
    adc_button_handle_t btn_handle = NULL;
    ret = adc_button_init(&btn_handle);
    if (ret != ESP_OK) ESP_LOGW(TAG, "ADC btn init failed");

    /* Wi-Fi */
    ESP_LOGI(TAG, "Connecting Wi-Fi...");
    ret = wifi_app_init();
    if (ret != ESP_OK) ESP_LOGE(TAG, "Wi-Fi FAILED! Check SSID/password.");

    /* Week 03: 教学测试消息 — 按键触发与物理反馈 */
    static help_event_t help_event;
    help_event_init(&help_event);
    help_button_service_start(btn_handle); /* 启动独立 30Hz 按键扫描任务 */
    help_uplink_start();                    /* 启动异步 VPS 上行推送任务 */

    /* Week 05 Step 2B: 语音控制（PLAY 按键 → PC 录音控制接口）
     * - 未配置 CONFIG_VOICE_PC_URL 时功能关闭（不创建任务/队列）并打印明确提示，
     *   PLAY 按键保持 Week 03 教学测试事件行为；
     * - 已配置时 PLAY 专用于开始/结束录音（按键路由见主循环按键处理段）。 */
    esp_err_t voice_ret = voice_button_start();
    if (voice_ret != ESP_OK) {
        ESP_LOGW(TAG, "语音控制未启用 (voice_button_start=0x%X)：PLAY 按键保持 Week 03 行为",
                 voice_ret);
    }

    /* HTTP 服务器 — Week 2: 加入采集任务上下文 */
    static collect_task_t collect_task = {0};
    collect_task.auto_refresh = true;              /* 默认开启周期上报 */
    collect_task.cap_retain_limit = CAPTURE_RETAIN_DEFAULT; /* Week 7: 最少保留默认上限 */
    collect_task.status = COLLECT_IDLE;
    snprintf(collect_task.last.source, sizeof(collect_task.last.source),
             "%s", OBS_SOURCE_NONE);
    sensor_ctx_t ctx = {
        .imu = imu, .btn = btn_handle,
        .device_id = DEVICE_ID, .sensor_src = SENSOR_SRC,
        .task = &collect_task,
        .cam = cam_handle,
        .help = &help_event,
    };

    http_server_start(&ctx);

    /* Week 01/02: 开发板直接向课程 VPS 上报观测与状态（未配置则不启动） */
    vps_uplink_start();

    /* Camera auto-capture defaults */
    collect_task.auto_cap.enabled = false;
    collect_task.auto_cap.interval_s = 10;
    collect_task.auto_cap.batch_limit = 100;
    collect_task.capture_camera = false;
    collect_task.cap_task_status = CAPTURE_TASK_IDLE;
    collect_task.cap_task_updated_us = 0;

    ESP_LOGI(TAG, "READY! Open http://%s/ in browser (Week 2: +collect)", wifi_app_get_ip());

    /* 主循环 — Week 1 周期上报 + Week 2 采集任务处理 */
    qma6100p_acce_value_t accel;
    int diag_cnt = 0;
    bool cadence_was_on = collect_task.auto_refresh;
    while (1) {
        int64_t now_us = esp_timer_get_time();

        /* ---- 周期上报开关变化留证（串口可核对） ---- */
        if (collect_task.auto_refresh != cadence_was_on) {
            cadence_was_on = collect_task.auto_refresh;
            ESP_LOGI(TAG, "[CADENCE] 周期上报 %s",
                     cadence_was_on ? "已恢复：板端恢复每 1s 采样"
                                    : "已暂停：板端停止周期采样，命令通道保持可用");
        }

        /* ---- 完成条件判定：受理后 COLLECT_TIMEOUT_MS 内未拿到设备结果 ----
         * 超时只说明"暂未收到设备结果"，不代表硬件故障；
         * 超时后本次请求关闭（不再接受迟到结果），旧观测不会被改标为本次完成。*/
        if ((collect_task.status == COLLECT_SUBMITTED ||
             collect_task.status == COLLECT_RECEIVED) &&
            collect_task.deadline_us > 0 && now_us > collect_task.deadline_us) {
            ESP_LOGW(TAG, "[DIAG-TASK] TIMEOUT req=%s status=%d", collect_task.request_id, (int)collect_task.status);
            ESP_LOGW(TAG, "[DIAG-TASK] TIMEOUT deadline=%lld now=%lld", (long long)collect_task.deadline_us, (long long)now_us);
            collect_task.status = COLLECT_TIMEOUT;
            collect_task.completed_at_us = now_us;
            ESP_LOGW(TAG, "[DIAG-TASK] TIMEOUT: %s — 未收到设备结果（不等于硬件故障）",
                     collect_task.request_id);
            push_record(&collect_task);
        }

        /* ---- Week 2: 处理手动采集任务 ---- */
        if (collect_task.status == COLLECT_SUBMITTED) {
            /* 设备已接收指令：登记回执时间，状态进入 RECEIVED */
            ESP_LOGI(TAG, "[DIAG-TASK] SUBMITTED→RECEIVED: req=%s task_seq=%d", collect_task.request_id, collect_task.task_seq);
            collect_task.received_at_us = esp_timer_get_time();
            collect_task.status = COLLECT_RECEIVED;
            ESP_LOGI(TAG, "[DIAG-TASK] Received: %s (设备已接收，开始执行)",
                     collect_task.request_id);
            vTaskDelay(pdMS_TO_TICKS(50));
        }

        if (collect_task.status == COLLECT_RECEIVED) {
            ESP_LOGI(TAG, "[DIAG-TASK] RECEIVED→EXECUTE: req=%s capture_camera=%d", collect_task.request_id, (int)collect_task.capture_camera);
            /* 执行一次真实传感器读取（这就是"新采集"） */
            char btn_name[16] = "NONE";
            if (btn_handle)
                snprintf(btn_name, sizeof(btn_name), "%s",
                         adc_button_name(adc_button_read(btn_handle)));

            int x = 0, y = 0, z = 0;
            bool read_ok = false;
            if (imu && qma6100p_get_acce(imu, &accel) == ESP_OK) {
                x = (int)(accel.acce_x * 1000);
                y = (int)(accel.acce_y * 1000);
                z = (int)(accel.acce_z * 1000);
                read_ok = true;
            }
            collect_task.accel_x = x;
            collect_task.accel_y = y;
            collect_task.accel_z = z;
            snprintf(collect_task.button, sizeof(collect_task.button), "%s", btn_name);
            collect_task.completed_at_us = esp_timer_get_time();

            if (read_ok) {
                collect_task.status = COLLECT_COMPLETED;
                ESP_LOGI(TAG, "[DIAG-TASK] RECEIVED→COMPLETED: req=%s sensor OK", collect_task.request_id);
                /* 只有真实读取成功才写入"已存观测"，并与本次请求号关联 */
                save_observation(&collect_task, OBS_SOURCE_LIVE,
                                 collect_task.request_id, x, y, z, btn_name);
                ESP_LOGI(TAG, "[DIAG-TASK] Completed: %s X=%d Y=%d Z=%d → %s (seq=%d)",
                         collect_task.request_id, x, y, z,
                         collect_task.last.record_id, collect_task.last.seq);
            } else {
                collect_task.status = COLLECT_FAILED;
                ESP_LOGW(TAG, "[DIAG-TASK] RECEIVED→FAILED: %s", collect_task.request_id);
            }
            push_record(&collect_task);

            /* ---- Week 3: Camera capture (if requested) ---- */
            if (collect_task.capture_camera && cam_handle) {
                collect_task.cap_task_status = CAPTURE_TASK_CAPTURING;
                collect_task.cap_task_updated_us = esp_timer_get_time();
                ESP_LOGI(TAG, "[DIAG-CAP] status=%s (capturing) req=%s",
                         capture_task_status_name(collect_task.cap_task_status),
                         collect_task.request_id);
                ESP_LOGI(TAG, "[DIAG-CAM] >>> START capture_camera=true req=%s", collect_task.request_id);
                /* ---- heap before capture ---- */
                ESP_LOGI(TAG, "[DIAG-HEAP] before cap: free_8bit=%u free_spiram=%u",
                         heap_caps_get_free_size(MALLOC_CAP_8BIT),
                         heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
                /* give I2C bus time to recover from sensor read */
                vTaskDelay(pdMS_TO_TICKS(150));
                camera_frame_t frame = {0};
                ESP_LOGI(TAG, "[DIAG-CAM] calling camera_app_capture for %s", collect_task.request_id);
                esp_err_t cap_ret = camera_app_capture(cam_handle, &frame);
                if (cap_ret == ESP_OK) {
                    ESP_LOGI(TAG, "[DIAG-CAM] camera_app_capture OK: %d bytes, calling save_capture_slot", (int)frame.len);
                    save_capture_slot(&collect_task, &frame, "manual");
                    ESP_LOGI(TAG, "[DIAG-CAM] save_capture_slot returned, releasing frame");
                    camera_app_release_frame(cam_handle, &frame);
                    ESP_LOGI(TAG, "[DIAG-CAM] Camera captured OK: %d bytes", (int)frame.len);
                } else {
                    ESP_LOGW(TAG, "[DIAG-CAM] camera_app_capture FAILED ret=0x%X for %s", cap_ret, collect_task.request_id);
                    collect_task.last_cap_status = IMG_STATUS_INVALID;
                    collect_task.last_cap_usable = false;
                    collect_task.last_cap_mean_luma = 0.0f;
                    collect_task.last_cap_contrast  = 0.0f;
                    collect_task.last_cap_detail    = 0.0f;
                    collect_task.cap_task_status = CAPTURE_TASK_FAILED;
                    collect_task.cap_task_updated_us = esp_timer_get_time();
                    ESP_LOGW(TAG, "[DIAG-CAP] status=%s (failed) req=%s",
                             capture_task_status_name(collect_task.cap_task_status),
                             collect_task.request_id);
                }
                ESP_LOGI(TAG, "[DIAG-CAM] clearing capture_camera flag");
                collect_task.capture_camera = false;
                ESP_LOGI(TAG, "[DIAG-CAM] <<< DONE capture_camera now=%d", (int)collect_task.capture_camera);
                /* ---- heap after capture ---- */
                ESP_LOGI(TAG, "[DIAG-HEAP] after cap: free_8bit=%u free_spiram=%u",
                         heap_caps_get_free_size(MALLOC_CAP_8BIT),
                         heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
            } else if (collect_task.capture_camera && !cam_handle) {
                ESP_LOGW(TAG, "[DIAG-CAM] SKIP: capture_camera=true but cam_handle=NULL");
                collect_task.last_cap_status = IMG_STATUS_INVALID;
                collect_task.last_cap_usable = false;
                collect_task.last_cap_mean_luma = 0.0f;
                collect_task.last_cap_contrast  = 0.0f;
                collect_task.last_cap_detail    = 0.0f;
                collect_task.cap_task_status = CAPTURE_TASK_FAILED;
                collect_task.cap_task_updated_us = esp_timer_get_time();
                ESP_LOGW(TAG, "[DIAG-CAP] status=%s (failed, cam_handle=NULL) req=%s",
                         capture_task_status_name(collect_task.cap_task_status),
                         collect_task.request_id);
                collect_task.capture_camera = false;
            }
            /* 任务完成，复位状态 */
            ESP_LOGI(TAG, "[DIAG-TASK] COMPLETED/FAILED→IDLE: req=%s", collect_task.request_id);
            collect_task.status = COLLECT_IDLE;
            ESP_LOGI(TAG, "[DIAG-TASK] status now IDLE, deadline=%lld", (long long)collect_task.deadline_us);
        }

        /* ---- Week 1 保留：周期上报（板端每 1s 采样一次并保存观测）----
         * 暂停后不再更新已存观测，旧观测保留原采集时间（数据陈旧 ≠ 硬件故障）。*/
        if (collect_task.auto_refresh &&
            collect_task.status != COLLECT_SUBMITTED &&
            collect_task.status != COLLECT_RECEIVED) {
            if (imu && qma6100p_get_acce(imu, &accel) == ESP_OK) {
                char btn_name[16] = "NONE";
                if (btn_handle)
                    snprintf(btn_name, sizeof(btn_name), "%s",
                             adc_button_name(adc_button_read(btn_handle)));
                int x = (int)(accel.acce_x * 1000);
                int y = (int)(accel.acce_y * 1000);
                int z = (int)(accel.acce_z * 1000);
                save_observation(&collect_task, OBS_SOURCE_CADENCE,
                                 OBS_REQ_CADENCE, x, y, z, btn_name);
                collect_task.poll_count++;
                ESP_LOGI(TAG, "IMU(cadence #%d %s): X=%6d Y=%6d Z=%6d mg",
                         collect_task.poll_count, collect_task.last.record_id,
                         x, y, z);
            }
        }

        /* ---- Week 3: 定时自动抓拍 ----
         * Week 7: 课程要求只在请求或教学事件触发后取图，定时自动抓拍已禁用。
         * 保留代码结构，并加运行期守卫：即使 enabled 意外为 true 也不执行抓拍。 */
        if (collect_task.auto_cap.enabled) {
            static bool auto_cap_disabled_warned = false;
            if (!auto_cap_disabled_warned) {
                ESP_LOGW(TAG, "[DIAG-AUTO-CAP] 课程要求只在请求触发后取图，定时自动抓拍已禁用");
                auto_cap_disabled_warned = true;
            }
        }
        bool auto_capture_allowed = false; /* Week 7: 运行期守卫，明确禁用 */
        if (collect_task.auto_cap.enabled && auto_capture_allowed && cam_handle &&
            !collect_task.capture_camera &&
            collect_task.status == COLLECT_IDLE) {
            int64_t now = esp_timer_get_time();
            if (collect_task.auto_cap.last_capture_us == 0 ||
                (now - collect_task.auto_cap.last_capture_us) >=
                collect_task.auto_cap.interval_s * 1000000LL) {
                bool limit_ok = (collect_task.auto_cap.batch_limit == 0 ||
                    collect_task.auto_cap.batch_count <
                    collect_task.auto_cap.batch_limit);
                if (limit_ok) {
                    camera_frame_t frame = {0};
                    if (camera_app_capture(cam_handle, &frame) == ESP_OK) {
                        char saved_req[32];
                        strncpy(saved_req, collect_task.request_id,
                                sizeof(saved_req) - 1);
                        int saved_seq = collect_task.task_seq;
                        snprintf(collect_task.request_id,
                                 sizeof(collect_task.request_id),
                                 "acap-%d", collect_task.auto_cap.batch_count + 1);
                        collect_task.task_seq = collect_task.auto_cap.batch_count + 1;
                        save_capture_slot(&collect_task, &frame, "auto");
                        strncpy(collect_task.request_id, saved_req,
                                sizeof(collect_task.request_id) - 1);
                        collect_task.task_seq = saved_seq;
                        camera_app_release_frame(cam_handle, &frame);
                        collect_task.auto_cap.batch_count++;
                        ESP_LOGI(TAG, "[AUTO-CAP] Captured #%d (%s)",
                                 collect_task.auto_cap.batch_count,
                                 collect_task.last_cap_request_id);
                    }
                }
                collect_task.auto_cap.last_capture_us = now;
            }
        }

        /* ---- DIAG: read status registers (reduced frequency) ---- */
        if (imu && diag_cnt % 10 == 0) {
            uint8_t sts[6];
            qma6100p_read_reg(imu, 0x09, &sts[0], 1);
            qma6100p_read_reg(imu, 0x0A, &sts[1], 1);
            qma6100p_read_reg(imu, 0x0E, &sts[2], 1);
            qma6100p_read_reg(imu, 0x10, &sts[3], 1);
            qma6100p_read_reg(imu, 0x11, &sts[4], 1);
            qma6100p_read_reg(imu, 0x0F, &sts[5], 1);
            ESP_LOGI(TAG, "[DIAG #%d] STS: 10=%02X 11=%02X(bit7=%d) 0F=%02X",
                     diag_cnt, sts[3], sts[4], (sts[4] >> 7) & 1, sts[5]);
        }

        /* ---- Week 03: 按键事件 + 物理反馈 (扫描由独立 30Hz 任务完成) ---- */
        {
            adc_button_t btn;
            /* ---- Week 05 Step 2B: PLAY 按键 → PC 语音录音控制（Step 2B） ----
             * 语音地址已配置时 PLAY 专用于开始/结束录音；未配置时
             * voice_button_is_configured() 为 false，PLAY 行为与 Week 03 完全一致。
             * PLAY 请求未被接受（在途请求/队列满）时不回退到 help_event，
             * 避免同一次按键触发两个通道（原因由 voice_button 模块日志记录）。 */
            bool btn_pressed = help_button_get_pending(&btn);
            bool voice_play  = btn_pressed && (btn == BTN_PLAY) &&
                               voice_button_is_configured();
            if (voice_play) {
                (void)voice_button_request_toggle();
            } else if (btn_pressed && help_event.status == HELP_IDLE) {
                help_event_trigger(&help_event, btn);
                ESP_LOGI(TAG, "[W3-BTN] pressed %s → event %s",
                         adc_button_name(btn),
                         help_event.help_id);
            }

            /* 事件状态机：TRIGGERED → SENDING → SENT/FAILED */
            if (help_event.status == HELP_TRIGGERED) {
                const char *ip = wifi_app_get_ip();
                if (!ip || strcmp(ip, "0.0.0.0") == 0) {
                    help_event_fail(&help_event);
                    ESP_LOGW(TAG, "[W3-NET] event %s FAILED: Wi-Fi not connected",
                             help_event.help_id);
                } else if (!help_uplink_is_configured()) {
                    help_event_fail(&help_event);
                    ESP_LOGW(TAG, "[W3-NET] event %s FAILED: VPS URL not configured",
                             help_event.help_id);
                } else {
                    help_event_start_sending(&help_event);
                    if (!help_uplink_request_send(&help_event)) {
                        help_event_fail(&help_event);
                        ESP_LOGW(TAG, "[W3-NET] event %s FAILED: uplink unavailable",
                                 help_event.help_id);
                    }
                }
            }

            /* SENDING：轮询异步上行结果 */
            if (help_event.status == HELP_SENDING) {
                esp_err_t uplink_res;
                if (help_uplink_poll(&uplink_res)) {
                    if (uplink_res == ESP_OK) {
                        help_event_mark_sent(&help_event);
                        ESP_LOGI(TAG, "[W3-NET] event %s sent to VPS (HTTP 2xx)",
                                 help_event.help_id);
                    } else {
                        help_event_fail(&help_event);
                        ESP_LOGW(TAG, "[W3-NET] event %s FAILED: VPS uplink err=0x%X",
                                 help_event.help_id, uplink_res);
                    }
                } else {
                    /* 超时保护：从触发起 >15s 仍未完成 */
                    int64_t elapsed = now_us - help_event.triggered_at_us;
                    if (elapsed > 15000000LL) { /* 15s */
                        help_event_fail(&help_event);
                        ESP_LOGW(TAG, "[W3-NET] event %s FAILED: SENDING timeout",
                                 help_event.help_id);
                    }
                }
            }

            /* SENT 超时保护：若 30s 未被远端确认，自动重置 */
            if (help_event.status == HELP_SENT) {
                int64_t elapsed_us = now_us - help_event.sent_at_us;
                if (elapsed_us > 30000000LL) { /* 30s */
                    ESP_LOGW(TAG, "[W3-REMOTE] event %s stale (>30s), auto-reset",
                             help_event.help_id);
                    help_event_reset(&help_event);
                }
            }

            /* HELP_FAILED 自动复位：进入失败状态后 30s 自动重置回 IDLE */
            if (help_event.status == HELP_FAILED) {
                int64_t elapsed_us = now_us - help_event.failed_at_us;
                if (elapsed_us > 30000000LL) { /* 30s */
                    ESP_LOGW(TAG, "[W3-REMOTE] event %s failed (>30s), auto-reset",
                             help_event.help_id);
                    help_event_reset(&help_event);
                }
            }
        }

        /* LED 物理反馈更新 */
        {
            led_pattern_t pattern = help_event_led_pattern(&help_event);
            help_led_update(pattern, esp_timer_get_time());
        }

        diag_cnt++;
        vTaskDelay(pdMS_TO_TICKS(1000));
    }
}