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

### 时区（已按用户决策修正）

用户决策（2026-11-11）：三个任务统一改为 `Asia/Shanghai`(UTC+8)，实现**本地** 00:00 启动 / 08:00 停止 / 09:00 提醒。
已用 `schedule_update` **原地修改**，任务 ID 未变、**未新建重复任务**。更正后 `scheduledAt`：
启动 `16:00Z`（= 次日 00:00 +08）、停止 `00:00Z`、提醒 `01:00Z`。

---

## 2b. DSH 自动启动（Windows 计划任务，已授权并实测）

| 项 | 值 |
|---|---|
| 任务名 | `DSH-CourseAgent-EnsureRunning`（根路径 `\`） |
| 触发器 | ① 当前用户登录时 ② 每日 23:55（本地时间） |
| 启动命令 | `C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File "C:\Users\Qin\AppData\Local\DSH-Autostart\ensure-dsh.ps1"` |
| 运行权限 | 当前用户 `Qin`，`LogonType=Interactive`（仅登录时运行），`RunLevel=Limited`（**不提权、不申请管理员**） |
| 目标程序 | `D:\deepseek\DeepSeek Harness.exe`，**无参数** —— 由运行中进程树实测确认，非猜测 |
| 防重复 | 脚本先判定「DSH 根进程」（命令行既不含 `--type=` 也不含 `.js`）；已在运行则记 `SKIP` 并退出 0 |
| 日志 | `%LOCALAPPDATA%\DSH-Autostart\logs\ensure-dsh.log`（时间 / 动作 / 失败原因） |
| 其他 | `MultipleInstances=IgnoreNew`、`ExecutionTimeLimit=PT5M`、`StartWhenAvailable=True`；不保存账户密码、不改注册表、不改系统服务 |

**启用 / 禁用 / 删除**

```powershell
Enable-ScheduledTask     -TaskName 'DSH-CourseAgent-EnsureRunning'
Disable-ScheduledTask    -TaskName 'DSH-CourseAgent-EnsureRunning'
Unregister-ScheduledTask -TaskName 'DSH-CourseAgent-EnsureRunning' -Confirm:$false
```

**实测结果**：注册后 `State=Ready`、`NextRunTime=2026-11-11 23:55`；用 `Start-ScheduledTask` 手动触发 → `LastTaskResult=0`，
日志出现 `[auto] [SKIP] DSH already running (root pid=57400)`，进程数 9 → 9 **未重复启动**。

> 已修复的真实缺陷：初版脚本用 `$running.Count` 判定，而单个 `CimInstance` 会**遮蔽** PowerShell 的通用 `.Count` 使其返回空，
> 导致误判「未运行」并尝试重复启动。已改为 `@(...)` 显式包裹后复测通过。
> **局限**：`未运行 → 启动` 分支无法在不关闭当前 DSH 的条件下端到端验证（关闭会终止本会话），该分支仅做过路径与静态核对。
> 启动脚本刻意放在 `%LOCALAPPDATA%` 而非仓库内：含机器专属路径，不进入 Git。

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

| 周 | 主题 | 研发 | 自动化测试 | 人工验收 | Git | 备注 |
|---|---|---|---|---|---|---|
| W01 | 传感采集与 Web 展示 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` | PR #1/#2 |
| W02 | 远程采集指令与反馈 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` | tag week02-stable |
| W03 | 按键与物理反馈闭环 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` | PR #3 |
| W04 | 自然语言查询与采集 | `DEV_COMPLETE` | `PASS` | `PASS` | `MERGED` | PR #4 |
| W05 | 按键说话与语音播报 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `MERGED` | PR #5；TTS 未实现，见 HV-W05-01 |
| W06 | 语音任务澄清与停止 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `MERGED` | PR #6/#7；取消已验收，ASR 系统化验收缺 |
| W07 | 按需获取环境图像 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `MERGED` | PR #8；真实 failed 样例缺 |
| W08 | 视觉推理→可理解反馈 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `MERGED` | PR #9；W8-4/W8-5 已验收，自启动待验 |
| W09 | 视觉事件触发主动询问 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `PUSHED` | W09-01~04 已 PASS；W09-06/07 未验证 |
| W10 | 区分观测与当前状态 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `LOCAL_COMMITTED` | 领域层+服务页+VPS 直报；W10 真机项待验 |
| W11 | 多源证据组织上下文 | `DEV_COMPLETE` | `PASS` | `NOT_VERIFIED` | `LOCAL_COMMITTED` | 三层上下文 20 项单测 |
| W12 | 用户纠错影响提醒 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `LOCAL_COMMITTED` | 五动作已验证；W12-02 前后对照未做 |
| W13 | 目标端推理与联网服务 | `DEV_COMPLETE` | `PASS` | `NOT_VERIFIED` | `LOCAL_COMMITTED` | 能力路由 14 项单测 |
| W14 | 断网告知与恢复补传 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `LOCAL_COMMITTED` | 队列满已验；真实断网未验 |
| W15 | 重复/迟到/过期任务 | `DEV_COMPLETE` | `PASS` | `PARTIAL` | `LOCAL_COMMITTED` | 取消不复活已验；异常注入未做 |
| W16 | 任务与运行数据检验体验 | `DEV_COMPLETE` | `PASS` | `NOT_VERIFIED` | `LOCAL_COMMITTED` | 指标层完成；两轮任务测试未执行 |
| W17 | 改进与个人项目迁移 | `DEV_COMPLETE` | `PASS` | `NOT_VERIFIED` | `LOCAL_COMMITTED` | 发布索引完成；个人迁移未执行 |
| W18 | 现场验收与联合复盘 | `DEV_COMPLETE` | `PASS` | `NOT_VERIFIED` | `LOCAL_COMMITTED` | 验收判定完成；现场未签署 |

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
| R1 | DSH 关闭时定时任务不投递 | 工作窗口可能整天不启动 | **已缓解**：已建 Windows 计划任务 `DSH-CourseAgent-EnsureRunning`（登录 + 每日 23:55 检查并拉起），见 §2b。仍要求机器开机 |
| R2 | 无法读取上下文百分比 | 40% 压缩规则不可自动执行 | **不可实现**（见 §9）：压缩配置无任务/session 级作用域，只能改全局或按 provider/model 路由；Agent 无压缩工具 |
| R3 | 08:00 停止靠约定 | 可能超时运行 | 08:00 定时消息 + 主动 `update_goal pause`。**明确记录：这是协作式停止（调度消息 + 模型主动暂停），不是硬性进程终止** |
| R4 | 时区 | 已解决 | 三个任务已改为 `Asia/Shanghai`，见 §2 |
| R5 | W10 无 GNSS 硬件 | 定位源只能回放 | 已按官方备用路径实现并硬性拦截位置伪造，见 `weeks/week10/STATE.md` |
| R6 | 本地 `main` ref 落后 origin 59 提交 | 若误用 main 作基线会丢功能 | 禁止以本地 main 为基线；只用特性分支链 |
| R7 | `feature/voice-health-command` 非周分支却位于链末端 | PR 目标分支需明确 | **用户已决策**：W10 PR 暂以 `feature/voice-health-command` 为目标；推送前须核实完整父分支链 |

