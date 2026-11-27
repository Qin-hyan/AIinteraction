# Week 11 State — 根据多源证据组织交互上下文

**分支**: `feature/week11-context-assembly`（基于 `feature/week10-multisource-observation` @ `1cdc41f`；未合并 main）
**日期**: 2026-11-28
**阶段**: 🟡 领域层 + HTTP 接口 + 自动化测试完成；Dashboard 接入与真机验证未做

## 1. 官方要求（W11，理论1＋实践3学时）

- 三层关系：**原始观测 / 派生状态 / 交互决策**；用**有限规则 + 有效时间窗**关联，不要求同时采样；
- 实现「**已知事实 + 待确认信息**」的解释与追问；保留**证据来源 / 更新时间 / 规则版本**；测试冲突或缺失输入；
- 当堂验证：摄像头遮挡**不得**解释为危险；陈旧坐标**不得**包装成当前位置；模型推断与观测必须区分；
- 交付：可解释的上下文回复与追问；三层数据对照；冲突样例记录。

## 2. 实现 `service/context_assembly.py`

| 能力 | 实现 |
|---|---|
| 三层 | `observations`（仅追加历史）/ `derived`（逐来源状态）/ `facts+pending+conflicts`（决策层） |
| 规则版本 | `RULE_VERSION = "w11-rules-v1"`，随每次组装输出 |
| 事实约束 | `Fact` 强制**至少一个证据来源**、必带 `updated_at_ms`、`basis ∈ observation/derived/inference` |
| 有效时间窗 | 默认沿用注册表 `stale_after_ms`，**不另设第二套口径** |
| 已知/待确认 | `explain()` 返回 `known / unknown / conflicts / evidence` |
| 惯性 | 新鲜→读数事实 + **显式「惯性不推导位置」**事实；陈旧/失败/未尝试→追问，不升格为事实 |
| 定位 | 仅 **live+成功** 才是 `current_position`；replay/synthetic→`historical_position_sample` + 追问 |
| 遮挡 | `occlusion_not_danger()` 只输出「画面不可用，**不代表存在危险**」，`danger_assessed=False` |
| 冲突 | 网络可达但位置未更新 → `network_online_location_not_updated`；失败不等于设备故障 |

## 3. 接入

`service/observations_server.py` 新增 `GET /api/context`，返回三层 + `explain`。

## 4. 验证证据（本次真实执行）

| 时间(+08:00) | 命令 | 结果 |
|---|---|---|
| 2026-11-28 00:55 | `pytest service/test_context_assembly.py -q` | **20 passed** |
| 00:56 | `pytest service/test_observations_server.py service/test_context_assembly.py -q` | **51 passed** |
| 00:55→00:57 | `pytest service/ --ignore=test_asr_whisper.py -q` | **657 passed, 2 skipped** |

基线：W10 收尾 633 → 657（+24），无回归。

## 5. 未完成

- ESP32 Dashboard 未接入 `/api/context`；
- 无真机验证（COM16 未识别为课程设备）；
- 追问交互目前是**数据驱动**的静态问题清单，未接入语音/文字多轮对话（属 W12+ 范围）。