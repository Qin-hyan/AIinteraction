"""Week 11 — 根据多源证据组织交互上下文。

官方要求（W11）：
- 讲清**原始观测 / 派生状态 / 交互决策**三层关系；
- 用**有限规则 + 有效时间窗**关联数据，不要求设备端同时采样；
- 实现「**已知事实 + 待确认信息**」的解释与追问；
- 保留**证据来源、更新时间、规则版本**；
- 测试冲突或缺失输入。

当堂验证（不得违反）：
- 摄像头遮挡**不得**被解释为危险；
- 陈旧坐标**不得**包装成当前位置；
- 模型推断与观测必须明确区分。

设计：本模块只做**规则级**关联，不做特征融合、不做在线学习。
每条事实必须能追溯到具体观测来源与更新时间；无法确认的一律进 `pending`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

try:
    from .observations import (
        SOURCE_ACCEL,
        SOURCE_LOCATION,
        SOURCE_NETWORK,
        AcquisitionStatus,
        ObservationRegistry,
        SourceKind,
    )
except ImportError:  # pragma: no cover
    from observations import (  # type: ignore[no-redef]
        SOURCE_ACCEL,
        SOURCE_LOCATION,
        SOURCE_NETWORK,
        AcquisitionStatus,
        ObservationRegistry,
        SourceKind,
    )

RULE_VERSION = "w11-rules-v1"

__all__ = [
    "RULE_VERSION",
    "Fact",
    "PendingItem",
    "Conflict",
    "ContextAssembly",
    "ContextAssembler",
]


@dataclass(frozen=True)
class Fact:
    """一条已知事实。必须带证据来源与更新时间，不允许凭空断言。"""

    key: str
    statement: str
    sources: tuple[str, ...]
    updated_at_ms: Optional[int]
    basis: str  # observation | derived | inference
    detail: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.statement:
            raise ValueError("事实必须有可读陈述")
        if not self.sources:
            raise ValueError("事实必须至少绑定一个证据来源")
        if self.basis not in {"observation", "derived", "inference"}:
            raise ValueError("basis 必须是 observation/derived/inference")

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "statement": self.statement,
            "sources": list(self.sources),
            "updated_at_ms": self.updated_at_ms,
            "basis": self.basis,
            "detail": dict(self.detail),
        }


@dataclass(frozen=True)
class PendingItem:
    """待确认信息：系统应当追问，而不是自行填补。"""

    key: str
    question: str
    reason: str
    sources: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "question": self.question,
            "reason": self.reason,
            "sources": list(self.sources),
        }


@dataclass(frozen=True)
class Conflict:
    """来源之间的冲突或时间不一致，必须如实呈现而不是静默择一。"""

    key: str
    description: str
    sources: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "description": self.description,
            "sources": list(self.sources),
        }


@dataclass(frozen=True)
class ContextAssembly:
    """三层结果的载体：observations → derived → decision。"""

    rule_version: str
    generated_at_ms: int
    facts: tuple[Fact, ...]
    pending: tuple[PendingItem, ...]
    conflicts: tuple[Conflict, ...]
    observations: dict[str, Any]
    derived: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule_version": self.rule_version,
            "generated_at_ms": self.generated_at_ms,
            "facts": [f.to_dict() for f in self.facts],
            "pending": [p.to_dict() for p in self.pending],
            "conflicts": [c.to_dict() for c in self.conflicts],
            "observations": self.observations,
            "derived": self.derived,
        }

    def explain(self) -> dict[str, Any]:
        """「已知事实 + 待确认信息」的可直接展示结构。"""
        return {
            "rule_version": self.rule_version,
            "known": [f.statement for f in self.facts],
            "unknown": [p.question for p in self.pending],
            "conflicts": [c.description for c in self.conflicts],
            "evidence": {
                f.key: {"sources": list(f.sources), "updated_at_ms": f.updated_at_ms}
                for f in self.facts
            },
        }


class ContextAssembler:
    """把多源派生状态按有限规则组装成交互上下文。"""

    def __init__(
        self,
        registry: ObservationRegistry,
        *,
        window_ms: Optional[int] = None,
    ) -> None:
        self.registry = registry
        # 有效时间窗默认沿用注册表的新鲜度阈值，避免两套口径。
        self.window_ms = window_ms if window_ms is not None else registry.stale_after_ms
        if self.window_ms <= 0:
            raise ValueError("window_ms 必须为正")

    # ------------------------------------------------------------------ 主流程

    def assemble(self, now_ms: int) -> ContextAssembly:
        states = self.registry.snapshot(now_ms)
        facts: list[Fact] = []
        pending: list[PendingItem] = []
        conflicts: list[Conflict] = []

        self._accel(states, now_ms, facts, pending, conflicts)
        self._network(states, now_ms, facts, pending, conflicts)
        self._location(states, now_ms, facts, pending, conflicts)

        # 交叉规则：网络在线但位置未更新（官方点名案例）
        net = states.get(SOURCE_NETWORK)
        loc = states.get(SOURCE_LOCATION)
        if (
            net is not None
            and net.status is AcquisitionStatus.SUCCESS
            and loc is not None
            and loc.status is not AcquisitionStatus.SUCCESS
        ):
            conflicts.append(
                Conflict(
                    key="network_online_location_not_updated",
                    description="网络可达，但位置信息未更新；不能把位置当作当前状态。",
                    sources=(SOURCE_NETWORK, SOURCE_LOCATION),
                )
            )

        return ContextAssembly(
            rule_version=RULE_VERSION,
            generated_at_ms=now_ms,
            facts=tuple(facts),
            pending=tuple(pending),
            conflicts=tuple(conflicts),
            observations=_obs_layer(self.registry),
            derived={name: s.to_dict() for name, s in states.items()},
        )

    # ------------------------------------------------------------------ 各来源规则

    def _accel(
        self,
        states: dict[str, Any],
        now_ms: int,
        facts: list[Fact],
        pending: list[PendingItem],
        conflicts: list[Conflict],
    ) -> None:
        st = states.get(SOURCE_ACCEL)
        if st is None:
            return
        if st.status is AcquisitionStatus.SUCCESS:
            p = self.registry.latest(SOURCE_ACCEL)
            detail = dict(p.payload) if p is not None else {}
            facts.append(
                Fact(
                    key="inertial_reading",
                    statement="设备有最新的惯性（加速度）读数。",
                    sources=(SOURCE_ACCEL,),
                    updated_at_ms=st.observed_at_ms,
                    basis="observation",
                    detail=detail,
                )
            )
            # 明确边界：惯性读数不推导位置
            facts.append(
                Fact(
                    key="no_position_from_inertia",
                    statement="惯性读数不能换算为绝对位置，系统不据此推断所在位置。",
                    sources=(SOURCE_ACCEL,),
                    updated_at_ms=st.observed_at_ms,
                    basis="derived",
                )
            )
            return

        if st.status is AcquisitionStatus.STALE:
            pending.append(
                PendingItem(
                    key="accel_stale",
                    question="惯性数据已陈旧，需要重新采集一次吗？",
                    reason=f"最近观测距今 {st.data_age_ms} ms，超过有效窗口 {self.window_ms} ms。",
                    sources=(SOURCE_ACCEL,),
                )
            )
            return

        if st.status is AcquisitionStatus.FAILED:
            pending.append(
                PendingItem(
                    key="accel_failed",
                    question="本次惯性采集失败，要重试吗？",
                    reason=f"失败原因：{st.last_error or '未知'}。",
                    sources=(SOURCE_ACCEL,),
                )
            )
            return

        pending.append(
            PendingItem(
                key="accel_not_attempted",
                question="尚未采集惯性数据，需要现在采集一次吗？",
                reason="该来源从未尝试采集。",
                sources=(SOURCE_ACCEL,),
            )
        )

    def _network(
        self,
        states: dict[str, Any],
        now_ms: int,
        facts: list[Fact],
        pending: list[PendingItem],
        conflicts: list[Conflict],
    ) -> None:
        st = states.get(SOURCE_NETWORK)
        if st is None:
            return
        if st.status is AcquisitionStatus.SUCCESS:
            facts.append(
                Fact(
                    key="network_reachable",
                    statement="最近一次探测网络可达。",
                    sources=(SOURCE_NETWORK,),
                    updated_at_ms=st.observed_at_ms,
                    basis="observation",
                )
            )
            return
        if st.status is AcquisitionStatus.FAILED:
            facts.append(
                Fact(
                    key="network_unreachable",
                    statement="最近一次探测网络不可达。",
                    sources=(SOURCE_NETWORK,),
                    updated_at_ms=st.observed_at_ms,
                    basis="observation",
                    detail={"error": st.last_error},
                )
            )
            pending.append(
                PendingItem(
                    key="network_retry",
                    question="网络不可达，需要重试或改用本地已有数据吗？",
                    reason=f"最近失败原因：{st.last_error or '未知'}。",
                    sources=(SOURCE_NETWORK,),
                )
            )
            return
        pending.append(
            PendingItem(
                key="network_unknown",
                question="网络状态尚未确认，需要探测一次吗？",
                reason="该来源没有可用观测。",
                sources=(SOURCE_NETWORK,),
            )
        )

    def _location(
        self,
        states: dict[str, Any],
        now_ms: int,
        facts: list[Fact],
        pending: list[PendingItem],
        conflicts: list[Conflict],
    ) -> None:
        st = states.get(SOURCE_LOCATION)
        if st is None:
            return

        # 只有「live + 成功」才可能是当前位置
        if st.status is AcquisitionStatus.SUCCESS and st.source_kind is SourceKind.LIVE:
            p = self.registry.latest(SOURCE_LOCATION)
            facts.append(
                Fact(
                    key="current_position",
                    statement="存在实时定位观测，可作为当前位置。",
                    sources=(SOURCE_LOCATION,),
                    updated_at_ms=st.observed_at_ms,
                    basis="observation",
                    detail=dict(p.payload) if p is not None else {},
                )
            )
            return

        if st.source_kind in {SourceKind.REPLAY, SourceKind.SYNTHETIC}:
            # 回放/合成数据只作为样例证据，绝不包装成当前位置
            facts.append(
                Fact(
                    key="historical_position_sample",
                    statement=(
                        f"存在{'回放' if st.source_kind is SourceKind.REPLAY else '合成'}位置样例，"
                        "仅用于演示与测试，不代表当前位置。"
                    ),
                    sources=(SOURCE_LOCATION,),
                    updated_at_ms=st.observed_at_ms,
                    basis="observation",
                    detail={"source_kind": st.source_kind.value},
                )
            )
            pending.append(
                PendingItem(
                    key="position_not_current",
                    question="当前没有实时定位，需要以回放样例代替，还是跳过位置相关判断？",
                    reason="回放/合成位置不能作为当前状态的证据。",
                    sources=(SOURCE_LOCATION,),
                )
            )
            return

        if st.status is AcquisitionStatus.STALE:
            pending.append(
                PendingItem(
                    key="location_stale",
                    question="定位数据已陈旧，要重新获取还是以历史记录说明？",
                    reason=f"最近定位观测距今 {st.data_age_ms} ms，不能当作当前位置。",
                    sources=(SOURCE_LOCATION,),
                )
            )
            return

        if st.status is AcquisitionStatus.FAILED:
            pending.append(
                PendingItem(
                    key="location_failed",
                    question="本次定位失败，是否继续使用其它来源推断？",
                    reason=f"失败原因：{st.last_error or '未知'}；定位失败不等于设备故障。",
                    sources=(SOURCE_LOCATION,),
                )
            )
            return

        facts.append(
            Fact(
                key="no_position_source",
                statement="本机没有可用的实时定位源，系统不提供当前位置。",
                sources=(SOURCE_LOCATION,),
                updated_at_ms=None,
                basis="derived",
            )
        )
        pending.append(
            PendingItem(
                key="position_unavailable",
                question="位置信息不可用，需要改为按时间与来源描述已有记录吗？",
                reason="无 GNSS 模块；加速度计不推导位置。",
                sources=(SOURCE_LOCATION,),
            )
        )


# ---------------------------------------------------------------------- 工具


def _obs_layer(registry: ObservationRegistry, limit: int = 20) -> dict[str, Any]:
    """原始观测层：只追加历史，按时间倒序给出最近若干条。"""
    items = list(registry.history)[-limit:]
    return {
        "total": len(registry.history),
        "recent": [
            {
                "source": o.source,
                "source_kind": o.source_kind.value,
                "observed_at_ms": o.observed_at_ms,
                "received_at_ms": o.received_at_ms,
                "ok": o.ok,
                "error": o.error,
            }
            for o in items
        ],
    }


def occlusion_not_danger(occluded: bool) -> Fact:
    """摄像头遮挡只能表述为「画面不可用」，不得升级为危险判断。"""
    if occluded:
        return Fact(
            key="camera_view_unavailable",
            statement="画面当前不可用（可能被遮挡），仅表示无法取到有效图像，不代表存在危险。",
            sources=("camera",),
            updated_at_ms=None,
            basis="observation",
            detail={"occluded": True, "danger_assessed": False},
        )
    return Fact(
        key="camera_view_available",
        statement="画面可用。",
        sources=("camera",),
        updated_at_ms=None,
        basis="observation",
        detail={"occluded": False, "danger_assessed": False},
    )