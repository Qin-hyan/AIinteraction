# 18 周课程研发完成报告（工程侧）

**生成时间**：2026-11-28（Asia/Shanghai）
**课程**：AI 交互原型与用户体验设计 V2.1（修订建议稿，核验提交 `8bbcdbd`）
**课程结论**：**未达到 `FULLY_ACCEPTED`** —— 研发与自动化测试已覆盖 W01–W18，但人工验收、真实设备复验与现场签署尚未完成。

> 本报告只陈述**有证据**的事实。未验证项一律标注 `NOT_VERIFIED`。

---

## 1. 总览

| 维度 | 状态 |
|---|---|
| 研发 | W01–W18 均有实现或判定层代码；W10–W18 为本轮新增 |
| 自动化测试 | **772 passed, 2 skipped**（2026-11-28 01:05–01:07 实跑） |
| 人工验收 | **NOT_VERIFIED**（多周待办，见 `HUMAN_VERIFICATION.md`） |
| Git | 每周独立分支，本地已提交；**未 push / 未 PR / 未 merge** |
| 真实设备 | **未连接验证**（COM16 未识别为课程设备），无烧录 |
| 上下文压缩 | Agent 侧不可读 → `UNKNOWN`；依赖原生自动压缩（阈值 0.8） |

---

## 2. 分支与提交索引

基线 `d59d5e7`（W09 链末端）。W10–W18 逐周堆叠，每分支只增本周提交。

| 周 | 分支 | HEAD | 相对 `d59d5e7` 提交数 |
|---|---|---|---|
| W10 | `feature/week10-multisource-observation` | `1cdc41f` | 14 |
| W11 | `feature/week11-context-assembly` | `7468241` | 19 |
| W12 | `feature/week12-user-correction` | `0509a2b` | 22 |
| W13 | `feature/week13-ondevice-inference` | `e3e95fc` | 25 |
| W14 | `feature/week14-offline-resilience` | `744d419` | 28 |
| W15 | `feature/week15-task-resilience` | `9efeb6f` | 31 |
| W16 | `feature/week16-usability-testing` | `0ac38ec` | 34 |
| W17 | `feature/week17-release-migration` | `7a1cf28` | 37 |
| W18 | `feature/week18-final-acceptance` | `ba125d9` | 40 |

**PR 建议目标**：逐周以**直接父分支**为目标（堆叠 PR）；W10 的父分支为 `feature/voice-health-command`。

---

## 3. 功能模块清单（本轮新增）

| 模块 | 周 | 职责 |
|---|---|---|
| `service/observations.py` | W10 | 四态采集状态、来源血统、数据年龄、拒绝位置伪造 |
| `service/observations_server.py` | W10/11 | 多源状态页 + HTTP API（`state`/`sources`/`ingest`/`context`） |
| `service/context_assembly.py` | W11 | 三层上下文（原始观测/派生状态/交互决策）、规则版本、冲突 |
| `service/reminder_prefs.py` | W12 | 确认/纠正/忽略/稍后/恢复默认、去重、冷却、版本回退 |
| `service/capability_router.py` | W13 | 运行位置标注、离线降级、近端边缘 ≠ 设备端 |
| `service/offline_queue.py` | W14 | 五态投递、补传保留原观测时间、队列满显式丢弃、命令过期 |
| `service/task_resilience.py` | W15 | 请求去重、取消优先级、过期清扫、超时≠失败、故障定位 |
| `service/usability_metrics.py` | W16 | 完成率/理解率/恢复率、小样本限制、两轮对照 |
| `service/release_index.py` | W17 | 发布候选索引、迁移登记、阻塞判定 |
| `service/acceptance.py` | W18 | 证据分级验收、实物能力门槛、不代签 |

前序周（W01–W09）模块保持不变，仅 W09 状态文字修正。

---

## 4. 测试报告（真实执行）

| 时间（+08:00） | 命令 | 结果 |
|---|---|---|
| 2026-11-11 13:58 | `pytest service/ --ignore=test_asr_whisper.py -q` | 606 passed, 2 skipped |
| 2026-11-28 00:04 | 同上 | 633 passed, 2 skipped |
| 2026-11-28 00:57 | 同上 | 657 passed, 2 skipped |
| **2026-11-28 01:05–01:07** | 同上 | **772 passed, 2 skipped** |

增量：606 → 772（+166）。Anaconda `torch` DLL 退出期崩溃为**预存环境问题**，不影响结论。

### 已知不稳定用例
`test_audio_capture.py::TestStartStopRecording::test_state_transitions_allow_repeated_recordings`
偶发失败，重跑即过（见 `TEST_LOG.md` V.2）。**不宣称全量稳定。**

---

## 5. 架构与运行位置（诚实标注）

