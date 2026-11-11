# 课程研发总状态 — STATUS

> **跨会话恢复入口。** 每次工作窗口开始时先读本文件，再读 `docs/course-progress/HUMAN_VERIFICATION.md`。
> 本文件只记录**有真实证据**的状态。未验证的一律 `NOT_VERIFIED`。
>
> 最近更新：2026-11-11（初始化基线）
> 维护者：DSH Agent

---

## 0. 快速恢复（下次工作窗口第一步）

1. 读本文件 §5「当前研发接续点」。
2. 读 `docs/course-progress/HUMAN_VERIFICATION.md` 取人工待办。
3. `git status` / `git branch --show-current` / `git log -1` 核对实际状态，**不信任本文件的缓存值**。
4. 读官方 Week 任务卡（见 §5 链接）后开工。

---

## 1. DSH 运行时能力实测（2026-11-11）

> 方法与证据：DSH 源代码打包在 `D:\deepseek\resources\app.asar`（182 MB 归档），无法直接读取。
> 本次通过解析 asar 头部索引（18,234 个文件）定位到真实插件包，并解出包内 README 作为**一手证据**。
> 未取得证据的项一律标 `UNKNOWN`，不猜测。

| # | 能力 | 结论 | 证据 / 限制 |
|---|---|---|---|
| 1 | 持久化每日定时任务 | ✅ **支持** | 插件 `@deepseek-ai/dsh-schedule`：「Host-wide durable reminders」。任务存于 JSON 后端 `schedule.json`；**Host 重启后任务仍在**，且「每个周期任务只补发最近一次错过的触发」；到期时 Host 会**恢复冷 Session** 再投递。cron 为 5 字段 Vixie，显式 IANA 时区；daily 支持 `HH:mm:ss`+tz |
| 1b | 到点后是否自动开始研发 | ⚠️ **间接支持** | 投递方式是把一条 follow-up 消息**追加到 Session inbox**，Session 收到后才会跑一轮模型。回执只代表「消息已入队」，**不代表模型已执行** |
| 2 | 连续运行 8 小时 | ⚠️ **可组合实现，非单一开关** | 无「8 小时」配置项。可行链路 = 定时唤醒 + `dsh-goal-round-driver` 自动续轮（agent 空闲且 goal 已 arm 时自动开下一轮，上限由 goal 的 `maxGoalRounds` 决定）+ `dsh-compaction-basic` 自动压缩（使单轮可持续越过上下文上限）。**没有内建 08:00 自动停止**，须由外部信号或模型自身调用 pause 实现 |
| 2b | 目标轮次上限 | ✅ 存在 | `maxGoalRounds` 属于 goal 定义；耗尽时写入 `round-limit` blocker 并停止续轮 |
| 3 | 上下文使用率读取 | ⚠️ **Agent 侧不可读** | 插件 `@deepseek-ai/dsh-token-meter` 会计算 `contextPressure`/`contextBreakdown`，但明确是**给插件与 UI 用的服务**（「nothing in the harness makes decisions from it」），**没有暴露给 Agent 的工具或系统消息**。Agent 无法读取百分比 → 本项对 Agent 记为 `UNKNOWN`；**GUI 侧可显示占用**，用户可看 |
| 4 | 原生上下文压缩 | ✅ **支持（自动 + 手动）** | `@deepseek-ai/dsh-compaction-basic`：默认开启 `auto: true`，`agent/pre-step` 监听器在压力超过阈值时自动压缩；默认 `thresholdRatio 0.8`、`retainRatio 0.16`、headroom 65,536 tokens；上下文溢出错误后会自动压缩并重试。另有 `@deepseek-ai/dsh-command-compact` 提供 `/compact` 手动命令 |
| 4b | Agent 能否自行触发压缩 | ❌ **不能** | `/compact` 是**聊天 UI 命令**，不是 Agent 工具；压缩无 Agent 侧工具。Agent 只能保存检查点并请求用户执行 `/compact` |
| 5 | 次日 09:00 通知 | ⚠️ **站内投递，非系统推送** | 同 #1：schedule 把消息投递进 Session。**不发邮件/短信/系统通知**。DSH 应用需在运行且该 Session 未被归档才能收到 |

### 由证据推出的硬约束（必须如实告知用户）

