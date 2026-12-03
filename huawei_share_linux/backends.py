# SPDX-License-Identifier: GPL-3.0-only
"""Protocol backend boundary.

The first implementation is the Huawei Apple-compatible path. Apple/AirDrop or
the China MTA path can implement this boundary later without changing the
service or the D-Bus surface.
"""
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class BackendInfo:
    key: str
    display_name: str
    capabilities: frozenset[str]


class TransferBackend(Protocol):
    info: BackendInfo

    async def start(self) -> None:
        ...

    async def stop(self) -> None:
        ...

    async def send(self, peer_id: str, paths: list[str]) -> None:
        ...

    async def set_presence(self, mode: str, seconds: int = 0) -> None:
        ...


HUAWEI_INFO = BackendInfo(
    key='huawei',
    display_name='Huawei Share',
    capabilities=frozenset({'discovery', 'receive', 'send', 'trust', 'presence'}),
)