| 层 | 运行位置 | 说明 |
|---|---|---|
| 传感采集 / 按键 / 电源反馈 | **ESP32-S3-EYE 设备端** | 真实硬件 |
| 摄像头取图 | **设备端**（OV2640） | 真实硬件 |
| 图像质量规则诊断 | **设备端** | 规则，非模型 |
| DBCNN 视觉推理 | **近端边缘（教学电脑 8090）** | CPU ONNX，**非设备端部署** |
| ASR / 语音服务 | **近端边缘（PC 8080）** | 真实模型 |
| LLM 语义解析 | **云端** | 当前为确定性映射，未接大模型（见 HV-VOICE-02） |
| 多源状态页 / 上下文 / 偏好 / 队列 | **近端边缘（PC）** | 本报告新增 |
| 位置 | **不可用** | 无 GNSS；加速度计不推导位置 |
| VPS | **未参与** | 本项目全程本地，无云端视觉推理 |

---

## 6. 数据真实性约束（已用代码强制）

1. QMA6100P 是**惯性传感器，不是 GPS**；携带位置字段会抛 `DataSourceError`。
2. `replay` / `synthetic` **永不**使 `position_available=True`。
3. 无真实定位源时必须返回 `position_available=False` + 原因。
4. `observed_at_ms`（观测）与 `received_at_ms`（接收）分离；**新鲜度只按观测时间**。
5. 失败观测**不掩盖**历史有效观测，但状态必须是 `failed`。
6. 遮挡只报「画面不可用」，**不得**解释为危险。
7. 验收中视频/模拟/自动化测试**不足以**认定实物或模型能力。

---

## 7. 人工验收（未完成，必须由用户执行）

完整清单见 `docs/course-progress/HUMAN_VERIFICATION.md`（19 项 + 本轮新增）。

**最高优先级**
- `HV-W08-01` 注销重登验证服务自启动（**不需要开发板**）
- `HV-W09-01/02/03` 完整视觉任务、误判纠正、拒后不打扰
- `HV-W10-01/02` 真机多源时间戳与 replay 标注
- `HV-W11-01/02` 三层上下文可读性、遮挡≠危险
- `HV-W16-01` 两轮任务测试（第 9 周与第 16 周，**尚未执行，无数据**）
- `HV-W17-01` 个人项目迁移（**未执行**）
- `HV-W18-01` 现场验收与签署（**未执行，因此不能 `FULLY_ACCEPTED`**）

---

## 8. 未解决事项

| # | 事项 | 影响 |
|---|---|---|
| U1 | 真实设备未连接验证（COM16 未识别） | 无法产真实观测/烧录证据 |
| U2 | ~~固件侧未新增 replay 字段~~ **判断已在 2026-11-28 修正**：replay 是 PC 侧概念，设备端只产 `live/cadence/none`，固件**不需要** replay 常量；适配层已能把设备 `replay/history` 映射为 `SourceKind.REPLAY`。本项**不是缺口** | 无（已澄清） |
| U3 | ESP32 Dashboard 未内嵌多源状态页 | 当前为独立本地页面 |
| U4 | LLM 语义解析未接入 | W04/W06 遗留 |
| U5 | TTS 未实现 | W05 遗留 |
| U6 | 两轮任务测试未执行 | W16 无数据，前后对照无结论 |
| U7 | 个人迁移未执行 | W17 `release_ready=False` |
| U8 | 现场验收未签署 | W18 非 `FULLY_ACCEPTED` |
| U9 | 远程 push / PR / merge 未授权 | 全部停留在本地 |

---

## 9. 运行说明

```powershell
# 全量测试（排除已知需 GPU 环境的 ASR 用例）
python -m pytest service/ --ignore=service/test_asr_whisper.py -q

# 多源观测状态页（Week 10/11）
python -m service.observations_server --port 8095
#   http://127.0.0.1:8095/                 状态页
#   http://127.0.0.1:8095/api/context      三层上下文
# 接入真实设备（可选）：--device-url http://<设备IP>

# 既有服务（Week 08 启动器）
powershell scripts\start_services.ps1
```

---

## 10. 后续建议

1. 先做 `HV-W08-01`（零设备依赖），确认自启动可靠。
2. 连接设备后识别串口身份，补 `HV-W10-01` 与真机复验，再谈 W13 设备端能力。
3. 完成第 9 周与第 16 周两轮任务测试，才有 W16 指标结论。
4. 每周人工验证通过后**逐周 push**（Git 支持；远端历史仍为逐 commit）。
5. 全部验证通过后再执行现场验收并签署，方可标记 `FULLY_ACCEPTED`。
---

## 11. 补充：Dashboard 接入与最终计数（2026-11-28 01:2x）

- ESP32 Dashboard 已内嵌「🌐 多源观测」面板（Kconfig `OBS_API_URL`，占位符 3→4），`idf.py build` **PASS**（0x118bc0）。
- 全量测试最终计数：**775 passed, 2 skipped**。
- 人工待办累计 **30 项**（含 `HV-W10-03` Dashboard 真机验证）。
- 分支链自检：W10→W18 全部 `merge-base` 通过；18 个 `STATE.md` 齐备。
- 结论仍为 `PARTIALLY_ACCEPTED`：真机烧录验证、两轮任务测试、个人迁移、现场签署均由外部条件决定。