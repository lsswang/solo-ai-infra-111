"""独立的、朴素的有理数标准解，用于与引擎逐位对拍。

刻意不复用引擎内部结构：先按作业号取最新 revision，再对海区按渔获排序，
用 :class:`fractions.Fraction` 全程精确累加权重后求「累计权重首次达到
q·W」的渔获值。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Dict, Hashable, Iterable, Optional


def latest_records(records: Iterable[Any]) -> Dict[Hashable, tuple]:
    """按 (作业号) 取 revision 最大者；同 revision 取载荷规范较大者。"""
    best: Dict[Hashable, tuple] = {}
    for raw in records:
        if isinstance(raw, dict):
            hid = raw["haul_id"]
            rev = int(raw["revision"])
            area = raw["area"]
            catch = Fraction(raw["catch"])
            weight = Fraction(raw["weight"])
        else:
            hid, rev, area, catch, weight = raw
            rev = int(rev)
            catch = Fraction(catch)
            weight = Fraction(weight)
        state = (rev, str(area), catch, weight)
        cur = best.get(hid)
        if cur is None or state > cur:
            best[hid] = state
    return best


def weighted_high_tail(
    records: Iterable[Any], area: Hashable, quantile: Fraction = Fraction(9, 10)
) -> Optional[Fraction]:
    """独立标准解：海区加权最近秩高尾（精确有理数）。"""
    states = latest_records(records)
    grouped: Dict[Fraction, Fraction] = {}
    for rev, a, catch, weight in states.values():
        if a != str(area):
            continue
        grouped[catch] = grouped.get(catch, 0) + weight
    if not grouped:
        return None
    total = sum(grouped.values(), Fraction(0))
    if total <= 0:
        return None
    target = quantile * total
    acc = Fraction(0)
    for value in sorted(grouped):
        acc += grouped[value]
        if acc >= target:
            return value
    return max(grouped)


def unweighted_high_tail(
    records: Iterable[Any], area: Hashable, quantile: Fraction = Fraction(9, 10)
) -> Optional[Fraction]:
    """独立标准解：海区无权（按网次等权）最近秩高尾。"""
    states = latest_records(records)
    counts: Dict[Fraction, int] = {}
    for rev, a, catch, weight in states.values():
        if a != str(area):
            continue
        counts[catch] = counts.get(catch, 0) + 1
    if not counts:
        return None
    total = sum(counts.values())
    target = quantile * total
    acc = Fraction(0)
    for value in sorted(counts):
        acc += counts[value]
        if acc >= target:
            return value
    return max(counts)