1. **机器必须开机、DSH 必须运行**，否则定时任务不投递（重开后补发最近一次）。
2. **无法实现「40% 即压缩」的自主强制压缩**：自动压缩阈值是 80%（可在 DSH 配置中改），Agent 无压缩工具。若坚持 40%，需用户手动 `/compact`，或改 DSH 配置。
3. **Agent 无法自报上下文百分比**。任何「当前上下文使用率 X%」的表述若无 GUI 读数支撑，都是编造 → 一律写 `UNKNOWN`。
4. **08:00 停止不是系统行为**，靠 ① 08:00 定时消息 + ② 模型主动调用 `update_goal pause` 的约定实现。
5. 会话归档会被拒绝：有活动定时任务的 Session 无法归档，直到任务停止。

---

## 2. 已建立的自动化机制（实际创建，非承诺）

| 名称 | 触发（Asia/Seoul） | 作用 |
|---|---|---|
| 启动研发窗口 | cron `0 0 * * *` | 唤醒并恢复工程状态，开 00:00 工作窗口 |
| 保存检查点并停止 | cron `0 8 * * *` | 08:00 收尾：完成安全原子操作、写检查点、停新任务 |
| 人工核验汇总提醒 | cron `0 9 * * *` | 09:00 汇总人工待办（仅在有新增/待处理时） |

> 完整性：初始化前已检查——`schedule_list` 为空，Windows 计划任务中无 `AIinteraction`/`dsh`/`week` 相关条目，**不存在重复任务**。
> 三个任务均为新建；如后续需调整，用 `schedule_update` 原地修改，不得重复创建。

### 时区提示（重要）

用户指定 `Asia/Seoul`(UTC+9)。本机/浏览器为 `Asia/Shanghai`(UTC+8)。
故实际本地时间为 **23:00 启动 → 07:00 停止 → 08:00 提醒**，比 00:00/08:00 早 1 小时。
若本意是本地 00:00–08:00，应把时区改为 `Asia/Shanghai`。**已按用户原文 Asia/Seoul 实施**，待用户确认。

---

## 3. Git 现状（2026-11-11 实测）

### 3.1 分支继承链（已用 `git merge-base` 验证，非按名称推断）

```
origin/main 0f154ae  ← 含 PR #8 (W07)、PR #9 (W08 vision)
  └─ f3b3085  feature/week08-vision-feedback      [已合并 origin/main]
       └─ 8e6e573  feature/week08-service-autostart   [已推送，未合并]
            └─ 35f3718  feature/week09-proactive-vision-event  [已推送，未合并]
                 └─ d59d5e7  feature/voice-health-command   ← 实际链末端（当前 HEAD）
```

- 当前分支：`feature/voice-health-command` @ `d59d5e7`（工作区干净）
- 本地 `main` = `7dd788b`，**落后 `origin/main` 59 个提交**（本地 ref 陈旧；本任务不向 main 提交，暂不影响）
- `feature/voice-health-command` 相对 W09 多 3 个提交（`fcb5ca9`、`082b7f5`、`d59d5e7`），内容为语音健康检查、`nl_to_task` 映射、采集完成语义修复，并改 `weeks/week06/STATE.md`

### 3.2 与用户提供基线的差异（必须记录）

| 用户所述 | 实测 | 处理 |
|---|---|---|
| W09 HEAD `3f53718` | 实际 `35f3718` | 以实测为准 |
| 当前接续点 = `feature/week09-proactive-vision-event` | 实际链末端是 `feature/voice-health-command` (`d59d5e7`) | 建议 W10 从 `d59d5e7` 派生，避免 3 个已验证提交被孤立 |
| `weeks/week09/STATE.md` 顶部写「未开始」 | 该文件已正确写「功能实现与自动化/技术冒烟完成；人工体验验收未完成」 | **无需修改** |
| 状态矛盾在 `weeks/week09/STATE.md` | 真正残留的错误在 **`PROJECT_STATE.md:231`**（写 W09「⏳ 未开始」） | 已在本次初始化修正 |

### 3.2b 本次初始化提交

