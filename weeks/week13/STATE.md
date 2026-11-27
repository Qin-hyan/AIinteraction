# Week 13 State — 连接目标端推理与联网服务

**分支**: `feature/week13-ondevice-inference`（基于 W12 `0509a2b`）
**日期**: 2026-11-28
**阶段**: 🟡 能力路由层 + 测试完成；真实目标端推理接入与设备验收未做

## 1. 官方要求（W13，理论2＋实践2学时）

- 讲清**设备端 / 近端边缘主机 / 服务器**的任务分配，列明**运行位置**；
- 接入**已验证的目标端推理**，保留服务与页面；区分**联网增强**与**本地基础能力**；
- 实现**能力不可用提示**与本地操作；避免重建独立平台。
- 当堂验证：**关闭外网后本地推理与反馈仍运行**；仅电脑推理必须标为**近端边缘验证**，目标设备验收待补。

## 2. 实现 `service/capability_router.py`

| 机制 | 实现 |
|---|---|
| 运行位置 | `RuntimeLocation{device, near_edge_pc, server, cloud}` + 中文标签 |
| 状态 | `available / degraded / unavailable` |
| 诚实标注 | `verified_on_device=True` **只允许**用于 `location=device`，否则抛错 |
| 云端约束 | `location=cloud` 必须 `requires_network=True` |
| 离线降级 | 离线时联网能力进 `blocked` 并给 `user_message`；本地能力仍 usable |
| 交付物 | `location_table()` 运行位置清单；`device_verified()` / `near_edge_only()` |
| 免责 | `status_summary().note` 明示近端边缘 ≠ 目标端部署完成 |

## 3. 验证（本次真实执行）

| 时间(+08:00) | 命令 | 结果 |
|---|---|---|
| 2026-11-28 01:02 | `pytest service/test_capability_router.py -q` | **14 passed** |

覆盖：位置清单、云端必须联网、近端不能自称设备验证、离线阻断云端/保留本地、degraded 仍可用、unavailable 被阻断、重名与未知能力、汇总免责声明。

## 4. 未完成

- 尚未把现有 DBCNN/ASR/LLM 真实接入该路由器（当前为能力声明层）；
- 无真实目标端推理接入记录（需设备）；
- 无设备端验收。