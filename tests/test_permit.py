"""捕捞配额审批台功能测试。"""

from __future__ import annotations

from fractions import Fraction

import pytest

from fishery import (
    WeightedHighTailCalculator,
    PermitDesk,
    DECISION_APPROVED,
    DECISION_RESOURCE_LOW,
    DECISION_CLOSED_SEASON,
    DECISION_QUOTA_EXHAUSTED,
    APPROVAL_THRESHOLD_KG,
    QUOTA_REDLINE_TONS,
)


def _area_with_q90(area, q90, n=10):
    """造一个九成加权高尾恰为 q90 的海区快照（等权、最近秩）。

    等权时加权高尾落在升序第 ``k = ceil(0.9*n)`` 个（1 起）。
    令第 k 个及其后各网渔获都等于 q90、其前各网低于 q90，即可精确命中。
    """
    calc = WeightedHighTailCalculator()
    k = -(-(9 * n) // 10)  # ceil(9n/10)
    records = []
    for i in range(k - 1):
        records.append((f"{area}-lo{i}", 0, area, q90 - 100 - i, Fraction(1)))
    for i in range(n - (k - 1)):
        records.append((f"{area}-hi{i}", 0, area, q90, Fraction(1)))
    calc.ingest_many(records)
    return calc.snapshot(area)


def _high_snapshot(area="A"):
    # 高尾 ~ 250 kg
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(f"h{i}", 0, area, Fraction(200 + i * 10), Fraction(1)) for i in range(6)])
    return calc.snapshot(area)


def _low_snapshot(area="A"):
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(f"h{i}", 0, area, Fraction(50 + i * 5), Fraction(1)) for i in range(6)])
    return calc.snapshot(area)


# ---------------------------------------------------------------------------
# 复秤翻线：低 -> 高 触发核准
# ---------------------------------------------------------------------------


def test_reweigh_crossing_threshold_flips_to_approval():
    calc = WeightedHighTailCalculator()
    # 初始：高尾 < 180
    calc.ingest_many([(f"h{i}", 0, "A", Fraction(100 + i), Fraction(1)) for i in range(5)])
    low_snap = calc.snapshot("A")
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    d_low = desk.decide(low_snap)
    assert d_low.decision == DECISION_RESOURCE_LOW
    assert not d_low.approved

    # 靠港复秤：把其中几网修正为高产
    for i in range(5):
        calc.ingest((f"h{i}", 1, "A", Fraction(220 + i * 10), Fraction(1)))
    high_snap = calc.snapshot("A")
    assert high_snap.version > low_snap.version
    assert high_snap.high_tail_kg >= APPROVAL_THRESHOLD_KG

    d_high = desk.decide(high_snap)
    assert d_high.decision == DECISION_APPROVED
    assert d_high.approved
    assert d_high.permit_id is not None


# ---------------------------------------------------------------------------
# 旧版快照回查：停留在原拒批
# ---------------------------------------------------------------------------


def test_old_snapshot_stays_rejected():
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(f"h{i}", 0, "A", Fraction(100 + i), Fraction(1)) for i in range(5)])
    low_snap = calc.snapshot("A")
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    d_low = desk.decide(low_snap)
    assert d_low.decision == DECISION_RESOURCE_LOW

    # 复秤把数据推高
    for i in range(5):
        calc.ingest((f"h{i}", 1, "A", Fraction(230 + i * 5), Fraction(1)))
    high_snap = calc.snapshot("A")
    d_high = desk.decide(high_snap)
    assert d_high.decision == DECISION_APPROVED

    # 再次用旧快照审理：仍应停留在拒批，且低快照读数未被改写
    d_low_again = desk.decide(low_snap)
    assert d_low_again.decision == DECISION_RESOURCE_LOW
    assert low_snap.high_tail_kg < APPROVAL_THRESHOLD_KG
    assert low_snap.version < high_snap.version


def test_versioned_snapshot_lookup_returns_original():
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(f"h{i}", 0, "A", Fraction(100 + i), Fraction(1)) for i in range(5)])
    s_lo = calc.snapshot("A")
    for i in range(5):
        calc.ingest((f"h{i}", 1, "A", Fraction(300 + i), Fraction(1)))
    s_hi = calc.snapshot("A")
    assert calc.get_snapshot("A", s_lo.version) is s_lo
    assert calc.get_snapshot("A", s_hi.version) is s_hi
    assert s_lo.high_tail_kg != s_hi.high_tail_kg


# ---------------------------------------------------------------------------
# 禁渔令阻断
# ---------------------------------------------------------------------------


def test_closed_season_blocks_high_area():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    snap = _high_snapshot("A")
    assert desk.decide(snap).decision == DECISION_APPROVED

    desk.close_season("A")
    d = desk.decide(snap)
    assert d.decision == DECISION_CLOSED_SEASON
    assert not d.approved

    # 解除后恢复核准
    desk.open_season("A")
    assert desk.decide(snap).decision == DECISION_APPROVED


