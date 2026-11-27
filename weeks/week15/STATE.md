# Week 15 State — 处理重复、迟到与过期任务

**分支**: `feature/week15-task-resilience`（基于 W14 `744d419`）
**日期**: 2026-11-28
**阶段**: 🟡 状态机 + 测试完成；真实异常序列注入未做

## 1. 官方要求（W15，理论1＋实践3学时）

- 讲清**事件去重、请求关联、命令有效期、取消结果优先级**；
- 补传观测**仍可作历史记录**，但**过期控制任务不得继续执行**；
- 对采集/任务链路注入**重复、乱序、超时、服务不可用**；联合回归模型、实体反馈与远端状态；
- 当堂验证：重复事件**不重复提醒**；**取消/过期不复活**；故障能定位到**具体环节**。

## 2. 实现 `service/task_resilience.py`

| 机制 | 实现 |
|---|---|
| 请求去重 | 同一 `request_id` 重复 `submit` 幂等（返回 `created=False`） |
| 事件去重 | `dedupe_events()` 保留首次出现顺序 |
| 取消优先级 | `CANCELLED/EXPIRED` 受保护；迟到 `complete` 被拒并记入 `late_results` |
| 已完成不回退 | 取消/超时/失败均不覆盖 `COMPLETED` |
| 过期清扫 | `sweep_expired()` 只处理未终态请求，写 `command_expired` |
| 超时 ≠ 失败 | `TIMEOUT` 单独状态，`failure_stage=upload`，`error=None` |
| 故障定位 | `FailureStage{accept,receive,execute,upload,network,unknown}` |
| 乱序 | `order_by_observation_time()` 按观测时间重排，缺失时间排最后 |

## 3. 验证（本次真实执行）

| 时间(+08:00) | 命令 | 结果 |
|---|---|---|
| 2026-11-28 01:06 | `pytest service/test_task_resilience.py -q` | **16 passed** |

## 4. 未完成

- 未对真实任务链路注入异常序列（需服务+设备联调）；
- 未与实体反馈侧联合回归；
- 真实服务不可用场景未测。