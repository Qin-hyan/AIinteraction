"""Week 17 — 完成改进与个人项目迁移。

官方要求（W17）：
- 讲清**优先级、回归测试、模块复用**；
- 每人说明一项**基于证据的修改**和**个人项目迁移方案**；
- 保留 2 学时集中修复、补验与迁移实现；替换一个输入/模型结果/反馈场景；
- 运行核心用例并整理**发布索引**。

当堂验证：个人能解释**输入、状态、输出**与**一个失败处理**，并独立完成**一处小修改**。

本模块生成**发布候选索引**与**迁移登记**，只登记可核实事实；缺证据一律标 `NOT_VERIFIED`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Optional

__all__ = [
    "EvidenceStatus",
    "MigrationEntry",
    "RegressionRecord",
    "ReleaseIndex",
]


class EvidenceStatus(str, Enum):
    VERIFIED = "verified"
    NOT_VERIFIED = "not_verified"
    FAILED = "failed"


@dataclass(frozen=True)
class MigrationEntry:
    """个人项目迁移登记：一个模块，可运行、可解释、可复现。"""

    module: str
    source_path: str
    target_project: str
    replaced_scenario: str          # 替换的输入 / 模型结果 / 反馈场景
    explanation: str                # 个人解释：输入—状态—输出—失败处理
    status: EvidenceStatus = EvidenceStatus.NOT_VERIFIED
    evidence: str = ""

    def __post_init__(self) -> None:
        if not self.module.strip() or not self.source_path.strip():
            raise ValueError("迁移必须指明模块与源码路径")
        if not self.replaced_scenario.strip():
            raise ValueError("必须说明替换了哪一个场景")
        if not self.explanation.strip():
            raise ValueError("必须提供输入—状态—输出—失败处理的解释")
        if self.status is EvidenceStatus.VERIFIED and not self.evidence.strip():
            raise ValueError("标为 verified 必须给出可核实证据")

    def to_dict(self) -> dict[str, Any]:
        return {
            "module": self.module,
            "source_path": self.source_path,
            "target_project": self.target_project,
            "replaced_scenario": self.replaced_scenario,
            "explanation": self.explanation,
            "status": self.status.value,
            "evidence": self.evidence,
        }


@dataclass(frozen=True)
class RegressionRecord:
    """一次回归执行的记录。命令与结果必须真实。"""

    command: str
    result: str
    executed_at: str
    passed: int = 0
    failed: int = 0

    def __post_init__(self) -> None:
        if not self.command.strip():
            raise ValueError("回归记录必须写明命令")
        if not self.executed_at.strip():
            raise ValueError("回归记录必须写明执行时间")

    @property
    def ok(self) -> bool:
        return self.failed == 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "command": self.command,
            "result": self.result,
            "executed_at": self.executed_at,
            "passed": self.passed,
            "failed": self.failed,
            "ok": self.ok,
        }


@dataclass
class ReleaseIndex:
    """发布候选索引：把分支、提交、测试、能力、迁移汇总成可交付清单。"""

    version: str
    generated_at: str
    branches: dict[str, Any] = field(default_factory=dict)
    regressions: list[RegressionRecord] = field(default_factory=list)
    migrations: list[MigrationEntry] = field(default_factory=list)
    capabilities: dict[str, str] = field(default_factory=dict)
    unresolved: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.version.strip():
            raise ValueError("发布索引必须有版本标识")
        if not self.generated_at.strip():
            raise ValueError("发布索引必须有生成时间")

    def add_regression(self, rec: RegressionRecord) -> None:
        self.regressions.append(rec)

    def add_migration(self, entry: MigrationEntry) -> None:
        self.migrations.append(entry)

    def add_unresolved(self, note: str) -> None:
        if not note.strip():
            raise ValueError("未解决项必须有描述")
        self.unresolved.append(note)

    @property
    def regression_ok(self) -> bool:
        return bool(self.regressions) and all(r.ok for r in self.regressions)

    @property
    def verified_migrations(self) -> list[MigrationEntry]:
        return [m for m in self.migrations if m.status is EvidenceStatus.VERIFIED]

    def blockers(self) -> list[str]:
        """列出发布前的真实阻塞项。"""
        out: list[str] = []
        if not self.regressions:
            out.append("没有回归记录，不能作为发布候选")
        elif not self.regression_ok:
            out.append("存在失败的回归记录")
        if not self.verified_migrations:
            out.append("没有已验证的个人迁移")
        out.extend(self.unresolved)
        return out

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "generated_at": self.generated_at,
            "branches": dict(self.branches),
            "regressions": [r.to_dict() for r in self.regressions],
            "migrations": [m.to_dict() for m in self.migrations],
            "capabilities": dict(self.capabilities),
            "unresolved": list(self.unresolved),
            "regression_ok": self.regression_ok,
            "verified_migrations": len(self.verified_migrations),
            "blockers": self.blockers(),
            "release_ready": not self.blockers(),
        }


def build_index(
    *,
    version: str,
    generated_at: str,
    branches: dict[str, Any],
    regressions: Iterable[RegressionRecord],
    migrations: Iterable[MigrationEntry],
    capabilities: Optional[dict[str, str]] = None,
    unresolved: Optional[Iterable[str]] = None,
) -> ReleaseIndex:
    idx = ReleaseIndex(
        version=version,
        generated_at=generated_at,
        branches=dict(branches),
        capabilities=dict(capabilities or {}),
    )
    for r in regressions:
        idx.add_regression(r)
    for m in migrations:
        idx.add_migration(m)
    for note in unresolved or []:
        idx.add_unresolved(note)
    return idx