| 项 | 值 |
|---|---|
| 分支 | `feature/week10-multisource-observation`（本地新建） |
| 父分支（已用 merge-base 验证） | `feature/voice-health-command` @ `d59d5e7` |
| 首个提交 | `d4c42c2` — `docs(week10): establish long-run course progress tracking` |
| 提交内容 | 新增 `docs/course-progress/STATUS.md`、`HUMAN_VERIFICATION.md`；修正 `PROJECT_STATE.md` 中 W09 错误状态 |
| 远程 | **未推送**（等待用户授权） |
| 安全门禁 | 已对暂存差异做密钥/凭据/私网 IP/误跟踪文件扫描，无命中 |

### 3.3 未合并/待授权分支

| 分支 | HEAD | 状态 |
|---|---|---|
| `feature/week08-service-autostart` | `8e6e573` | 已推送，未合并 |
| `feature/week09-proactive-vision-event` | `35f3718` | 已推送，未合并 |
| `feature/voice-health-command` | `d59d5e7` | 已推送，未合并 |

> **未获授权不 push / 不建 PR / 不 merge。** 以上均已存在于 `origin`（历史行为），本次未做任何远程写操作。

---

## 4. 18 周状态矩阵（四维度独立）

| 周 | 主题 | 研发 | 自动化测试 | 人工验收 | Git |
|---|---|---|---|---|---|
| W01 | 传感采集与 Web 展示 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` |
| W02 | 远程采集指令与反馈 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` |
| W03 | 按键与物理反馈闭环 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` (PR #3) |
| W04 | 自然语言查询与采集 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` (PR #4) |
| W05 | 按键说话与语音播报 | `DEV_COMPLETE` | `PASS` | `PARTIAL`（TTS 未实现，见 HV-W05-01） | `MERGED` (PR #5) |
| W06 | 语音任务澄清与停止 | `DEV_COMPLETE` | `PASS` | `PARTIAL`（取消已验收；ASR 系统化验收缺） | `MERGED` (PR #6/#7) |
| W07 | 按需获取环境图像 | `DEV_COMPLETE` | `PASS` | `PARTIAL`（`failed` 样例缺） | `MERGED` (PR #8) |
| W08 | 视觉推理→可理解反馈 | `DEV_COMPLETE` | `PASS` | `PARTIAL`（W8-4/W8-5 已验收；自启动待验） | `MERGED` (PR #9) |
| W08s | 服务自启动与导航整改 | `DEV_COMPLETE` | `PASS` | `NOT_VERIFIED` | `PUSHED` |
| W09 | 视觉事件触发主动询问 | `DEV_COMPLETE` | `PASS` | `NOT_VERIFIED` | `PUSHED` |
| W10 | 区分观测与当前状态 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | `BRANCH_CREATED` |
| W11 | 多源证据组织上下文 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |
| W12 | 用户纠错影响提醒 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |
| W13 | 目标端推理与联网服务 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |
| W14 | 断网告知与恢复补传 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |
| W15 | 重复/迟到/过期任务 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |
| W16 | 任务与运行数据检验体验 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |
| W17 | 改进与个人项目迁移 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |
| W18 | 现场验收与联合复盘 | `NOT_STARTED` | `NOT_RUN` | `NOT_VERIFIED` | 未创建 |

> 测试状态来源：`TEST_LOG.md` 历史记录 + 各周 `STATE.md`。**不代表本次重新执行**；W10 起每次提交前重新定向复测。

---

## 5. 当前研发接续点

**下一项：Week 10 — 区分传感器观测与当前状态**（理论2＋实践2学时）

- 官方任务卡：<https://ai.openkub.com/courses/ai-interaction-ux/#week-10>（课程 V2.1 修订建议稿；文件核验 `2026-09-08T16:30Z` 提交 `8bbcdbd`）
- 本周问题：*定位、运动和网络信息不是同时到达，怎样避免把旧数据当成当前状态？*
- 官方关键点：
  - 前 2 学时：沿用第 1 周数据链路，逐项增加已验证的定位、惯性或网络事件；讲清**独立采集、观测时间与接收时间**；区分 **未尝试 / 失败 / 成功 / 陈旧**；不要求同一时刻采样。
  - 后 2 学时：实现**各来源独立状态 + 数据年龄显示**；对比「有旧位置但本次 no_fix」「网络在线但位置未更新」；**保留原始观测**。
  - 当堂验证：补传数据按原观测时间解释；GNSS 无有效解 ≠ 设备故障；无证据不补造位置。
  - 交付：多源状态页；采集状态与用户提示对照；时间处理测试。
  - 备用路径：缺少传感源时用**明确来源的回放**完成时序教学，已有真实源至少一项现场复验。
  - 相关共同用例：T06（来源缺失/观测陈旧）、T07（GNSS 无解或多源冲突）。
- **硬件现实约束（已核实）**：本仓库/设备**没有 GNSS 模块**（`main/` 下仅 `qma6100p.c` 加速度计、`camera_app.c`、`adc_button.c`、`wifi_app.c`；全仓 grep `gnss|gps|no_fix|latitude` 无匹配）。
  → W10 必须走官方备用路径：惯性（QMA6100P）+ 网络状态为**真实源**，位置类数据以**显式标记 `replay`** 的回放实现，并在 UI 上如实标注 `live/replay/synthetic`。不得把回放写成真实定位。
- 计划分支：`feature/week10-multisource-observation`，从 **`d59d5e7`** 派生（保持链式继承，见 §3.2）。
- 建议首个原子提交：`docs(week10): establish long-run course progress tracking`（本文件 + `HUMAN_VERIFICATION.md` + `PROJECT_STATE.md` 修正）。

---

## 6. 运行环境快照（2026-11-11）

| 项 | 状态 |
|---|---|
| 仓库 | `D:\AIinteraction`，remote `origin` = GitHub `Qin-hyan/AIinteraction` |
| Python | 3.11.7 (Anaconda)，pytest 7.4.4 |
| ESP-IDF | `D:\esp\Espressif\frameworks\esp-idf-v5.4.3\export.bat` 存在 |
| 串口 | 仅 `COM3 / COM4 / COM11 / COM12` —— **历史设备端口 `COM10` 不存在**，开发板当前很可能未连接；烧录前必须重新识别设备身份，不得沿用旧端口 |
| 本地服务 | 8090 视觉（`127.0.0.1`）、8080 语音（`0.0.0.0`）、8079 启动器（`127.0.0.1`）**均在监听** |
| 测试模块 | `service/test_*.py` 共 24 个 |
| 已知环境缺陷 | Anaconda `torch` DLL 在进程退出期偶发崩溃（预存问题，非工程缺陷）；`test_asr_whisper.py` 通常排除 |

> 安全观察（未处理，仅记录）：8080 绑定 `0.0.0.0` 而非回环，语音服务对局域网可达。建议后续评估是否收紧为 `127.0.0.1`；改造需单独任务，不在初始化范围。

---

## 7. 未解决 / 风险

| # | 事项 | 影响 | 处置 |
|---|---|---|---|
| R1 | DSH 关闭时定时任务不投递 | 工作窗口可能整天不启动 | 需保证 00:00–08:00 机器开机且 DSH 运行；可选 Windows 计划任务开机自启（**需用户授权后**再做） |
| R2 | 无法读取上下文百分比 | 40% 压缩规则不可自动执行 | 改用：每完成一周保存检查点 + 依赖原生 80% 自动压缩；需要时请用户 `/compact` |
| R3 | 08:00 停止靠约定 | 可能超时运行 | 08:00 定时消息 + 主动 `update_goal pause`；已写入提醒文案 |
| R4 | 时区 Asia/Seoul vs 本机 Asia/Shanghai | 窗口偏移 1 小时 | 待用户确认（见 §2） |
| R5 | W10 无 GNSS 硬件 | 定位源只能回放 | 走官方备用路径并显式标注来源 |
| R6 | 本地 `main` ref 落后 origin 59 提交 | 若误用 main 作基线会丢功能 | 禁止以本地 main 为基线；只用特性分支链 |
| R7 | `feature/voice-health-command` 非周分支却位于链末端 | PR 目标分支需明确 | 建议 W10 PR 目标为 `feature/voice-health-command`；或先由用户合并该分支 |

---

## 8. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-11-11 | 初始化：实测 DSH 五项能力并记录证据链；建立 3 个定时任务；建立本文件与 `HUMAN_VERIFICATION.md`；修正 `PROJECT_STATE.md:231` W09 错误状态；实测 Git 分支链；确认 W10 为接续点 |