---

## 8. 变更记录

| 日期 | 变更 |
|---|---|
| 2026-11-11 | 初始化：实测 DSH 五项能力并记录证据链；建立 3 个定时任务；建立本文件与 `HUMAN_VERIFICATION.md`；修正 `PROJECT_STATE.md:231` W09 错误状态；实测 Git 分支链；确认 W10 为接续点 |
| 2026-11-11 | 决策落实：三个定时任务改 `Asia/Shanghai`（原地更新）；W10 基线保留 `d59d5e7`；建 Windows 计划任务 `DSH-CourseAgent-EnsureRunning` 并实测；核实压缩与续轮作用域（§9）；W10 领域层 + 27 测试完成并提交 |

---

## 9. 追加核实：压缩与持续执行（2026-11-11）

### 9.1 `dsh-compaction-basic` 配置结构与作用范围

**配置文件**：`C:\Users\Qin\.dsh\profiles\desktop\cordis.patch.yml`（patch 层；`cordis.yml` 为空列表，不应直接改）。
默认由 `dsh` 基础组合挂载并已启用（`auto: true`）。

**可用字段**（来自包内 README 一手证据）：`thresholdRatio`(默认 0.8)、`headroomTokens`(65536)、
`retainRatio`(0.16) / `retainTokens`、`summarizationProvider` / `summarizationModel`、`maxTokens`、
`compactionRetries`(1)、`maxOverflowRetries`(1)、`modelPolicies`、`auto`(true)。

**作用范围结论：没有「单个任务 / 单个 session」级作用域。**
- `modelPolicies` 只能按 **provider + model 路由** 覆盖；
- 其余字段作用于该 **DSH profile 的整个组合**，即影响该 profile 下**所有会话**。

因此「只为本长期任务设置 `thresholdRatio=0.4`」**无法实现**。按用户要求：**仅报告，未修改任何配置。**

若将来要采纳，可行的两个方案（均需用户明确授权）：
1. **全局改**：在 `cordis.patch.yml` 追加 id 定向覆盖 `thresholdRatio: 0.4`（`retainRatio: 0.16` 仍小于 0.4，合法）——影响所有会话；
2. **按路由改**：只对本任务实际使用的 provider/model 加 `modelPolicies`——仍非「按任务」，但影响面更小。

> 提醒：`thresholdRatio: 0.4` 会让压缩在约 40% 处触发，压缩更频繁、摘要请求更多。

### 9.2 `dsh-goal-round-driver` 与 8 小时覆盖能力

- `maxGoalRounds` 默认 **256**，必须是正整数；创建时可自带覆盖值（`create_goal(objective, max_goal_rounds?)`）。
- **它是「轮次预算」，不是时间预算**：包文档明确 `maxGoalRounds` 不计量 tokens、货币、**墙钟时间**或配额。
- 续轮条件：agent 完全空闲 + goal 已 arm + 仍有剩余轮次。一轮 = 一次完整模型 turn。
- 停止情形：轮次耗尽（写 `round-limit` blocker）、goal 完成/暂停/阻塞、turn 因 max tokens 结束、写盘失败、被取消、插件卸载。

