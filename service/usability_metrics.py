"""Week 16 — 用任务与运行数据检验体验。

官方要求（W16）：
- 讲清测试任务、观察记录、**任务完成率**、**状态理解**、**误触发**与**恢复成功率**；
- 说明**小样本的范围与局限**；
- 组织第二轮任务测试，与第 9 周同类任务对照；记录成功/失败、等待与误解；
- 对照系统日志与用户行为，确定少量优先修复项。

硬性约束（当堂验证）：
- 保留**失败尝试与样本数**，不得只报成功；
- 满意度评价**不能替代**任务成功证据；
- 同伴结论**不得外推**到儿童/老人等目标人群；
- **不得补造参与者或数据**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Optional

__all__ = [
    "TaskOutcome",
    "ParticipantKind",
    "RunRecord",
    "compute_metrics",
    "compare_rounds",
    "SAMPLE_CAVEAT",
]

SAMPLE_CAVEAT = (
    "小样本（n<5）仅用于形成性改进，不构成统计代表性或可用性证明；"
    "同伴测试结论不得外推到儿童、老人等目标人群。"
)


class TaskOutcome(str, Enum):
    SUCCESS = "success"
    FAIL = "fail"
    PARTIAL = "partial"
    ABANDONED = "abandoned"


class ParticipantKind(str, Enum):
    PEER = "peer"            # 同伴测试
    TARGET_USER = "target"   # 目标用户
    SELF = "self"            # 自测（不得当作用户体验）


@dataclass(frozen=True)
class RunRecord:
    """一条原始测试记录。必须可追溯到版本与参与者编号。"""

    participant_id: str
    build_version: str
    task: str
    outcome: TaskOutcome
    duration_ms: Optional[int] = None
    help_count: int = 0
    misunderstood: bool = False
    recovered: Optional[bool] = None
    kind: ParticipantKind = ParticipantKind.PEER
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.participant_id.strip():
            raise ValueError("必须记录参与者匿名编号，不得留空")
        if not self.build_version.strip():
            raise ValueError("必须记录构建版本，否则无法复现")
        if self.duration_ms is not None and self.duration_ms < 0:
            raise ValueError("duration_ms 必须非负")
        if self.help_count < 0:
            raise ValueError("help_count 必须非负")

    @property
    def success(self) -> bool:
        return self.outcome is TaskOutcome.SUCCESS

    def to_dict(self) -> dict[str, Any]:
        return {
            "participant_id": self.participant_id,
            "build_version": self.build_version,
            "task": self.task,
            "outcome": self.outcome.value,
            "duration_ms": self.duration_ms,
            "help_count": self.help_count,
            "misunderstood": self.misunderstood,
            "recovered": self.recovered,
            "kind": self.kind.value,
            "notes": self.notes,
        }


def _rate(num: int, den: int) -> Optional[float]:
    return None if den == 0 else round(num / den, 4)


def compute_metrics(records: Iterable[RunRecord]) -> dict[str, Any]:
    """从原始记录算指标。分母为 0 时返回 None，绝不写 0% 冒充数据。"""
    recs = list(records)
    n = len(recs)
    if n == 0:
        return {
            "n": 0,
            "completion_rate": None,
            "state_understanding_rate": None,
            "recovery_rate": None,
            "mean_help_count": None,
            "mean_duration_ms": None,
            "by_kind": {},
            "caveat": SAMPLE_CAVEAT,
            "note": "无记录，未计算任何比率",
        }

    successes = sum(1 for r in recs if r.success)
    understood = sum(1 for r in recs if not r.misunderstood)
    recovered_known = [r for r in recs if r.recovered is not None]
    recovered_ok = sum(1 for r in recovered_known if r.recovered)
    durations = [r.duration_ms for r in recs if r.duration_ms is not None]

    by_kind: dict[str, dict[str, Any]] = {}
    for kind in ParticipantKind:
        sub = [r for r in recs if r.kind is kind]
        if not sub:
            continue
        by_kind[kind.value] = {
            "n": len(sub),
            "completion_rate": _rate(sum(1 for r in sub if r.success), len(sub)),
        }

    return {
        "n": n,
        "completion_rate": _rate(successes, n),
        "state_understanding_rate": _rate(understood, n),
        "recovery_rate": _rate(recovered_ok, len(recovered_known)),
        "recovery_denominator": len(recovered_known),
        "mean_help_count": round(sum(r.help_count for r in recs) / n, 2),
        "mean_duration_ms": (
            round(sum(durations) / len(durations), 1) if durations else None
        ),
        "failures": [
            {
                "participant_id": r.participant_id,
                "task": r.task,
                "outcome": r.outcome.value,
                "notes": r.notes,
            }
            for r in recs
            if not r.success
        ],
        "by_kind": by_kind,
        "caveat": SAMPLE_CAVEAT if n < 5 else "",
        "small_sample": n < 5,
    }


def compare_rounds(
    round1: Iterable[RunRecord], round2: Iterable[RunRecord]
) -> dict[str, Any]:
    """两轮对照。要求同任务集合，且分别标注版本。"""
    r1, r2 = list(round1), list(round2)
    m1, m2 = compute_metrics(r1), compute_metrics(r2)

    t1 = {r.task for r in r1}
    t2 = {r.task for r in r2}
    common = t1 & t2

    versions1 = sorted({r.build_version for r in r1})
    versions2 = sorted({r.build_version for r in r2})

    same_build = bool(versions1) and versions1 == versions2

    delta = None
    if m1["completion_rate"] is not None and m2["completion_rate"] is not None:
        delta = round(m2["completion_rate"] - m1["completion_rate"], 4)

    return {
        "round1": m1,
        "round2": m2,
        "common_tasks": sorted(common),
        "task_overlap": _rate(len(common), len(t1 | t2) or 1),
        "completion_rate_delta": delta,
        "versions": {"round1": versions1, "round2": versions2},
        "same_build": same_build,
        "comparable": bool(common) and not same_build,
        "caveat": SAMPLE_CAVEAT,
        "warning": (
            "两轮使用同一构建版本，改进效果无法归因于修改。"
            if same_build
            else ("两轮无共同任务，不可直接比较。" if not common else "")
        ),
    }