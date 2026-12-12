"""核算引擎的功能、不变性与对拍测试。"""

from __future__ import annotations

import random
from fractions import Fraction

import pytest

from fishery import (
    Record,
    WeightedHighTailCalculator,
    SliceHighTailCalculator,
)
from tests.reference import weighted_high_tail as ref_weighted, unweighted_high_tail as ref_unweighted


def _rand_records(n=400, areas=5, seed=0, denoms=(1, 2, 4, 5, 10, 3, 7)):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        out.append(
            (
                i,
                rng.randint(0, 2),
                f"SEA-{rng.randrange(areas)}",
                Fraction(rng.randint(1, 5000), rng.choice(denoms)),
                Fraction(rng.randint(1, 300), rng.choice(denoms)),
            )
        )
    return out


def _build(records, incremental=False, engine=WeightedHighTailCalculator):
    calc = engine()
    if incremental:
        for r in records:
            calc.ingest(r)
    else:
        calc.ingest_many(records)
    return calc


ENGINES = [WeightedHighTailCalculator, SliceHighTailCalculator]
ENGINE_IDS = ["treap", "slice"]


# ---------------------------------------------------------------------------
# 基础正确性 / 去重 / 失效
# ---------------------------------------------------------------------------


def test_basic_weighted_quantile():
    calc = WeightedHighTailCalculator()
    # 权重 [1,1,1,1,1] 共 5 网，q=0.9 -> 阈值 4.5 -> 累计到第 5 个才达标
    calc.ingest_many([(i, 0, "A", 100 * (i + 1), 1) for i in range(5)])
    assert calc.high_tail("A") == 500


def test_weighted_beats_unweighted_offshore():
    """近海密抽低产 + 远海稀抽高产：等权汇总严重低估，加权恢复高位。"""
    records = []
    hid = 0
    for i in range(12):  # 近海：多网、低产、权重 1
        records.append((hid, 0, "SEA", Fraction(40 + i * 3), Fraction(1)))
        hid += 1
    for i in range(6):  # 远海：少网、高产、权重 15
        records.append((hid, 0, "SEA", Fraction(190 + i * 14), Fraction(15)))
        hid += 1
    for i in range(2):  # 中层
        records.append((hid, 0, "SEA", Fraction(120 + i * 20), Fraction(2)))
        hid += 1

    calc = WeightedHighTailCalculator()
    calc.ingest_many(records)
    weighted = calc.high_tail("SEA")
    unweighted = calc.naive_high_tail("SEA")
    assert weighted == 260
    assert unweighted == 232
    # 忽略权重会低几十公斤
    assert weighted - unweighted >= 20


def test_latest_revision_wins():
    calc = WeightedHighTailCalculator()
    calc.ingest_many(
        [
            (1, 0, "A", 100, 1),
            (1, 2, "A", 900, 1),  # 最新复秤
            (1, 1, "A", 500, 1),  # 过期旧次，应被忽略
            (2, 0, "A", 100, 1),
            (3, 0, "A", 100, 1),
            (4, 0, "A", 100, 1),
            (5, 0, "A", 100, 1),
        ]
    )
    # 有效渔获 {900,100,100,100,100}; q=0.9 -> 900 权重占比 1/5，不会达标；
    # 累计到全部 5 网（含 900）才 5 >= 4.5 -> 结果 900（最大值为 900）
    assert calc.high_tail("A") == 900
    assert calc.haul_count("A") == 5


def test_duplicate_resend_ignored():
    calc = WeightedHighTailCalculator()
    calc.ingest_many(
        [
            (1, 0, "A", 100, 1),
            (1, 0, "A", 100, 1),  # 断链重发包（完全相同）
            (2, 0, "A", 200, 1),
            (3, 0, "A", 300, 1),
        ]
    )
    assert calc.haul_count("A") == 3


# ---------------------------------------------------------------------------
# 不变 / 等变性质（两引擎）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
def test_weight_scale_invariance(engine):
    base = _rand_records(500, 6, seed=1)
    ref = _build(base, engine=engine)
    refv = {a: ref.high_tail(a) for a in ref.areas()}
    for c in (Fraction(3, 7), Fraction(11), Fraction(1, 13)):
        scaled = [(h, r, a, x, w * c) for (h, r, a, x, w) in base]
        got = _build(scaled, engine=engine)
        for a in refv:
            assert got.high_tail(a) == refv[a], (a, c)


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
def test_weight_split_invariance(engine):
    base = _rand_records(300, 5, seed=2)
    ref = _build(base, engine=engine)
    refv = {a: ref.high_tail(a) for a in ref.areas()}
    split = []
    for (h, r, a, x, w) in base:
        p = w * Fraction(2, 5)
        split.append((f"{h}#a", r, a, x, p))
        split.append((f"{h}#b", r, a, x, w - p))
        split.append((f"{h}#c", r, a, x, Fraction(0) + 0))  # 占位无？去掉
    split = [t for t in split if t[4] != 0]
    got = _build(split, engine=engine)
    for a in refv:
        assert got.high_tail(a) == refv[a], a


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
def test_catch_linear_equivariance(engine):
    base = _rand_records(300, 5, seed=3)
    ref = _build(base, engine=engine)
    refv = {a: ref.high_tail(a) for a in ref.areas()}
    a = Fraction(7, 3)
    b = Fraction(123, 10)
    moved = [(h, r, ar, a * x + b, w) for (h, r, ar, x, w) in base]
    got = _build(moved, engine=engine)
    for ar in refv:
        assert got.high_tail(ar) == a * refv[ar] + b, ar


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
def test_equal_weight_degenerates_to_unweighted(engine):
    base = _rand_records(400, 5, seed=4)
    equal = [(h, r, ar, x, Fraction(1)) for (h, r, ar, x, w) in base]
    got = _build(equal, engine=engine)
    for ar in got.areas():
        assert got.high_tail(ar) == got.naive_high_tail(ar)


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
def test_shuffle_invariance(engine):
    base = _rand_records(500, 6, seed=5)
    ref = _build(base, engine=engine)
    refv = {a: ref.high_tail(a) for a in ref.areas()}
    for seed in (10, 20, 30):
        shuf = base[:]
        random.Random(seed).shuffle(shuf)
        got = _build(shuf, engine=engine)
        for a in refv:
            assert got.high_tail(a) == refv[a], (a, seed)


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
def test_chunked_batches_invariance(engine):
    base = _rand_records(500, 6, seed=6)
    ref = _build(base, engine=engine)
    refv = {a: ref.high_tail(a) for a in ref.areas()}
    for chunk in (1, 7, 31, 100):
        calc = engine()
        for i in range(0, len(base), chunk):
            calc.ingest_many(base[i : i + chunk])
        for a in refv:
            assert calc.high_tail(a) == refv[a], (a, chunk)


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
def test_incremental_equals_batch(engine):
    base = _rand_records(400, 5, seed=7)
    batch = _build(base, engine=engine)
    incr = _build(base, incremental=True, engine=engine)
    for a in batch.areas():
        assert incr.high_tail(a) == batch.high_tail(a)
        assert incr.haul_count(a) == batch.haul_count(a)


