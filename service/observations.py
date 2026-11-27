"""Week 10 — 区分传感器观测与当前状态。

设计原则（对应官方任务卡 W10）：

1. **观测（Observation）与当前状态（current state）分离。**
   观测只记录「某个来源在某个时刻报告了什么」；当前状态由观测按来源独立派生，
   不得把旧观测包装成当前事实。
2. **按来源独立。** 定位、惯性、网络各自异步采集，不要求同一时刻采样，
   每个来源维护自己的采集状态与数据年龄。
3. **四态区分。** 每个来源必须是 未尝试 / 失败 / 成功 / 陈旧 之一，
   不能把「失败」和「没试过」混为一谈。
4. **观测时间优先于接收时间。** 补传/迟到数据按 `observed_at_ms` 解释，
   接收得晚不等于数据是新的。
5. **来源血统显式。** 每条观测必须标注 `live` / `replay` / `synthetic`，
   回放不得冒充实时。
6. **不补造位置。** 本机没有 GNSS 模块；QMA6100P 加速度计只能作为惯性观测，
   任何情况下都不得由它推导绝对位置。没有真实定位源时，
   `describe_current_state()` 必须返回 `position_available=False`。

本模块只依赖标准库，不发起网络或模型调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, Mapping

__all__ = [
    "SourceKind",
    "AcquisitionStatus",
    "TimeQuality",
    "Observation",
    "SourceState",
    "ObservationRegistry",
    "DataSourceError",
    "SOURCE_ACCEL",
    "SOURCE_NETWORK",
    "SOURCE_LOCATION",
    "DEFAULT_STALE_AFTER_MS",
]


class DataSourceError(ValueError):
    """观测数据违反来源血统或不补造事实的约束。"""


class SourceKind(str, Enum):
    """数据来源血统。回放与合成数据永远不得当作实时数据。"""

    LIVE = "live"
    REPLAY = "replay"
    SYNTHETIC = "synthetic"


class AcquisitionStatus(str, Enum):
    """单个来源的采集状态。四态互斥。"""

    NOT_ATTEMPTED = "not_attempted"
    FAILED = "failed"
    SUCCESS = "success"
    STALE = "stale"


class TimeQuality(str, Enum):
    """采集时间的可信程度，避免把接收时间伪装成精确采集时间。"""

    DEVICE_WALL = "device_wall"        # 设备有可用的墙钟
    DEVICE_RELATIVE = "device_relative"  # 设备只有相对时间（如开机毫秒）
    UNKNOWN = "unknown"


SOURCE_ACCEL = "accel"
SOURCE_NETWORK = "network"
SOURCE_LOCATION = "location"

DEFAULT_STALE_AFTER_MS = 60_000

# 位置类字段：只有真实定位源才允许携带。
_POSITION_KEYS = frozenset(
    {"lat", "latitude", "lon", "lng", "longitude", "alt", "altitude", "position", "fix"}
)

# 无定位源时，当前状态里位置字段的固定说明。
_NO_LOCATION_REASON = (
    "本机没有可用的真实定位源（无 GNSS 模块）；加速度计观测不推导绝对位置。"
    "如需要位置样例，必须显式标注为 replay/synthetic。"
)


@dataclass(frozen=True)
class Observation:
    """一条原始观测。不可变。

    `observed_at_ms` 是数据**本身**的时刻（可能是设备相对时间）；
    `received_at_ms` 是 PC 收到的时刻。判断新鲜度一律用 `observed_at_ms`。
    """

    source: str
    source_kind: SourceKind
    observed_at_ms: int | None = None
    received_at_ms: int | None = None
    time_quality: TimeQuality = TimeQuality.UNKNOWN
    payload: Mapping[str, Any] = field(default_factory=dict)
    unit: str | None = None
    record_id: str | None = None
    request_id: str | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        if not self.source:
            raise DataSourceError("source 不能为空")
        if not isinstance(self.source_kind, SourceKind):
            raise DataSourceError("source_kind 必须是 SourceKind")
        if not isinstance(self.time_quality, TimeQuality):
            raise DataSourceError("time_quality 必须是 TimeQuality")
        for name in ("observed_at_ms", "received_at_ms"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, int) or value < 0):
                raise DataSourceError(f"{name} 必须是非负整数毫秒")
        if self.payload is None:
            raise DataSourceError("payload 不能为 None")

        keys = {str(k).lower() for k in self.payload}
        leaked = keys & _POSITION_KEYS
        if leaked and self.source != SOURCE_LOCATION:
            raise DataSourceError(
                f"来源 {self.source!r} 不允许携带位置字段 {sorted(leaked)}；"
                "加速度计零偏/姿态不能换算为绝对位置"
            )
        if self.error is not None:
            if leaked:
                raise DataSourceError("失败观测不得携带位置字段")
        elif self.source == SOURCE_LOCATION and self.source_kind is SourceKind.LIVE:
            # 失败的定位观测（如 no_fix）是合法的；成功的 live 定位必须带真实位置。
            if not leaked:
                raise DataSourceError("live 定位观测必须携带真实位置字段，否则应记为 failed")

    @property
    def ok(self) -> bool:
        """带错误码的观测视为失败观测，不参与新鲜度判断。"""
        return self.error is None

    def data_age_ms(self, now_ms: int) -> int | None:
        """以观测时刻计算数据年龄；接收晚于预期不会让数据变新。"""
        if self.observed_at_ms is None:
            return None
        return max(0, now_ms - self.observed_at_ms)

    def classify(self, now_ms: int, stale_after_ms: int = DEFAULT_STALE_AFTER_MS) -> AcquisitionStatus:
        """把单条观测归类为 成功/陈旧/失败。"""
        if not self.ok:
            return AcquisitionStatus.FAILED
        age = self.data_age_ms(now_ms)
        if age is not None and age > stale_after_ms:
            return AcquisitionStatus.STALE
        return AcquisitionStatus.SUCCESS


@dataclass(frozen=True)
class SourceState:
    """某个来源在当前时刻的派生状态。"""

    source: str
    status: AcquisitionStatus
    source_kind: SourceKind | None = None
    data_age_ms: int | None = None
    observed_at_ms: int | None = None
    received_at_ms: int | None = None
    time_quality: TimeQuality | None = None
    record_id: str | None = None
    last_error: str | None = None

    @property
    def fresh(self) -> bool:
        return self.status is AcquisitionStatus.SUCCESS

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "status": self.status.value,
            "source_kind": self.source_kind.value if self.source_kind else None,
            "data_age_ms": self.data_age_ms,
            "observed_at_ms": self.observed_at_ms,
            "received_at_ms": self.received_at_ms,
            "time_quality": self.time_quality.value if self.time_quality else None,
            "record_id": self.record_id,
            "last_error": self.last_error,
            "fresh": self.fresh,
        }


class ObservationRegistry:
    """按来源保存最近一次观测与最近一次失败，独立派生状态。

    只追加、不改写历史：`history` 保留全部观测，便于说明「补传数据按原观测时间解释」。
    """

    def __init__(
        self,
        sources: Iterable[str] = (SOURCE_ACCEL, SOURCE_NETWORK, SOURCE_LOCATION),
        stale_after_ms: int = DEFAULT_STALE_AFTER_MS,
    ) -> None:
        if stale_after_ms <= 0:
            raise DataSourceError("stale_after_ms 必须为正整数")
        self._sources = list(dict.fromkeys(sources))
        self.stale_after_ms = stale_after_ms
        self._latest: dict[str, Observation] = {}
        self._failures: dict[str, Observation] = {}
        self._attempted: set[str] = set()
        self._history: list[Observation] = []
        # 以写入顺序判定「最近一次尝试是否失败」，避免依赖不可靠的时钟。
        self._counter = 0
        self._latest_seq: dict[str, int] = {}
        self._failure_seq: dict[str, int] = {}

    # ---- 写入 ----

    def ingest(self, observation: Observation) -> Observation:
        """记录一条观测。失败观测只更新失败状态，不覆盖最近一次成功观测。"""
        self._counter += 1
        seq = self._counter
        self._attempted.add(observation.source)
        self._history.append(observation)
        if observation.ok:
            previous = self._latest.get(observation.source)
            if previous is None or self._obs_key(observation) >= self._obs_key(previous):
                self._latest[observation.source] = observation
            self._latest_seq[observation.source] = seq
        else:
            self._failures[observation.source] = observation
            self._failure_seq[observation.source] = seq
        return observation

    def record_failure(
        self,
        source: str,
        error: str,
        *,
        source_kind: SourceKind = SourceKind.LIVE,
        observed_at_ms: int | None = None,
        received_at_ms: int | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> Observation:
        """记录一次「尝试过但失败」的采集，例如 GNSS no_fix / 传感器读取错误。"""
        if not error:
            raise DataSourceError("失败必须带明确 reason，不能只写 failed")
        obs = Observation(
            source=source,
            source_kind=source_kind,
            observed_at_ms=observed_at_ms,
            received_at_ms=received_at_ms,
            payload=detail or {},
            error=error,
        )
        return self.ingest(obs)

    # ---- 读取 ----

    @property
    def history(self) -> tuple[Observation, ...]:
        return tuple(self._history)

    def latest(self, source: str) -> Observation | None:
        return self._latest.get(source)

    def state_of(self, source: str, now_ms: int) -> SourceState:
        """单个来源的当前状态。未尝试 ≠ 失败。"""
        latest = self._latest.get(source)
        failure = self._failures.get(source)

        if latest is None:
            if failure is not None:
                return SourceState(
                    source=source,
                    status=AcquisitionStatus.FAILED,
                    source_kind=failure.source_kind,
                    observed_at_ms=failure.observed_at_ms,
                    received_at_ms=failure.received_at_ms,
                    last_error=failure.error,
                )
            return SourceState(
                source=source,
                status=(
                    AcquisitionStatus.NOT_ATTEMPTED
                    if source not in self._attempted
                    else AcquisitionStatus.FAILED
                ),
                last_error=None if source not in self._attempted else "该来源尚无成功观测",
            )

        status = latest.classify(now_ms, self.stale_after_ms)
        # 回放/合成数据即使"刚刚收到"也不是当前观测，一律按陈旧对待，
        # 避免在派生状态层冒充实时。
        if latest.source_kind in {SourceKind.REPLAY, SourceKind.SYNTHETIC}:
            status = AcquisitionStatus.STALE
        # 最近一次尝试失败时，仍然展示旧成功观测，但状态必须是 failed，
        # 不能因为「有旧数据」就把来源说成成功。
        if failure is not None and failure.error is not None:
            newer_failure = self._failure_seq.get(source, 0) > self._latest_seq.get(source, 0)
            if newer_failure:
                status = AcquisitionStatus.FAILED

        return SourceState(
            source=source,
            status=status,
            source_kind=latest.source_kind,
            data_age_ms=latest.data_age_ms(now_ms),
            observed_at_ms=latest.observed_at_ms,
            received_at_ms=latest.received_at_ms,
            time_quality=latest.time_quality,
            record_id=latest.record_id,
            last_error=failure.error if failure is not None else None,
        )

    def snapshot(self, now_ms: int) -> dict[str, SourceState]:
        """所有已知来源的独立状态。"""
        return {source: self.state_of(source, now_ms) for source in self._sources}

    # ---- 派生的「当前状态」 ----

    def describe_current_state(self, now_ms: int) -> dict[str, Any]:
        """面向 UI 的当前状态汇总。

        位置永远不由其它来源推导：没有真实 live 定位源时明确报告不可用。
        """
        states = self.snapshot(now_ms)
        location = states.get(SOURCE_LOCATION)
        position_available = bool(
            location is not None
            and location.status is AcquisitionStatus.SUCCESS
            and location.source_kind is SourceKind.LIVE
        )

        reasons: list[str] = []
        if not position_available:
            reasons.append(_NO_LOCATION_REASON)

        return {
            "sources": {name: state.to_dict() for name, state in states.items()},
            "position_available": position_available,
            "position_reason": None if position_available else _NO_LOCATION_REASON,
            "notes": reasons,
            "stale_after_ms": self.stale_after_ms,
        }

    # ---- 内部 ----

    @staticmethod
    def _obs_key(obs: Observation) -> tuple[int, int]:
        """选「最近一次观测」时优先观测时间。

        只有观测时间缺失时才退化为接收时间（并已被 time_quality 标注）。
        接收更晚绝不覆盖更早的观测时间。
        """
        observed = obs.observed_at_ms
        if observed is not None:
            return (1, observed)
        return (0, obs.received_at_ms or 0)