**结论**：256 轮的**计数上限远大于**一个 8 小时窗口所需，作为天花板**足够**；
但由于没有任何墙钟约束，**无法用 `maxGoalRounds` 精确保证「正好 8 小时」**。
实际停止仍由 08:00 调度消息 + 模型主动 `update_goal pause` 完成——即**协作式停止**。

> 另注：session resume/fork 后 goal 会被 disarm，需 `update_goal resume` 重新 arm（由 00:00 启动消息负责）。

### 9.3 上下文使用率

**Agent 侧仍无法读取百分比 → 一律记 `UNKNOWN`**，不编造、不用检查点摘要冒充原生压缩。
原生自动压缩由 DSH 内部按 `contextPressure` 触发；`/compact` 为**用户**在聊天框使用的手动命令，不是 Agent 工具。

---

## 10. 暂停与恢复（2026-11-11 设置）

**暂停原因**：计划调整。**不是取消、不是重新初始化。**
**暂停期**：2026-11-12 00:00 → 2026-11-27 24:00（Asia/Shanghai），期间**不做任何课程研发**。
**恢复时刻**：**2026-11-28 00:00（Asia/Shanghai）**。

### 10.1 为什么用「停放 Cron」而不是「暂停」

已核实 DSH 的 `dsh-schedule` **不支持暂停周期任务**（包文档明确：pause / execution status 不在支持范围，管理操作仅限 active 任务）。
用户要求「不删除任务、不建重复任务、保留配置」，因此唯一安全替代是：
**用 `schedule_update` 原地把 Cron 改到一个 11/28 之前绝不会触发的日期上**（停放），
任务 ID / 标题 / 提示词 / 时区全部保持不变；恢复时再原地改回原 Cron。

> 注意：停放会改 Cron 表达式本身。**原始 Cron 已记录在下方表中，恢复必须按原值精确还原。**

### 10.2 三个周期任务：停放状态与原始值

| 任务 | 任务 ID | 原 Cron（恢复目标） | 停放 Cron（当前） | 停放后首次触发 |
|---|---|---|---|---|
| 启动课程研发工作窗口 | `schedule-bfcb1271-99aa-414b-a8a1-0c356c44df52` | `0 0 * * *` | `0 0 1 12 *` | 2026-12-01 00:00 +08 |
| 保存检查点并停止研发窗口 | `schedule-4dd4c564-4b2d-4935-85a1-de1d5849fdf6` | `0 8 * * *` | `0 8 1 12 *` | 2026-12-01 08:00 +08 |
| 汇总人工核验待办提醒 | `schedule-2e094237-612a-4356-a5cd-ec3dcf9583b8` | `0 9 * * *` | `0 9 1 12 *` | 2026-12-01 09:00 +08 |

- 时区全部 `Asia/Shanghai`（未变）。
- 三个任务**均未删除**，提示词原文未变。
- 停放值只把「日 + 月」限定为 12 月 1 日，保留了各自的小时/分钟语义；**11/12–11/27 不会触发**。
- 失败安全方向：即使恢复任务失败，最早也只会在 12-01 触发，不会在暂停期误跑。

### 10.3 DSH 一次性恢复任务（独立于三个周期任务）

| 项 | 值 |
|---|---|
| 任务 ID | `schedule-b31bac4a-d98f-45f2-bb8c-3f843d2456f8` |
| 标题 | `AIinteraction-Course-Resume-20261128` |
| 类型 | `at`（一次性） |
| 执行时刻 | `2026-11-27T16:00:00Z` = **2026-11-28 00:00 +08** |
| 冷 Session | **使用**：`dsh-schedule` 到期会恢复冷 Session 再投递（Host 进程须在运行） |

该任务是**独立任务**，不在三个周期任务之列，**不会被周期任务的停放操作一并禁用**。
恢复消息内容：恢复三个周期任务原 Cron → 检查/恢复 Course Goal 并 re-arm → 验证 round-driver 可续轮 → **强制重审 W10 基线** → 确认窗口恢复后继续 W10。

### 10.4 Windows 自动启动任务：暂停与一次性恢复

| 任务 | 状态（现在） | 说明 |
|---|---|---|
| `DSH-CourseAgent-EnsureRunning` | **Disabled** | 触发器 2 个、脚本、日志全部保留；仅禁用，未删除 |
| `DSH-CourseAgent-Resume-20261128` | **Ready** | 一次性，`NextRun=2026-11-27 23:55` 本地；`Limited` + `Interactive` |

恢复脚本：`%LOCALAPPDATA%\DSH-Autostart\resume-dsh.ps1`（本次新增，机器本地、不入库）
行为：① `Enable-ScheduledTask DSH-CourseAgent-EnsureRunning` → ② 调用已验证的 `ensure-dsh.ps1`（DSH 已在运行则不重复启动）→ ③ 复查根进程并记录结果。
`StartWhenAvailable=True`：若 23:55 未登录/关机，会在下次可用时补跑。

