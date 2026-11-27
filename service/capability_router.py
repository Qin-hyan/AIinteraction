"""Week 13 — 连接目标端推理与联网服务。

官方要求（W13）：
- 讲清**设备端 / 近端边缘主机 / 服务器**的任务分配；
- 在已有系统接入**已验证的目标端推理**，保留服务与页面；
- 区分**联网增强**与**本地基础能力**；
- 实现能力不可用提示与本地操作。

当堂验证（硬性）：
- 关闭外网后，指定的**本地推理与反馈仍可运行**；
- 若只是电脑推理，必须标为**近端边缘验证**，**目标设备验收待补**；
- 不得把电脑运行冒充微控制器端侧部署。

本模块只做**能力路由与诚实标注**，不发明硬件能力，也不假装设备端已部署模型。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterable, Optional

__all__ = [
    "RuntimeLocation",
    "CapabilityStatus",
    "Capability",
    "CapabilityRouter",
    "LOCATION_LABEL",
]

LOCATION_LABEL = {
    "device": "目标设备端（ESP32-S3-EYE）",
    "near_edge_pc": "近端边缘（教学电脑）",
    "server": "服务器",
    "cloud": "云端服务",
}


class RuntimeLocation(str, Enum):
    DEVICE = "device"
    NEAR_EDGE_PC = "near_edge_pc"
    SERVER = "server"
    CLOUD = "cloud"


class CapabilityStatus(str, Enum):
    AVAILABLE = "available"
    DEGRADED = "degraded"        # 可用但受限（如未标定）
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True)
class Capability:
    """一个能力的真实运行位置与可用性。

    `verified_on_device` 必须严格区分：
    - True 仅在**目标设备上真实跑通并有证据**时为真；
    - 电脑/服务器跑通一律为 False（属近端边缘验证）。
    """

    name: str
    location: RuntimeLocation
    status: CapabilityStatus = CapabilityStatus.AVAILABLE
    requires_network: bool = False
    verified_on_device: bool = False
    note: str = ""

    def __post_init__(self) -> None:
        if self.verified_on_device and self.location is not RuntimeLocation.DEVICE:
            raise ValueError(
                "verified_on_device 只能用于 location=device 的能力；"
                "电脑/服务器推理属于近端边缘验证"
            )
        if self.location is RuntimeLocation.CLOUD and not self.requires_network:
            raise ValueError("云端能力必须标记 requires_network=True")

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "location": self.location.value,
            "location_label": LOCATION_LABEL[self.location.value],
            "status": self.status.value,
            "requires_network": self.requires_network,
            "verified_on_device": self.verified_on_device,
            "note": self.note,
        }


class CapabilityRouter:
    """按网络状态与能力表决定「现在能做什么」，并如实报告降级原因。"""

    def __init__(self, capabilities: Iterable[Capability]) -> None:
        self._caps: dict[str, Capability] = {}
        for cap in capabilities:
            if cap.name in self._caps:
                raise ValueError(f"能力重名: {cap.name}")
            self._caps[cap.name] = cap

    # ---- 查询 ----

    def all(self) -> tuple[Capability, ...]:
        return tuple(self._caps.values())

    def get(self, name: str) -> Capability:
        try:
            return self._caps[name]
        except KeyError as exc:
            raise KeyError(f"未知能力: {name}") from exc

    def available(self, *, online: bool) -> dict[str, Any]:
        """返回当前可用能力表；离线时联网能力明确不可用。"""
        usable: list[dict[str, Any]] = []
        blocked: list[dict[str, Any]] = []
        for cap in self._caps.values():
            if cap.requires_network and not online:
                blocked.append(
                    {
                        **cap.to_dict(),
                        "blocked_reason": "network_offline",
                        "user_message": f"{cap.name} 需要联网，当前不可用；本地能力仍可继续。",
                    }
                )
            elif cap.status is CapabilityStatus.UNAVAILABLE:
                blocked.append(
                    {
                        **cap.to_dict(),
                        "blocked_reason": "capability_unavailable",
                        "user_message": f"{cap.name} 当前不可用{f'（{cap.note}）' if cap.note else ''}。",
                    }
                )
            else:
                usable.append(cap.to_dict())
        return {"online": online, "usable": usable, "blocked": blocked}

    def location_table(self) -> list[dict[str, Any]]:
        """运行位置清单（W13 交付物）。"""
        return [c.to_dict() for c in self._caps.values()]

    def device_verified(self) -> list[str]:
        """真正在目标设备上验证过的能力名。"""
        return [c.name for c in self._caps.values() if c.verified_on_device]

    def near_edge_only(self) -> list[str]:
        """只在电脑/服务器上跑过、尚未在设备端验证的能力。"""
        return [
            c.name
            for c in self._caps.values()
            if not c.verified_on_device and c.location is not RuntimeLocation.CLOUD
        ]

    def status_summary(self, *, online: bool) -> dict[str, Any]:
        av = self.available(online=online)
        return {
            "online": online,
            "usable_count": len(av["usable"]),
            "blocked_count": len(av["blocked"]),
            "device_verified": self.device_verified(),
            "near_edge_only": self.near_edge_only(),
            "note": (
                "标为 near_edge_only 的能力只在教学电脑/服务器上跑通，"
                "不能当作目标设备端部署完成；设备端验收仍待补。"
            ),
        }