/**
 * @file vps_uplink.h
 * @brief Week 01/02: 开发板直接向课程 VPS 上报观测与状态。
 *
 * 设计要点
 *  - **不阻塞主流程**：所有 HTTP 发送都在独立任务里做，调用方只入队。
 *  - **失败不影响本地功能**：网络/VPS 不可用时仅丢弃该条上报，板端观测、
 *    页面与既有功能保持可用（这是"本地优先"的最低要求）。
 *  - **凭据来自 sdkconfig**（CONFIG_VPS_USER/CONFIG_VPS_PASSWORD），
 *    sdkconfig 不入库，因此仓库中不含任何密码。
 *  - 未配置 CONFIG_VPS_BASE_URL 时整个模块不启动（不创建任务/队列）。
 */

#ifndef VPS_UPLINK_H
#define VPS_UPLINK_H

#include "esp_err.h"
#include "http_server.h"

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief 启动上行模块（幂等）。未配置 base URL 时返回 ESP_ERR_INVALID_STATE。
 */
esp_err_t vps_uplink_start(void);

/**
 * @brief 上报一条观测（非阻塞，失败静默丢弃）。
 *
 * 只在真实采集产生观测后调用；"刷新已存数据"不应调用。
 */
void vps_uplink_report_observation(const observation_t *obs);

/** @brief 是否已启用（供 /api 或日志判断）。 */
bool vps_uplink_enabled(void);

#ifdef __cplusplus
}
#endif

#endif /* VPS_UPLINK_H */