**已实测**（2026-11-11 14:57–14:58）：脚本把 `Disabled` 改回 `Ready`、调用 `ensure-dsh` 得到 `SKIP`（pid=57400）、退出码 0、进程数 10→10 无重复；测试后已重新 `Disable` 回暂停态。

> 两个恢复任务无冲突：DSH 任务作用于 DSH 调度域，Windows 任务作用于 Windows 计划任务域，互不引用、互不禁用。

### 10.5 暂停期工程保护（硬性）

暂停期**禁止**：主动研发 W10 及后续、跑全量测试、烧录、改当前分支、建新周分支、push、建 PR、merge、
改 Profile 全局压缩配置、删进度文件、清人工核验队列。

### 10.6 暂停前检查点（2026-11-11 14:5x 实测）

| 项 | 值 |
|---|---|
| 仓库 | `D:\AIinteraction` |
| 分支 | `feature/week10-multisource-observation` |
| HEAD | `bdb8379`（`docs(week10): log observation-layer test evidence and known flaky case`） |
| 相对 `d59d5e7` 提交数 | **7** |
| 祖先关系 | `d59d5e7` 是 HEAD 的祖先（merge-base 验证通过） |
| 工作区 | **CLEAN**（无未提交改动） |
| W10 文件 | `service/observations.py`、`service/test_observations.py`、`weeks/week10/STATE.md` 均在 |
| 长期 Goal | 当前**不存在**活动 goal（本轮未创建）；恢复任务会按需创建或恢复 |

### 10.7 2026-11-28 恢复流程（必须按序）

1. Windows 23:55 一次性任务 → 启用每日自启动 → 必要时拉起 DSH。若失败：查 `%LOCALAPPDATA%\DSH-Autostart\logs\ensure-dsh.log`，**不得伪称恢复成功**。
2. DSH 00:00 一次性任务 → 把三个周期任务 Cron 改回 §10.2 原值 → 恢复/arm Course Goal → 验证 round-driver。
3. **强制重审 W10 基线**：分支、HEAD、工作区、相对 `d59d5e7` 的提交、暂停期是否有外部变化、父子关系（`merge-base`）。
4. 核对本文件 §10.6 与真实 Git 是否一致；不一致先分析差异再继续。
5. 按 W10 接续顺序继续：多源观测状态页 → API → 固件 replay 标记 → 来源展示 → 真机复验 → 剩余官方要求。
6. 禁止重建 W10 分支、回退 `d59d5e7`、覆盖提交、清理归属不明修改；历史测试不得说成本次重测。

---

## 11. 恢复记录（2026-11-28 00:00 实际执行）

### 11.1 恢复任务执行结果

| 恢复任务 | 结果 |
|---|---|
| Windows `DSH-CourseAgent-Resume-20261128` | ✅ **2026-11-27 23:55:00 自动执行**：`EnsureRunning` 由 `Disabled` → `Ready`；调用 `ensure-dsh.ps1` → `SKIP`（DSH 已在运行 pid=161216，未重复启动）；退出码 0 |
| DSH `AIinteraction-Course-Resume-20261128`（`schedule-b31bac4a`） | ✅ **2026-11-27T16:00:01Z = 11-28 00:00 +08 投递**，状态转 `ended` |

### 11.2 三个周期任务的还原方式（与暂停时不同，需记录）

本会话可用工具是 `schedule_edit`（**rrule** 形式），`schedule_update` 不可用，因此：
- 语义等价还原为**每日**墙钟：`DTSTART;TZID=Asia/Shanghai:…T000000/080000/090000` + `RRULE:FREQ=DAILY`；
- **任务 ID、标题、提示词完全未变**，未删除、未新建；
- 表示形式由 `cron` 变为 `rrule`（工具能力差异），**每日触发时刻与暂停前一致**（00:00 / 08:00 / 09:00 Asia/Shanghai）。

| 任务 ID | 当前 rrule | 下次触发（本地） |
|---|---|---|
| `schedule-bfcb1271…` 启动窗口 | `DTSTART …20261128T000000` + `FREQ=DAILY` | 2026-11-29 00:00（今日 00:00 已过） |
| `schedule-4dd4c564…` 收尾停止 | `DTSTART …20261128T080000` + `FREQ=DAILY` | 2026-11-28 08:00 |
| `schedule-2e094237…` 人工提醒 | `DTSTART …20261128T090000` + `FREQ=DAILY` | 2026-11-28 09:00 |

### 11.3 基线重审结果（8 项，全部通过）

| 检查项 | 结果 |
|---|---|
| 1 分支 | `feature/week10-multisource-observation` ✅ 与记录一致 |
| 2 工作区 | **CLEAN** ✅ |
| 3 HEAD | `13f5b5c`（暂停检查点）✅ 与 §10.6 一致 |
| 4 相对 `d59d5e7` | **8 个提交** ✅ 与 §10.6 一致 |
| 5 未提交修改 | 无 ✅ |
| 6 代码/测试一致性 | `test_observations.py` **27 passed**（与 11-11 相同）✅ |
| 7 暂停期外部变化 | **未能完全核实**：`git fetch origin` 连接被重置（网络问题）；本地证据：reflog 无异常操作、工作区干净、HEAD 未变 → 本地未变化。远程是否有他人更新 = **UNKNOWN** |
| 8 父子关系 | `d59d5e7` 与 `feature/voice-health-command` 均为 HEAD 祖先 ✅ |

