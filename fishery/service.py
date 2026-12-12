"""面向调用方的便捷门面与 JSON 友好接口。

在保持 :class:`~fishery.engine.WeightedHighTailCalculator` 与
:class:`~fishery.permit.PermitDesk` 精确语义的前提下，提供：

* 一次性统计函数 :func:`compute_high_tails` —— 给一批记录直接拿各海区高尾；
* :class:`AccountingService` —— 常驻核算服务，封装批量/增量写入与快照；
* :class:`QuotaDesk` —— 审批台的语义别名；
* 序列化为可 JSON 化的 dict 的辅助函数。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Dict, Hashable, Iterable, List, Optional

from .engine import (
    AreaSnapshot,
    DEFAULT_QUANTILE,
    WeightedHighTailCalculator,
)
from .permit import PermitDesk

__all__ = [
    "AccountingService",
    "QuotaDesk",
    "compute_high_tails",
    "snapshot_to_dict",
]


class AccountingService(WeightedHighTailCalculator):
    """常驻核算服务：语义同主引擎，额外提供便捷的字典读数接口。"""

    def summary(self) -> Dict[Hashable, Dict[str, Any]]:
        """返回各海区当前快照的 JSON 友好字典。"""
        return {area: snap.as_dict() for area, snap in self.snapshots().items()}

    def high_tails(self) -> Dict[Hashable, Optional[Fraction]]:
        return {area: self.high_tail(area) for area in self.areas()}


class QuotaDesk(PermitDesk):
    """捕捞配额审批台的语义别名。"""


def compute_high_tails(
    records: Iterable[Any],
    quantile: Any = DEFAULT_QUANTILE,
) -> Dict[Hashable, Optional[Fraction]]:
    """一次性计算一批记录在各海区的九成加权高尾（精确有理数）。

    :returns: ``{海区: Fraction 或 None}``。
    """
    calc = WeightedHighTailCalculator(quantile)
    calc.ingest_many(records)
    return {area: calc.high_tail(area) for area in calc.areas()}


def snapshot_to_dict(snapshot: AreaSnapshot) -> Dict[str, Any]:
    """把快照转为可 JSON 序列化的字典（有理数以字符串保留精度）。"""
    return snapshot.as_dict()
