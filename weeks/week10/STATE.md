# Week 10 State — 区分传感器观测与当前状态

**分支**: `feature/week10-multisource-observation`（基于 `feature/voice-health-command` @ `d59d5e7`；未合并 `main`）
**日期**: 2026-11-11
**阶段**: 🟡 领域层与自动化测试完成；多源状态页 / API / 固件来源标记未完成
**官方任务卡**: <https://ai.openkub.com/courses/ai-interaction-ux/#week-10>（课程 V2.1 修订建议稿，核验提交 `8bbcdbd`）

---

## 1. 官方要求（第 10 周，理论2＋实践2学时）

- **本周问题**：定位、运动和网络信息不是同时到达，怎样避免把旧数据当成当前状态？
- **前 2 学时**：沿用第 1 周数据链路，逐项增加已验证的定位、惯性或网络事件；讲清独立采集、观测时间与接收时间；区分**未尝试 / 失败 / 成功 / 陈旧**；不要求同一时刻采样。
- **后 2 学时**：实现各来源独立状态与**数据年龄**显示；对比「有旧位置但本次 no_fix」「网络在线但位置未更新」；保留原始观测。
- **准备与协同**：教师提供来源与时间明确的脱敏回放；缺失源明确标注，不假定全部硬件均已上线。
- **当堂验证**：补传数据按原观测时间解释；GNSS 无有效解不直接写成设备故障；无证据时不补造位置。
- **提交与迁移**：多源状态页；采集状态与用户提示对照；时间处理测试。
- **备用路径**：缺少传感源时使用明确来源的回放完成时序教学；已有真实源至少一项在现场复验。
- **相关共同用例**：T06（来源缺失/观测陈旧）、T07（GNSS 无解或多源冲突）。

---

## 2. 硬件现实（已核实，决定实现路径）

| 来源 | 硬件 | 可否作为 live 真实源 |
|---|---|---|
| 惯性 | QMA6100P 三轴加速度计（`main/qma6100p.c`） | ✅ 真实 |
| 网络 | ESP32 Wi-Fi（`main/wifi_app.c`） | ✅ 真实 |
| 定位 | **无 GNSS/GPS 模块**（全仓 grep `gnss\|gps\|no_fix\|latitude\|longitude` 无匹配） | ❌ 只能 replay/synthetic |

→ 因此 W10 **必须**走官方备用路径：惯性 + 网络为真实源，位置类数据以显式 `replay` 标记实现。
加速度计任何情况下**不得**推导或冒充绝对位置（本模块用 `DataSourceError` 硬性拦截）。

---

## 3. 已实现（本次）

### 3.1 `service/observations.py`（新增，仅标准库）

| 能力 | 实现 |
|---|---|
| 来源血统 | `SourceKind{live, replay, synthetic}`，每条观测强制标注 |
| 四态 | `AcquisitionStatus{not_attempted, failed, success, stale}`，互斥 |
| 观测时间 vs 接收时间 | `observed_at_ms` / `received_at_ms` 分离；新鲜度只按观测时间计算 |
| 数据年龄 | `data_age_ms(now)`；`SourceState.data_age_ms` 随状态输出 |
| 时间质量 | `TimeQuality{device_wall, device_relative, unknown}`，不把接收时间伪装成精确采集时间 |
| 按来源独立 | `ObservationRegistry.state_of()` / `snapshot()` 每个来源独立状态 |
| 迟到/补传 | 排序键优先观测时间；接收更晚**不会**覆盖更早的观测 |
| 失败不掩盖旧观测 | 失败只更新失败状态，旧成功观测仍可读，但状态必须是 `failed` |
| 不补造位置 | `payload` 含位置字段且来源非 `location` → 抛 `DataSourceError`；`describe_current_state()` 在无 live 真实定位时返回 `position_available=false` + 原因 |
| 历史 | 仅追加 `history`，不修改既有观测 |

### 3.2 `service/test_observations.py`（新增，27 用例）

覆盖：来源血统拒绝、位置字段别名拦截、live 定位必须带真实位置、replay/synthetic 不等价于 live、
四态区分、数据年龄、迟到补传、旧观测不被覆盖、失败/恢复转换、GNSS `no_fix` 不等于设备故障、
多来源独立、无位置证据时不补造位置、历史仅追加、时间质量透传。

---

## 4. 验证证据（本次真实执行）

| 命令 | 环境 | 执行时间 | 结果 |
|---|---|---|---|
| `python -m pytest service/test_observations.py -q` | Python 3.11.7 / pytest 7.4.4 | 2026-11-11 14:0x | **27 passed** |
| `python -m pytest service/ --ignore=service/test_asr_whisper.py -q` | 同上 | 2026-11-11 14:0x | **606 passed, 2 skipped**（118 s） |

> 全量基线：新增前为 579 passed；本次 579 + 27 = 606，无回归。
> 进程退出期的 Anaconda `torch` DLL 崩溃为**预存环境问题**，不影响测试结论。
> **未做真机验证**：无 GNSS 硬件，位置来源为回放；惯性/网络真实源需设备连接后现场复验。

---

## 5. 未完成（后续窗口）

1. **多源状态页**：Dashboard 增加各来源独立状态 + 数据年龄 + 来源徽标（`live/replay/synthetic`）。
2. **设备侧来源标记**：固件当前只产出 `source ∈ {live, cadence, none}`，需扩展为统一的 `live/replay/synthetic` 语义并接入 `/api/observation/last`。
3. **API 层**：把 `ObservationRegistry.snapshot/describe_current_state` 暴露为 HTTP 接口。
4. **网络状态源**：把 `wifi_app.c` 的在线状态纳入独立来源（当前仅在报文层可见）。
5. **「有旧位置但本次 no_fix」对照样例**：需真实回放数据 + 界面截图。
6. **真机复验**：惯性源至少一项现场复验（官方要求）。

---

## 6. 提交记录

见 `docs/course-progress/STATUS.md` §3.2b 与 `git log --oneline`。
