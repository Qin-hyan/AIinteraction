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

## 7. 恢复后进展（2026-11-28）

暂停期 2026-11-11 → 11-27 结束，恢复任务已成功触发。基线重审通过：分支 `feature/week10-multisource-observation`、
HEAD `13f5b5c`、相对 `d59d5e7` **8 个提交**、工作区 CLEAN、父子关系成立，与暂停检查点**完全一致**。

### 7.1 新增（本次）

**`service/observations_server.py`** —— 多源观测状态页与 API（仅标准库）

| 路由 | 说明 |
|---|---|
| `GET /` | 多源状态页（HTML，3 s 自动刷新，来源徽标 + 四态着色 + 数据年龄） |
| `GET /health` | 存活、是否配置设备源、陈旧阈值 |
| `GET /api/observations/state` | 当前状态汇总（含 `position_available` / `position_reason`） |
| `GET /api/observations/sources` | 逐来源状态 |
| `POST /api/observations/ingest` | 写入观测，**必须显式 `source_kind`** |

实现要点：
- 页面把**观测时间（设备相对毫秒）**与**接收时间**分列，数据年龄按观测时间计算；
- 位置区块：无 live 真实定位源时显示「位置不可用」并给出原因；
- `replay` / `synthetic` 即使携带坐标也**不会**让 `position_available` 变 true；
- 可选设备轮询（`OBS_DEVICE_URL`）：拉 `/api/observation/last` 记惯性源（`time_quality=device_relative`），
  同时把可达性记为**网络源**观测；设备不可达只记网络失败，**不伪造**惯性数据；
- 安全：仅允许绑定回环地址；CORS 只回显回环 Origin（绝不 `*`），支持 PNA。

### 7.2 验证证据（本次真实执行）

| 时间（+08:00） | 命令 | 结果 |
|---|---|---|
| 2026-11-28 00:02:43 | `python -m pytest service/test_observations_server.py -q` | **27 passed**（7.83 s） |
| 2026-11-28 00:02:55→00:04:36 | `python -m pytest service/ --ignore=service/test_asr_whisper.py -q` | **633 passed, 2 skipped**（99.54 s） |
| 2026-11-28 00:05 | 真实进程冒烟（`python -m service.observations_server --port 8095`） | `/health` 200；`state` 三源均 `not_attempted`；`POST` replay 定位 201 后 **`position_available` 仍为 false**；页面标题正确 |

> 全量基线：606（11-11）→ 633（+27），无回归。进程退出期 Anaconda `torch` DLL 崩溃仍为预存环境问题。

### 7.3 仍未完成

- 固件侧 `replay` 语义标记（`source ∈ {live,cadence,none}` → 统一血统字段）——**未做**，需设备可用后一起验证；
- Dashboard（ESP32 内嵌页）尚未接入该状态页——当前状态页为独立本地页面；
- 真机复验：COM16 新出现，但**未识别为课程设备**，未烧录、未取真实观测；
- `wifi_app.c` 在线状态尚未作为独立 network 源接入（现用可达性探测替代）。

---

## 6. 提交记录

见 `docs/course-progress/STATUS.md` §3.2b 与 `git log --oneline`。


### 7.4 W10 收尾（2026-11-28 00:53）

- 设备侧 \source\（live/cadence/replay）已在适配层映射为统一血统：\cadence\→live，\eplay\→replay，并加 2 条单测（合计 56 passed）。
- **W10 研发状态：DEV_COMPLETE**（领域层 + API + 状态页 + 血统映射）。
- **仍未做**：ESP32 Dashboard 内嵌接入、真实设备复验（COM16 未识别为课程设备）。这两项列入人工核验 §HV-W10-01/02。
### 7.5 Dashboard 接入完成（2026-11-28 01:2x）

- ESP32 内嵌 Dashboard 新增「🌐 多源观测」导航与面板，直连本机 8095：
  展示逐来源状态、来源血统徽标、数据年龄、位置可用性、规则版本。
- 新增 Kconfig `OBS_API_URL`（默认 `http://127.0.0.1:8095`），模板占位符由 3 个扩为 **4 个**。
- 面板明确提示：**本地已保存 ≠ 远端已接收**；无真实定位源时位置一律「不可用」。

**验证**（本次真实执行）

| 时间(+08:00) | 检查 | 结果 |
|---|---|---|
| 01:19 | `node --check`（内嵌 JS） | **PASS** |
| 01:20 | 三个 Dashboard UI 测试模块 | **30 passed** |
| 01:22 | `idf.py build` | **PASS**，`week02-sensor-collect.bin` 0x118bc0 |
| 01:24→01:25 | 全量 `pytest service/`（排除 ASR） | **775 passed, 2 skipped** |

- 修正的真实缺陷：初次插入的 JS 有一处引号被转义破坏（`+']'':'';`），`node --check` 捕获后修正。
- 测试同步更新：占位符 3→4 的断言、导航顺序新增 `obs-console`（属功能扩展，非放宽断言）。
- **仍未做**：未烧录、未在真实浏览器+设备上验证（COM16 未识别为课程设备）→ 列入 HV-W10-03。
### 7.6 集成测试发现的语义缺陷（2026-11-28 01:4x）

跨周集成测试（`service/test_cross_week_integration.py`，6 个场景）发现：

**缺陷**：`replay` / `synthetic` 观测只要落在新鲜窗口内，派生状态会被判为 `success`。
这等于让回放在**派生状态层**冒充实时——与「回放永不冒充真实定位」的课程约束冲突。

**修复**：`ObservationRegistry.state_of()` 中，来源血统为 `REPLAY` 或 `SYNTHETIC` 的观测
一律归为 `STALE`，不再可能是 `SUCCESS`。位置可用性判定原本已要求 `LIVE`，本次补上派生状态层。

**新增回归**：`test_replay_observation_is_never_success_status`、`test_synthetic_observation_is_never_success_status`。

**验证**：全量 **785 passed, 2 skipped**（01:41–01:43 实跑）。

> 说明：该缺陷**单模块测试无法发现**——各模块单独看都符合自己的约定，
> 是组合后才违反跨模块不变量。这正是补集成测试的价值。