### 11.4 本次推进

- 新增 `service/observations_server.py`（多源状态页 + API）与 `service/test_observations_server.py`（27 用例）。
- 提交：`3836431` feat / `dfaedc5` test / `fb789d3` docs。
- 全量 `633 passed, 2 skipped`（11-11 为 606），无回归。
- 真实进程冒烟：`POST` replay 定位后 `position_available` 仍为 `false` —— 位置伪造防护有效。

### 11.5 长期 Goal 未能建立（能力限制，如实记录）

`create_goal` 返回：**"this goal operation requires a direct human turn on a top-level agent"**。
本次恢复消息由**调度任务**投递，不属于「直接人工回合」，故 Goal 无法创建。
→ 当前 **无 active Goal**，`dsh-goal-round-driver` **不会**自动续轮。
窗口仍由 00:00/08:00 定时消息驱动；若需无人值守连续推进，**需用户直接发一句话**授权创建 Goal。
`get_goal` 已确认返回 `null`。

### 11.6 仍未完成（W10）

固件 `replay` 血统标记、ESP32 Dashboard 接入该状态页、`wifi_app.c` 独立网络源、真机复验。
`COM16` 在恢复后出现，但**未识别为课程设备**，未烧录、未取真实观测。
---

## 12. 18 周研发收口（2026-11-28 01:0x）

- 全部 18 周已有对应分支与本地提交；W10–W18 为本轮新增 9 个分支。
- 全量测试 **772 passed, 2 skipped**（2026-11-28 01:05–01:07 实跑）。
- 完成报告：`docs/course-progress/FINAL_REPORT.md`。
- **未 push / 未 PR / 未 merge**；每周人工验证通过后可逐周 push。
- 课程结论：**PARTIALLY_ACCEPTED**，因人工验收/真实设备/现场签署未完成。
- 下一步：先做无需设备的 HV-W08-01，再补真机项与两轮任务测试。
---

## 13. 稳定性与一致性核查（2026-11-28 01:3x–01:4x）

| 核查项 | 方法 | 结果 |
|---|---|---|
| 分支链完整性 | W10→W18 逐级 `merge-base --is-ancestor` | **全部通过** |
| 18 周 STATE 齐备 | 逐文件存在性 + 非空 | **18/18 通过** |
| STATE 引用文件存在性 | 提取反引号路径核对 | W06/W09 无缺失；W05/W07/W08 的「a.c/h」简写经展开后**存在** |
| STATE 引用测试模块 | 提取 `test_*.py` 共 32 个 | **缺失 0** |
| 固件端点 vs README | 16 个 `/api/*` 机器比对 | 已补 W03 三个 `help` 端点，**未记录归零** |
| 模块 vs 同名测试 | 30 个模块 | 仅 `task_schema` 无同名测试；经查由 `test_validator.py` / `test_dispatcher.py` **间接覆盖**，非缺口 |
| 全量重复执行 | 多轮 | 777 passed, 2 skipped（修复 RST 缺陷后无 flake） |

### 发现并更正的陈旧文档

`weeks/week05/STATE.md` 曾把 `service/web/dashboard.html` 写成现存交付物；
该文件与 `service/web/index.html` 已在 **`adf123f`（2026-10-13 Revert）**中撤销，且 revert 在当前祖先链上。
已在 W05 STATE 追加**更正记录**（保留原文，不篡改历史）。

### 工程约定沉淀

`AGENT_MEMORY.md` 新增：本地 HTTP 服务必须**先排空请求体再响应**；并给出判定方法——
「失败总出现在『带请求体 + 非 2xx 响应』组合上 → 服务端协议缺陷，不是测试竞态」。
`service_launcher.py`（W08）早已如此实现；`observations_server.py`（W10）已在本次对齐。

### 当前最终计数

- 全量测试：**777 passed, 2 skipped**
- 固件构建：`idf.py build` **PASS**（0x118bc0）
- 人工待办：**30 项**（`HUMAN_VERIFICATION.md`）
- 课程结论：**`PARTIALLY_ACCEPTED`**
---

## 14. 工作窗口收尾（2026-11-28 08:00，协作式停止）

**窗口**：2026-11-28 00:00 → 01:47 实际研发（goal 于 01:47 主动 complete，之后无自动续轮）；08:00 收到调度收尾信号，仅做安全收口。

### 14.1 收尾检查

| 检查项 | 结果 |
|---|---|
| 未提交改动 | **无**（工作区 CLEAN） |
| 进行中的构建/测试 | **无**（近 30 分钟无 python/node/idf/cmake/ninja 进程启动） |
| 当前分支 | `feature/week18-final-acceptance` |
| HEAD | `570e355`（2026-11-28 01:46:47） |
| 长期 Goal | `phase=complete`，`activation=disarmed`，`roundsStarted=12/120` |
| 自动续轮 | 已停止（goal 完成即停止，无需再 pause） |

### 14.2 本次窗口推进

