"""跨引擎一致性、增量对拍与乱序分批零走样的强化测试。"""

from __future__ import annotations

import random
from collections import defaultdict
from fractions import Fraction

import pytest

from fishery import WeightedHighTailCalculator, SliceHighTailCalculator


def _oracle(states):
    grouped = defaultdict(dict)
    for rev, area, catch, weight in states.values():
        grouped[area][catch] = grouped[area].get(catch, Fraction(0)) + weight
    out = {}
    for area, dd in grouped.items():
        total = sum(dd.values(), Fraction(0))
        target = Fraction(9, 10) * total
        acc = Fraction(0)
        res = None
        for v in sorted(dd):
            acc += dd[v]
            if acc >= target:
                res = v
                break
        out[area] = res
    return out


def _canon(cur, new):
    if cur is None:
        return new
    if (new[0], str(new[1]), new[2], new[3]) > (cur[0], str(cur[1]), cur[2], cur[3]):
        return new
    return cur


@pytest.mark.parametrize("seed", range(60))
def test_both_engines_match_oracle_under_mixed_ops(seed):
    rng = random.Random(seed)
    W = WeightedHighTailCalculator()
    S = SliceHighTailCalculator()
    states = {}
    for step in range(300):
        if rng.random() < 0.12 and states:
            hid = rng.choice(list(states))
            W.remove_haul(hid)
            S.remove_haul(hid)
            del states[hid]
            continue
        hid = rng.randint(0, 50)
        rev = rng.randint(0, 4)
        area = f"Z{rng.randrange(4)}"
        catch = Fraction(rng.randint(1, 50), rng.choice((1, 2, 3, 5, 7, 11)))
        weight = Fraction(rng.randint(1, 30), rng.choice((1, 2, 3, 5, 7, 11)))
        raw = (hid, rev, area, catch, weight)
        W.ingest(raw)
        S.ingest(raw)
        states[hid] = _canon(states.get(hid), (rev, area, catch, weight))
        exp = _oracle(states)
        for a in set(exp) | set(W.areas()) | set(S.areas()):
            e = exp.get(a)
            assert W.high_tail(a) == e, (seed, step, a, "treap")
            assert S.high_tail(a) == e, (seed, step, a, "slice")


@pytest.mark.parametrize("seed", range(20))
def test_snapshot_versions_and_history_consistent(seed):
    rng = random.Random(1000 + seed)
    calc = WeightedHighTailCalculator()
    history = {}  # (area, version) -> snapshot
    for step in range(100):
        hid = rng.randint(0, 20)
        rev = step
        area = f"A{rng.randrange(3)}"
        calc.ingest((hid, rev, area, Fraction(rng.randint(1, 100)), Fraction(rng.randint(1, 5))))
        snap = calc.snapshot(area)
        # 已生成的历史快照恒可回溯且不被覆盖
        for (a, v), s in history.items():
            assert calc.get_snapshot(a, v) is s
        history[(area, snap.version)] = snap
    # 最终快照与当前求值一致
    for area in calc.areas():
        snap = calc.snapshot(area)
        assert snap.high_tail_kg == calc.high_tail(area)


def test_cross_area_migration_updates_both_areas():
    """作业号跨海区搬迁后，旧区与新区的缓存都必须失效并重算。"""
    for eng in (WeightedHighTailCalculator, SliceHighTailCalculator):
        calc = eng()
        calc.ingest_many([(1, 0, "A", 100, 1), (2, 0, "A", 200, 1)])
        old_a = calc.high_tail("A")
        calc.ingest((1, 1, "B", 900, 1))  # 作业号 1 从 A 搬到 B
        # A 只剩作业号 2
        assert calc.high_tail("A") == 200, eng
        assert calc.high_tail("B") == 900, eng
        assert old_a == 200
        assert calc.haul_count("A") == 1
        assert calc.haul_count("B") == 1