# ---------------------------------------------------------------------------
# 乱序 + 修订混流 + 与独立有理数标准解对拍
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("engine", ENGINES, ids=ENGINE_IDS)
@pytest.mark.parametrize("seed", range(6))
def test_matches_reference_oracle(engine, seed):
    rng = random.Random(1000 + seed)
    n = rng.randint(200, 500)
    areas = rng.randint(2, 8)
    records = []
    live_hauls = []
    for i in range(n):
        if live_hauls and rng.random() < 0.45:
            hid = rng.choice(live_hauls)  # 重发 / 复秤
        else:
            hid = i
            live_hauls.append(hid)
        records.append(
            (
                hid,
                rng.randint(0, 3),
                f"S{rng.randrange(areas)}",
                Fraction(rng.randint(1, 3000), rng.choice((1, 2, 3, 4, 5, 10, 7, 9))),
                Fraction(rng.randint(1, 200), rng.choice((1, 2, 3, 5, 10, 7))),
            )
        )
    rng.shuffle(records)
    calc = _build(records, engine=engine)
    for a in {r[2] for r in records}:
        assert calc.high_tail(a) == ref_weighted(records, a), a
        assert calc.naive_high_tail(a) == ref_unweighted(records, a), a


def test_exact_zero_error_large_denominators():
    """分母互质且较大时，浮点方案会走样，精确方案须零误差。"""
    calc = WeightedHighTailCalculator()
    records = [
        (1, 0, "A", Fraction(1, 3), Fraction(1, 7)),
        (2, 0, "A", Fraction(1, 5), Fraction(1, 11)),
        (3, 0, "A", Fraction(1, 7), Fraction(1, 13)),
        (4, 0, "A", Fraction(1, 11), Fraction(1, 17)),
        (5, 0, "A", Fraction(2, 3), Fraction(1, 19)),
    ]
    calc.ingest_many(records)
    expected = ref_weighted(records, "A")
    assert calc.high_tail("A") == expected


# ---------------------------------------------------------------------------
# 输入形态
# ---------------------------------------------------------------------------


def test_dict_input_and_record_input():
    calc = WeightedHighTailCalculator()
    calc.ingest(
        {"haul_id": "h1", "revision": 0, "area": "A", "catch": "120", "weight": "2"}
    )
    calc.ingest(Record("h2", 0, "A", Fraction(80), Fraction(1)))
    calc.ingest_many(
        [
            {"haul_id": "h3", "revision": 0, "area": "A",
             "catch": Fraction(300), "weight": Fraction(1)},
        ]
    )
    assert calc.high_tail("A") is not None


def test_invalid_weight_rejected():
    with pytest.raises(ValueError):
        Record("h", 0, "A", 100, 0)
    with pytest.raises(ValueError):
        Record("h", 0, "A", 100, -5)


def test_float_input_exact():
    """float 输入按其二进制精确值参与，不引入额外舍入。"""
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(1, 0, "A", 0.1, 1), (2, 0, "A", 0.2, 1), (3, 0, "A", 0.3, 1)])
    from fractions import Fraction as F
    assert calc.high_tail("A") == F(0.3)


def test_version_increments_and_snapshot_history():
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(1, 0, "A", 100, 1)])
    s1 = calc.snapshot("A")
    calc.ingest((2, 0, "A", 200, 1))
    calc.ingest((3, 0, "A", 300, 1))
    s2 = calc.snapshot("A")
    assert s2.version > s1.version
    # 历史快照可按版号回溯且不被后续覆盖
    assert calc.get_snapshot("A", s1.version) is s1
    assert s1.high_tail_kg is not None


def test_empty_area_returns_none():
    calc = WeightedHighTailCalculator()
    assert calc.high_tail("NOPE") is None
    assert calc.snapshot("NOPE").high_tail_kg is None


def test_remove_haul():
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(i, 0, "A", 100 * (i + 1), 1) for i in range(5)])
    assert calc.high_tail("A") == 500
    calc.remove_haul(4)  # 撤销渔获 500 的那一网
    assert calc.high_tail("A") == 400
    assert calc.haul_count("A") == 4