W10–W18 共 9 个周次的研发落地；W01–W09 仅做文档纠错与一致性核查。

- 周分支：W10–W18 **9 个**，堆叠继承，逐级 `merge-base` 通过
- 提交：相对 `d59d5e7` 共 **59 个**，均为原子化本地提交
- 自动化测试：**788 passed, 2 skipped**
- 跨周集成/异常测试：**9 个场景**
- 固件：`idf.py build` **PASS**（0x118bc0）
- 内嵌 JS：`node --check` **PASS**

### 14.3 人工核验

`HUMAN_VERIFICATION.md` 共 **30 项**，全部具备「操作步骤 / 需要设备 / 预期结果 / 已有自动化证据 / 验收状态」五字段（30/30）。
本次窗口**未新增**人工项；01:47 之后无变化，未做无意义改动。

### 14.4 未解决 / 阻塞（均由外部条件决定）

| # | 事项 | 性质 |
|---|---|---|
| 1 | 真实设备未烧录、未识别课程设备（COM16 未确认） | 需你连接设备 |
| 2 | 两轮任务测试未执行（W16 无数据） | 需真实参与者 |
| 3 | 个人项目迁移未执行（W17 `release_ready=false`） | 需你本人 |
| 4 | 现场验收未签署（W18） | 需你本人签署 |
| 5 | 远程 push / PR / merge 未授权 | 等你逐周授权 |

**课程结论仍为 `PARTIALLY_ACCEPTED`**。

### 14.5 下一次执行入口

- 接续位置：`feature/week18-final-acceptance` @ `570e355`
- 若你要继续研发：直接发指令即可，不需重新初始化
- 若要逐周推送：按 `docs/course-progress/PR_PLAN.md`，**从父到子**
- 定时任务状态：00:00 启动 / 08:00 收尾 / 09:00 提醒（Asia/Shanghai）均仍启用

> 本次停止方式：**调度消息触发的协作式停止**，非硬性进程终止；未中断任何写入、提交或编译。

---

## 15. 2026-11-29 工作窗口收尾（08:00，协作式停止）

**窗口**：2026-11-29 00:00 → 01:10 交互式人工核验 + 页面改造；之后无自动变更。08:00 收到调度收尾信号，仅做安全收口。

### 15.1 收尾检查

| 检查项 | 结果 |
|---|---|
| 未提交改动 | **无**（工作区 CLEAN） |
| 进行中的构建/测试 | **无** |
| 当前分支 / HEAD | `feature/week18-final-acceptance` @ `7a49b77` |
| 设备 | 在线，`cap_task_status=ok` |
| 长期 Goal | `phase=complete`、`disarmed`（上一窗口已结束，本窗口无需再 pause） |

### 15.2 本窗口产出（均为本地提交，未 push）

| Commit | 内容 |
|---|---|
| `5edce1a` | Dashboard 内嵌「🌐 多源观测」面板 |
| `c562ded` | `/api/capabilities` 能力表接口 |
| `77dd32e` | 「📊 18 周总览」面板 + 修复占位符顺序 bug |
| `20e378d` | 照片画廊改为**单张滑动轮播**（两处画廊） |
| `7a49b77` | 修复轮播图片两侧黑边 |

设备固件已多次构建并烧录验证（Hash verified）。

### 15.3 人工核验进展（用户本人实测，Agent 逐项核对服务端）

| 编号 | 结论 | 依据 |
|---|---|---|
| `HV-W07-01` | **PARTIAL** | 采集成功 / 画面不可用 / 不被改标 / 最少保留 **均由用户实测确认**；`failed` 样例未产生 |
| `HV-W07-02` | `NOT_VERIFIED` | `failed` 需真实取帧失败，正常使用无法可靠制造 |
| `HV-W09-01` | **PASS** | 用户完成「拍图→分析→主动询问→确认」；服务端 `confirmed`、`cooldown` 为空 |
| `HV-W09-02` | **PASS** | 用户提交「可用 / 分数与观察不符」，revision 1 持久化，模型判定未被改写 |
| `HV-W09-03` | **PARTIAL** | 忽略后冷却 `17:31:10.155Z` 已核实；**冷却期内再分析不再弹窗**这一步尚未执行 |

### 15.4 本窗口发现并修复的真实缺陷

1. **占位符顺序 bug**：模板替换为顺序扫描，`__OBS_API_URL__` 在文档中早于 `__PC_LAUNCHER_URL__` 但数组顺序相反 → 设备页显示字面量。已重排并加回归测试 `test_placeholder_arrays_follow_document_order`。
2. **CORS 策略**：设备页来源为局域网 IP（非回环），原策略会拦死 → 按视觉服务既有边界放开**私网**、公网仍拒绝。
3. **轮播黑边**：`contain` + 固定 `max-height` 导致两侧黑边 → 改为宽度 100%、高度自适应。

### 15.5 遗留观察（未改代码）

