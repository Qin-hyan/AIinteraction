/**
 * @file vps_uplink.c
 * @brief 开发板 → 课程 VPS 的异步上行（观测 + 周期状态）。
 *
 * 安全与边界
 *  - 只做 **POST**，不读取 VPS 返回内容以外的任何信息；不下载文件、不改板端存储。
 *  - 不做 NVS 写入、不做分区操作，因此不会影响板端已有数据。
 *  - 队列满时**丢弃最新一条**并累计计数，绝不阻塞调用方（采集路径不能被网络拖住）。
 *  - Basic 认证头在发送时临时构造，随后立即清零缓冲区。
 */

#include "vps_uplink.h"

#include <string.h>
#include <stdio.h>

#include "cJSON.h"
#include "esp_http_client.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/queue.h"
#include "freertos/task.h"
#include "mbedtls/base64.h"

static const char *TAG = "VPS-UP";

#define VPS_QUEUE_LEN        8
#define VPS_TASK_STACK       6144
#define VPS_TASK_PRIO        2
#define VPS_HTTP_TIMEOUT_MS  8000
#define VPS_AUTH_MAX         192
#define VPS_URL_MAX          256

typedef enum {
    VPS_MSG_OBS = 0,
    VPS_MSG_STATUS = 1,
} vps_msg_type_t;

typedef struct {
    vps_msg_type_t type;
    observation_t  obs;    /* type==OBS 时有效 */
} vps_msg_t;

static QueueHandle_t s_queue = NULL;
static TaskHandle_t  s_task  = NULL;
static bool          s_enabled = false;
static volatile uint32_t s_sent = 0;
static volatile uint32_t s_failed = 0;
static volatile uint32_t s_dropped = 0;

bool vps_uplink_enabled(void)
{
    return s_enabled;
}

/* ---------------------------------------------------------------- helpers */

static bool build_url(const char *path, char *out, size_t out_len)
{
    int n = snprintf(out, out_len, "%s%s", CONFIG_VPS_BASE_URL, path);
    return n > 0 && (size_t)n < out_len;
}

/**
 * @brief 生成 Basic 认证头值（"Basic <base64>"）。成功后需调用 wipe_auth()。
 */
static bool build_auth(char *out, size_t out_len)
{
    char raw[128];
    int n = snprintf(raw, sizeof(raw), "%s:%s", CONFIG_VPS_USER, CONFIG_VPS_PASSWORD);
    if (n <= 0 || (size_t)n >= sizeof(raw)) {
        memset(raw, 0, sizeof(raw));
        return false;
    }
    size_t olen = 0;
    unsigned char b64[192];
    int rc = mbedtls_base64_encode(b64, sizeof(b64), &olen, (const unsigned char *)raw, (size_t)n);
    memset(raw, 0, sizeof(raw));      /* 立刻清掉明文凭据 */
    if (rc != 0) {
        return false;
    }
    int m = snprintf(out, out_len, "Basic %.*s", (int)olen, (const char *)b64);
    memset(b64, 0, sizeof(b64));
    return m > 0 && (size_t)m < out_len;
}

static void wipe_auth(char *auth)
{
    if (auth) {
        memset(auth, 0, VPS_AUTH_MAX);
    }
}

/**
 * @brief POST 一段 JSON。返回 true 表示 HTTP 2xx。
 */
static bool post_json(const char *path, cJSON *root)
{
    char url[VPS_URL_MAX];
    char auth[VPS_AUTH_MAX];
    if (!build_url(path, url, sizeof(url))) {
        return false;
    }
    if (!build_auth(auth, sizeof(auth))) {
        ESP_LOGW(TAG, "auth build failed (check CONFIG_VPS_USER/PASSWORD)");
        return false;
    }

    char *body = cJSON_PrintUnformatted(root);
    if (body == NULL) {
        wipe_auth(auth);
        return false;
    }

    esp_http_client_config_t cfg = {
        .url        = url,
        .method     = HTTP_METHOD_POST,
        .timeout_ms = VPS_HTTP_TIMEOUT_MS,
    };
    esp_http_client_handle_t client = esp_http_client_init(&cfg);
    bool ok = false;
    if (client != NULL) {
        esp_http_client_set_header(client, "Content-Type", "application/json");
        esp_http_client_set_header(client, "Authorization", auth);
        esp_http_client_set_post_field(client, body, (int)strlen(body));
        esp_err_t err = esp_http_client_perform(client);
        if (err == ESP_OK) {
            int status = esp_http_client_get_status_code(client);
            ok = (status >= 200 && status < 300);
            if (!ok) {
                ESP_LOGW(TAG, "POST %s -> HTTP %d", path, status);
            }
        } else {
            ESP_LOGW(TAG, "POST %s failed: %s", path, esp_err_to_name(err));
        }
        esp_http_client_cleanup(client);
    }
    wipe_auth(auth);
    cJSON_free(body);
    return ok;
}

