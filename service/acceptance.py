"""Week 18 — 现场验收与联合复盘。

官方要求（W18，理论0＋实践4学时）：
- 现场运行核心任务，**抽测一个异常恢复**；核对真实模型、实体操作、运行位置、数据来源及版本；
- 联合评价、个人补充答辩与成果归档；总结后续课程要深化的问题。

当堂验证（硬性）：
- **运行结果与报告必须一致**；
- **未完成能力必须明确列出**；
- **只有视频或模拟输出，不认定相应实物/模型能力达成**。

本模块只做**验收证据分级与结论判定**，不代替用户签署验收。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Optional

__all__ = [
    "EvidenceLevel",
    "AcceptanceStatus",
    "AcceptanceItem",
    "AcceptanceReport",
    "FinalVerdict",
]

# 证据强度由弱到强；实物/模型能力要求 >= REAL_DEVICE
_STRENGTH = {
    "none": 0,
    "simulation": 1,
    "video": 2,
    "automated_test": 3,
    "human_manual": 4,
    "real_device": 5,
}


class EvidenceLevel(str, Enum):
    NONE = "none"
    SIMULATION = "simulation"
    VIDEO = "video"
    AUTOMATED_TEST = "automated_test"
    HUMAN_MANUAL = "human_manual"
    REAL_DEVICE = "real_device"


class AcceptanceStatus(str, Enum):
    NOT_VERIFIED = "not_verified"
    PASS = "pass"
    FAIL = "fail"
    NOT_APPLICABLE = "not_applicable"


class FinalVerdict(str, Enum):
    FULLY_ACCEPTED = "FULLY_ACCEPTED"
    PARTIALLY_ACCEPTED = "PARTIALLY_ACCEPTED"
    NOT_ACCEPTED = "NOT_ACCEPTED"


@dataclass(frozen=True)
class AcceptanceItem:
    """一条验收项。`requires_real_device` 决定所需最低证据强度。"""

    item_id: str
    requirement: str
    evidence_level: EvidenceLevel = EvidenceLevel.NONE
    status: AcceptanceStatus = AcceptanceStatus.NOT_VERIFIED
    evidence: str = ""
    requires_real_device: bool = False
    notes: str = ""

    def __post_init__(self) -> None:
        if not self.item_id.strip() or not self.requirement.strip():
            raise ValueError("验收项必须有编号与要求描述")
        if self.status is AcceptanceStatus.PASS:
            if self.evidence_level is EvidenceLevel.NONE:
                raise ValueError(f"{self.item_id}: PASS 必须给出证据等级，不能空口通过")
            if not self.evidence.strip():
                raise ValueError(f"{self.item_id}: PASS 必须给出可核实证据")
            if self.requires_real_device and _STRENGTH[self.evidence_level.value] < _STRENGTH["real_device"]:
                raise ValueError(
                    f"{self.item_id}: 实物/模型能力要求 real_device 证据；"
                    f"视频/模拟/自动化测试不足以判定通过"
                )

    @property
    def passed(self) -> bool:
        return self.status is AcceptanceStatus.PASS

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "requirement": self.requirement,
            "evidence_level": self.evidence_level.value,
            "status": self.status.value,
            "evidence": self.evidence,
            "requires_real_device": self.requires_real_device,
            "notes": self.notes,
        }


@dataclass
class AcceptanceReport:
    """汇总报告：结论必须由条目真实状态推出，不得手工宣称。"""

    course_version: str
    generated_at: str
    items: list[AcceptanceItem] = field(default_factory=list)
    signer: Optional[str] = None      # 人工验收签署人，Agent 不得代填
    unresolved: list[str] = field(default_factory=list)

    def add(self, item: AcceptanceItem) -> None:
        if any(i.item_id == item.item_id for i in self.items):
            raise ValueError(f"验收项编号重复: {item.item_id}")
        self.items.append(item)

    def add_unresolved(self, note: str) -> None:
        if not note.strip():
            raise ValueError("未解决项必须有描述")
        self.unresolved.append(note)

    # ---- 统计 ----

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in AcceptanceStatus}
        for i in self.items:
            out[i.status.value] += 1
        return out

    def failed_items(self) -> list[AcceptanceItem]:
        return [i for i in self.items if i.status is AcceptanceStatus.FAIL]

    def not_verified_items(self) -> list[AcceptanceItem]:
        return [i for i in self.items if i.status is AcceptanceStatus.NOT_VERIFIED]

    def verdict(self) -> FinalVerdict:
        """只有「全部适用项 PASS + 人工已签署」才是 FULLY_ACCEPTED。"""
        applicable = [i for i in self.items if i.status is not AcceptanceStatus.NOT_APPLICABLE]
        if not applicable:
            return FinalVerdict.NOT_ACCEPTED
        if self.failed_items():
            return FinalVerdict.NOT_ACCEPTED
        if self.not_verified_items() or self.unresolved:
            return FinalVerdict.PARTIALLY_ACCEPTED
        if not self.signer:
            # 全部通过但无人签署 → 仍不能称 FULLY_ACCEPTED
            return FinalVerdict.PARTIALLY_ACCEPTED
        return FinalVerdict.FULLY_ACCEPTED

    def to_dict(self) -> dict[str, Any]:
        v = self.verdict()
        return {
            "course_version": self.course_version,
            "generated_at": self.generated_at,
            "counts": self.counts(),
            "items": [i.to_dict() for i in self.items],
            "unresolved": list(self.unresolved),
            "signer": self.signer,
            "verdict": v.value,
            "fully_accepted": v is FinalVerdict.FULLY_ACCEPTED,
            "note": (
                "结论由条目真实状态推出；未完成能力已明确列出。"
                "Agent 不得代替用户签署最终验收。"
            ),
        }


def build_report(
    *,
    course_version: str,
    generated_at: str,
    items: Iterable[AcceptanceItem],
    signer: Optional[str] = None,
    unresolved: Optional[Iterable[str]] = None,
) -> AcceptanceReport:
    rep = AcceptanceReport(
        course_version=course_version, generated_at=generated_at, signer=signer
    )
    for it in items:
        rep.add(it)
    for note in unresolved or []:
        rep.add_unresolved(note)
    return rep