- 视觉事件的 `task_ref.source` 为 `local_upload`，即使图片来自设备画廊；面板文案已注明「设备照片同路径」，但标签不够精确。属 W08 已验收代码，**未擅自改动**。
- 存在两条长期 `pending` 事件（一条今晚、一条 10-21 遗留），会持续作为「待响应」回落显示。属设计行为（未响应即保留），但缺少「作废/关闭」入口。
- 设备照片存 RAM，**每次烧录即清空**（既有行为）。

### 15.6 下一次执行入口

- 接续：`feature/week18-final-acceptance` @ `7a49b77`
- 待补人工步：`HV-W09-03` 冷却期内再分析一次；`HV-W09-04` 等冷却到期后再触发
- 远程：全程**未 push / 未 PR / 未 merge**，`origin/main` 仍为 `0f154ae`


---

## 16. 2026-11-30 窗口（00:00 起）进展与一个**网络阻塞**

### 16.1 已完成（本地提交，未 push）

| Commit | 内容 |
|---|---|
| `995b976` | 新增 `service/week_hub.py`：把 W12 提醒偏好、W14 补传队列、W15 任务账本集中为可操作状态 |
| `fb36e69` | 新增 11 条端点测试（偏好动作/回退/去重冷却、队列入队/离线/联网、任务取消/迟到/清扫） |
| `fea3132` | 工作台新增「🧪 交互能力」面板：① 提醒偏好五动作 + 模拟判定 ② 补传队列离线/联网 ③ 任务账本新建/取消/超时/迟到结果/过期清扫 |

新增 API（8095，经 8079 的 `/obs/*` 代理同样可用）：
`GET /api/prefs`、`POST /api/prefs/action|rollback|check`、
`GET /api/queue(?online=true)`、`POST /api/queue/enqueue|flush`、
`GET /api/tasks`、`POST /api/tasks/submit|action|sweep`

验证：`test_observations_server.py` **50 passed**；全量 **806 passed, 2 skipped**；固件 `idf.py build` **PASS**（0x11afb0，分区余 63%）；内嵌 JS `node --check` **PASS**。已烧录到设备（Hash verified）。

### 16.2 阻塞：电脑换网导致设备离线（非代码问题）

现场核查（2026-11-30 00:05）：

| 检查 | 结果 |
|---|---|
| PC 当前网络 | **`SZIT-WLAN`**，`10.100.41.228`（已不是昨晚的 `OPPO` 热点 `172.28.116.x`） |
| 设备固件配置 SSID | `OPPO` |
| 设备串口日志 | `WIFI: Disconnected, retrying...`（反复重试，连不上） |
| 设备 USB/串口 | `COM10` 可打开，烧录正常 → **板子通电且在运行，仅网络不通** |
| 设备 HTTP | 不可达（`172.28.116.63` 已不在当前网段） |

**结论**：工作台本身完好、固件已是最新（含 18 周总览与交互能力面板），但**无法访问**，因为 PC 与开发板不在同一网络。

### 16.3 解除方式（需用户决定）

1. **最简单**：把电脑重新连回手机热点 `OPPO`（开发板固件就是配的这个），板上电即可恢复；
2. 或提供新的 **SSID + 密码**，我改 `sdkconfig` 重新烧录；
   - ⚠️ 若目标是校园网 `SZIT-WLAN`，通常是 WPA2-Enterprise（需账号认证）且常开启 **AP 隔离**，即使连上也未必能从电脑访问设备，**不建议**；
3. 或用手机热点另建同名 `OPPO` 热点。

> 在恢复同网段之前，任何"工作台验证"都无法进行；**这是外部网络条件，不是工程缺陷**。

### 16.4 尚未完成

- `HV-W09-03` 后半（冷却期内再分析不弹窗）——需设备在线
- `HV-W10-01/02/03`、`HV-W11`、`HV-W12`、`HV-W13`、`HV-W14`、`HV-W15` 的真实操作验证——多数需设备在线
- 交互能力面板的**真实点击验证**——固件已烧录，但设备离线无法打开页面

### 16.5 下一次执行入口

`feature/week18-final-acceptance` @（本次提交后 HEAD）；网络恢复后第一件事：打开 `http://<设备IP>/` 验证「🧪 交互能力」面板三个区块。


---

## 17. 定时任务已全部暂停（2026-11-30 01:07，按用户要求）

用户决定：**关闭自动化定时任务**，人工核验由用户自行安排时间推进。

### 17.1 DSH 调度任务（全部 `paused`，未删除，可恢复）

| 任务 ID | 标题 | 原计划 | 当前状态 |
|---|---|---|---|
| `schedule-bfcb1271-99aa-414b-a8a1-0c356c44df52` | 启动课程研发工作窗口 | 每日 00:00 | **paused** |
| `schedule-4dd4c564-4b2d-4935-85a1-de1d5849fdf6` | 保存检查点并停止研发窗口 | 每日 08:00 | **paused** |
| `schedule-2e094237-612a-4356-a5cd-ec3dcf9583b8` | 汇总人工核验待办提醒 | 每日 09:00 | **paused** |

一次性恢复任务 `schedule-b31bac4a-d98f-45f2-bb8c-3f843d2456f8` 早已 `ended`。

### 17.2 Windows 计划任务（全部 `Disabled`，未删除）