static void send_observation(const observation_t *obs)
{
    cJSON *root = cJSON_CreateObject();
    if (root == NULL) {
        return;
    }
    cJSON_AddStringToObject(root, "device_id", CONFIG_VPS_DEVICE_ID);
    cJSON_AddStringToObject(root, "source", obs->source);
    cJSON_AddStringToObject(root, "record_id", obs->record_id);
    /* request_id 只有真实请求才有意义；cadence 不是请求号，不上报 */
    if (obs->request_id[0] != '\0' && strcmp(obs->request_id, "cadence") != 0) {
        cJSON_AddStringToObject(root, "request_id", obs->request_id);
    }
    cJSON_AddNumberToObject(root, "observed_ms", (double)obs->observed_ms);
    cJSON_AddStringToObject(root, "time_quality", "device_relative");

    cJSON *payload = cJSON_CreateObject();
    if (payload != NULL) {
        cJSON_AddNumberToObject(payload, "accel_x", obs->accel_x);
        cJSON_AddNumberToObject(payload, "accel_y", obs->accel_y);
        cJSON_AddNumberToObject(payload, "accel_z", obs->accel_z);
        cJSON_AddStringToObject(payload, "button", obs->button);
        cJSON_AddNumberToObject(payload, "seq", obs->seq);
        cJSON_AddItemToObject(root, "payload", payload);
    }

    if (post_json("/api/observations", root)) {
        s_sent++;
    } else {
        s_failed++;
    }
    cJSON_Delete(root);
}

static void send_status(void)
{
    cJSON *root = cJSON_CreateObject();
    if (root == NULL) {
        return;
    }
    cJSON_AddStringToObject(root, "device_id", CONFIG_VPS_DEVICE_ID);

    cJSON *payload = cJSON_CreateObject();
    if (payload != NULL) {
        /* 状态心跳只报运行信息；加速度由观测上报携带，避免重复读 I2C */
        cJSON_AddNumberToObject(payload, "uptime_ms",
                                (double)(esp_timer_get_time() / 1000));
        cJSON_AddNumberToObject(payload, "uplink_sent", (double)s_sent);
        cJSON_AddNumberToObject(payload, "uplink_failed", (double)s_failed);
        cJSON_AddNumberToObject(payload, "uplink_dropped", (double)s_dropped);
        cJSON_AddItemToObject(root, "payload", payload);
    }

    if (post_json("/api/device/status", root)) {
        s_sent++;
    } else {
        s_failed++;
    }
    cJSON_Delete(root);
}

/* ---------------------------------------------------------------- worker */

static void vps_uplink_task(void *arg)
{
    (void)arg;
    vps_msg_t msg;
    for (;;) {
        if (xQueueReceive(s_queue, &msg, portMAX_DELAY) != pdTRUE) {
            continue;
        }
        if (msg.type == VPS_MSG_OBS) {
            send_observation(&msg.obs);
        } else {
            send_status();
        }
    }
}

static void vps_status_task(void *arg)
{
    (void)arg;
    const int interval_ms = CONFIG_VPS_STATUS_INTERVAL_SEC * 1000;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(interval_ms));
        vps_msg_t msg = {.type = VPS_MSG_STATUS};
        if (xQueueSend(s_queue, &msg, 0) != pdTRUE) {
            s_dropped++;
        }
    }
}

/* ---------------------------------------------------------------- public */

esp_err_t vps_uplink_start(void)
{
    if (s_enabled) {
        return ESP_OK;
    }
    if (CONFIG_VPS_BASE_URL[0] == '\0') {
        ESP_LOGI(TAG, "VPS uplink disabled (CONFIG_VPS_BASE_URL empty)");
        return ESP_ERR_INVALID_STATE;
    }
    if (CONFIG_VPS_USER[0] == '\0' || CONFIG_VPS_PASSWORD[0] == '\0') {
        ESP_LOGW(TAG, "VPS uplink disabled (missing credentials in sdkconfig)");
        return ESP_ERR_INVALID_STATE;
    }

    s_queue = xQueueCreate(VPS_QUEUE_LEN, sizeof(vps_msg_t));
    if (s_queue == NULL) {
        return ESP_ERR_NO_MEM;
    }
    if (xTaskCreate(vps_uplink_task, "vps_uplink", VPS_TASK_STACK, NULL,
                    VPS_TASK_PRIO, &s_task) != pdPASS) {
        vQueueDelete(s_queue);
        s_queue = NULL;
        return ESP_ERR_NO_MEM;
    }
    xTaskCreate(vps_status_task, "vps_status", 3072, NULL, 1, NULL);
    s_enabled = true;
    ESP_LOGI(TAG, "VPS uplink enabled -> %s (status every %d s)",
             CONFIG_VPS_BASE_URL, CONFIG_VPS_STATUS_INTERVAL_SEC);
    return ESP_OK;
}

void vps_uplink_report_observation(const observation_t *obs)
{
    if (!s_enabled || s_queue == NULL || obs == NULL) {
        return;
    }
    vps_msg_t msg = {.type = VPS_MSG_OBS};
    memcpy(&msg.obs, obs, sizeof(observation_t));
    if (xQueueSend(s_queue, &msg, 0) != pdTRUE) {
        s_dropped++;
    }
}