# 推送与 PR 计划（逐周验证 → 逐周推送）

> 回答：「可以一周一周人工验证后一周一周 push 吗？」
> **可以。** 每个周分支独立推送，远端历史仍是逐 commit；不会变成「一大堆 push」。
> **唯一**会产生大包的做法是把所有分支留到最后一次性推。

---

## 1. 分支堆叠关系（已用 `merge-base` 验证）

```
origin/main 0f154ae
└─ feature/week08-vision-feedback      f3b3085   [已合并 origin/main]
   └─ feature/week08-service-autostart 8e6e573  [已推送, 未合并]
      └─ feature/week09-proactive-vision-event 35f3718  [已推送, 未合并]
         └─ feature/voice-health-command   d59d5e7  [已推送, 未合并]
            └─ feature/week10-multisource-observation  1cdc41f
               └─ feature/week11-context-assembly       7468241
                  └─ feature/week12-user-correction     0509a2b
                     └─ feature/week13-ondevice-inference e3e95fc
                        └─ feature/week14-offline-resilience 744d419
                           └─ feature/week15-task-resilience  9efeb6f
                              └─ feature/week16-usability-testing 0ac38ec
                                 └─ feature/week17-release-migration 7a1cf28
                                    └─ feature/week18-final-acceptance ← 当前 tip
```

> 注：`4…` 之后的 tip 会随本轮后续提交前移，推送前请以 `git log -1` 实测为准。

## 2. 逐周推送顺序（严格从父到子）

**必须先推父分支，再推子分支**；否则子分支会把未推送的父提交一并带上，远端看起来像"突然多出一大段"。

```powershell
# 第 1 周（若 voice-health-command 尚未合并，先推它）
git push origin feature/voice-health-command

# W10
git push origin feature/week10-multisource-observation
# W11
git push origin feature/week11-context-assembly
# W12
git push origin feature/week12-user-correction
# W13
git push origin feature/week13-ondevice-inference
# W14
git push origin feature/week14-offline-resilience
# W15
git push origin feature/week15-task-resilience
# W16
git push origin feature/week16-usability-testing
# W17
git push origin feature/week17-release-migration
# W18
git push origin feature/week18-final-acceptance
```

**绝不使用**：`git push --all`、`git push --mirror`、裸 `git push`、`--force`。

## 3. PR 目标分支（堆叠 PR）

| PR | 源分支 | **目标分支** |
|---|---|---|
| #A | `feature/week10-multisource-observation` | `feature/voice-health-command` |
| #B | `feature/week11-context-assembly` | `feature/week10-multisource-observation` |
| #C | `feature/week12-user-correction` | `feature/week11-context-assembly` |
| #D | `feature/week13-ondevice-inference` | `feature/week12-user-correction` |
| #E | `feature/week14-offline-resilience` | `feature/week13-ondevice-inference` |
| #F | `feature/week15-task-resilience` | `feature/week14-offline-resilience` |
| #G | `feature/week16-usability-testing` | `feature/week15-task-resilience` |
| #H | `feature/week17-release-migration` | `feature/week16-usability-testing` |
| #I | `feature/week18-final-acceptance` | `feature/week17-release-migration` |

**父 PR 合并后可重定基线**：若 `feature/voice-health-command` 已并入 `main`，则把 PR #A 的目标改为 `main`，其余保持不变。

## 4. 为什么要从父到子推

推送分支 = 推送该分支上**所有未被远端含有的提交**。所以：

- 先推父：子分支推送时只需传自己那几笔 → 远端整洁
- 先推子：父分支的提交会被一起带上去；之后再推父分支时远端会显示"已存在"，历史仍逐 commit，但**推送顺序在时间线上会显得奇怪**

## 5. 逐周验证建议流程

```
① 检出该周分支 → 本地跑测试 → 你人工验收该项
② 通过 → git push origin <该分支>（单独授权一次）
③ 在 GitHub 建 PR，目标 = 表中父分支
④ 你审查并合并
⑤ 下一周重复
```

未通过就**不推该分支**，修复后在该分支追加提交（不改写历史）。

## 6. 红线（本项目长期有效）

- 未经逐次授权**不得** push / 建 PR / merge
- **不得** force push
- **不得**合并功能分支到 `main`（由用户本人执行）
- 推送前确认：工作区干净、测试结果真实、安全检查通过