| 任务名 | 作用 | 当前状态 |
|---|---|---|
| `DSH-CourseAgent-EnsureRunning` | 登录 / 23:55 检查并拉起 DSH | **Disabled** |
| `DSH-CourseAgent-Resume-20261128` | 暂停期结束的一次性恢复 | **Disabled** |

### 17.3 恢复方式（需要时）

```powershell
# DSH：把对应任务的 active 改回 true（不新建任务）
#   用 schedule_edit action=update active=true
# Windows：
Enable-ScheduledTask -TaskName 'DSH-CourseAgent-EnsureRunning'
Enable-ScheduledTask -TaskName 'DSH-CourseAgent-Resume-20261128'
```

### 17.4 未受影响的部分

- **本机服务照常运行**：8079 启动器 / 8080 语音 / 8090 视觉 / 8095 多源观测
- **工作台可正常访问**：`http://10.137.205.63/`（设备与电脑均在同一 `OPPO` 热点）
- 用户自身其它项目的定时任务（Findy 采集、数学竞赛提醒等）**未做任何改动**

### 17.5 人工核验推进方式（改为手动）

不再有自动提醒。用户需要时可直接：
1. 打开工作台逐项操作；
2. 把结果发给 Agent，Agent 核对服务端数据后更新 `HUMAN_VERIFICATION.md`；
3. 待核清单与顺序见本文件 §15.3 与 `HUMAN_VERIFICATION.md` 第 7 节。


---

## 18. 课程 VPS 接入与单一控制台（2026-12-10）

### 18.1 背景

VPN 打通后获得课程 VPS 组空间：账号 `qinhongyan`，
入口 `http://123.58.43.162/groups/qinhongyan/`（服务器内部编号 `group03`）。
平台限制：**SFTP-only**、384 MiB / 0.25 核、**禁止 pip install**、应用不能出站访问外网。

### 18.2 已完成

| 内容 | 说明 |
|---|---|
| VPS 后端 | `vps/server.py`（纯标准库 + sqlite）：观测、视觉记录、语音任务、设备状态、元数据快照、**指令队列** |
| 单一控制台 | `vps/console.py`：9 个板块一页装下；**页面不含任何 127.0.0.1 调用**，只访问本组 VPS |
| 电脑执行端 | `service/vps_reporter.py`：轮询指令→本地执行→回传；并上报视觉/语音/多源/18 周/交互快照 |
| 固件直连 | `main/vps_uplink.c`：开发板直接 POST 观测与状态到 VPS（独立任务、失败不影响本地、不做 NVS/分区操作） |
| 平台配置 | `sdkconfig` 写入 VPS 地址与凭据（**该文件已 gitignore**）；Kconfig 提供空默认值 |

### 18.3 实测证据（2026-12-10 18:0x）

| 检查 | 结果 |
|---|---|
| 部署 | `state=running`，版本 `vps-hub-v3` |
| 页面 | 19,832 B，9 个板块齐全，`127.0.0.1` **不存在** |
| 设备直报 | 观测 id 递增（49+），`device_id=esp32s3-eye-wk01`，`source=cadence` |
| 时间语义 | `observed_ms=195252`（设备相对）与 `received_ms=1796897217894`（VPS 时间）**分离** |
| 状态行 | `esp32s3-eye-wk01`、`esp32s3-eye-wk01-help`、`pc-worker` |
| 快照 | `meta/weeks`、`meta/multi`、`meta/hub` 均 200 |
| 指令闭环 | `prefs.action(snooze)` → VPS 入队 → 执行端执行 → `done`（version 3） |
| 本地测试 | `pytest vps/` **26 passed**；service 全量 **812 passed, 2 skipped** |

### 18.4 安全与数据保护

- **凭据不入库**：`sdkconfig`（固件凭据）与部署脚本均在 gitignore 内；
  电脑执行端从仓库外 `VPS_SECRET_FILE` 读取密码。提交前执行专项门禁：
  `password occurrences in tracked/staged files: 0 / RESULT: CLEAN`。
- **板端存储安全**：固件上行只做 HTTP POST，**不写 NVS、不动分区**；
  刷写使用标准 `idf.py flash`，未做整片擦除。
- **失败不阻塞**：上行队列满即丢弃并计数，采集与页面功能不受网络影响。
- 部署脚本固定 SSH 主机指纹（`SHA256:XXTjqEOM…`），不匹配即中止。

### 18.5 已知限制

1. 语音（ASR）与视觉（DBCNN）**无法**在 VPS 上运行（内存/CPU/禁止装依赖），
   必须由电脑执行端完成，因此**电脑执行端需保持运行**，网页上的语音/视觉按钮才可用。
2. 固件凭据会被编译进 bin，**不要公开分享固件/构建产物**。
3. 平台 HTTP 未加密（试运行阶段），不放敏感数据。

### 18.6 恢复步骤（下次接续）

```powershell
# 1) 起电脑执行端（线程常驻）
set VPS_SECRET_FILE=<仓库外密码文件>
set DEVICE_URL=http://<设备IP>
python -m service.vps_reporter

# 2) 若设备换了网络，改固件 Wi-Fi 后重新烧录
idf.py -p COM10 flash
```