def test_closed_season_override_does_not_mutate_state():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    snap = _high_snapshot("A")
    d = desk.decide(snap, closed=True)  # 临时覆盖
    assert d.decision == DECISION_CLOSED_SEASON
    # 临时覆盖不应污染长期状态
    assert desk.is_closed_season("A") is False
    assert desk.decide(snap).decision == DECISION_APPROVED


# ---------------------------------------------------------------------------
# 配额耗尽拦截
# ---------------------------------------------------------------------------


def test_quota_exhaustion_blocks():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    snap = _high_snapshot("A")
    assert desk.decide(snap).decision == DECISION_APPROVED

    desk.set_remaining_quota("A", Fraction(49))
    d = desk.decide(snap)
    assert d.decision == DECISION_QUOTA_EXHAUSTED
    assert not d.approved


def test_quota_deduct_down_to_redline():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 120)
    snap = _high_snapshot("A")
    assert desk.decide(snap).decision == DECISION_APPROVED
    desk.deduct_quota("A", 75)  # 剩 45 吨 < 50
    assert desk.remaining_quota("A") == 45
    assert desk.decide(snap).decision == DECISION_QUOTA_EXHAUSTED


def test_quota_exactly_at_redline_allowed():
    desk = PermitDesk()
    desk.set_remaining_quota("A", QUOTA_REDLINE_TONS)  # 恰为 50 吨
    snap = _high_snapshot("A")
    assert desk.decide(snap).decision == DECISION_APPROVED


# ---------------------------------------------------------------------------
# 邻区照常核准
# ---------------------------------------------------------------------------


def test_neighbor_area_still_approves():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    desk.set_remaining_quota("B", 800)
    snap_a = _high_snapshot("A")
    snap_b = _high_snapshot("B")

    desk.close_season("A")  # A 禁渔
    assert desk.decide(snap_a).decision == DECISION_CLOSED_SEASON
    # B 未禁渔且配额富余 -> 照常核准
    assert desk.decide(snap_b).decision == DECISION_APPROVED

    # 或 A 配额告罄，B 不受影响
    desk.open_season("A")
    desk.set_remaining_quota("A", 10)
    desk.set_remaining_quota("B", 800)
    assert desk.decide(snap_a).decision == DECISION_QUOTA_EXHAUSTED
    assert desk.decide(snap_b).decision == DECISION_APPROVED


# ---------------------------------------------------------------------------
# 已签发许可证不可篡改、定格签发瞬时数据
# ---------------------------------------------------------------------------


def test_issued_permit_is_frozen():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    snap = _high_snapshot("A")
    d = desk.decide(snap)
    assert d.decision == DECISION_APPROVED
    permit = desk.lookup(d.permit_id)

    original_ht = permit.high_tail_kg
    original_ver = permit.snapshot_version
    original_remaining = permit.remaining_tons
    original_closed = permit.closed_season

    # 后续状态大变
    desk.set_remaining_quota("A", 0)
    desk.close_season("A")

    permit2 = desk.lookup(d.permit_id)
    assert permit2.high_tail_kg == original_ht
    assert permit2.snapshot_version == original_ver
    assert permit2.remaining_tons == original_remaining
    assert permit2.closed_season == original_closed
    # 不可变对象，尝试改写会失败
    with pytest.raises(Exception):
        permit.high_tail_kg = Fraction(0)  # type: ignore[misc]
    # 自校验摘要不变
    assert desk.verify(d.permit_id)


def test_permit_records_snapshot_version():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    snap = _high_snapshot("A")
    d = desk.decide(snap)
    permit = desk.lookup(d.permit_id)
    assert permit.snapshot_version == snap.version
    assert permit.high_tail_kg == snap.high_tail_kg


def test_multiple_permits_have_distinct_ids():
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    snap = _high_snapshot("A")
    ids = {desk.decide(snap).permit_id for _ in range(5)}
    assert len(ids) == 5
    assert desk.permit_count() == 5


def test_lookup_missing_permit_raises():
    desk = PermitDesk()
    with pytest.raises(KeyError):
        desk.lookup("nope")


def test_threshold_boundary_exact():
    """高尾恰好等于 180 应放行（放行线以上，含边界）。"""
    snap = _area_with_q90("A", APPROVAL_THRESHOLD_KG, n=10)
    assert snap.high_tail_kg == APPROVAL_THRESHOLD_KG
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    assert desk.decide(snap).decision == DECISION_APPROVED


def test_below_threshold_by_one_rejected():
    snap = _area_with_q90("A", APPROVAL_THRESHOLD_KG - 1, n=10)
    assert snap.high_tail_kg == APPROVAL_THRESHOLD_KG - 1
    desk = PermitDesk()
    desk.set_remaining_quota("A", 800)
    assert desk.decide(snap).decision == DECISION_RESOURCE_LOW
