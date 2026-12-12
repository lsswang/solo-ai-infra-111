"""端到端演示：分层加权高尾核算 + 捕捞配额审批台。

运行::

    PYTHONPATH=. python3 examples/demo.py

演示三条主线：
1. 复现「忽略抽样权重」把远海高产资源算低几十公斤的失真，再展示加权核算
   服务如何恢复；
2. 配额审批台随复秤翻线由拒批转核准，以及禁渔令/配额耗尽/邻区照常核准、
   老证不可篡改；
3. 权重齐倍、同值拆分、渔获线性变换等不变/等变性质。
"""

from __future__ import annotations

from fractions import Fraction

from fishery import WeightedHighTailCalculator, PermitDesk


def build_gap_survey():
    """近海密抽低产（权重 1）+ 远海稀抽高产（权重 15）：等权汇总严重低估。"""
    recs = []
    hid = 0
    for i in range(12):  # 近海：12 网，低产，权重 1
        recs.append((hid, 0, "SEA-OFF", Fraction(40 + i * 3), Fraction(1)))
        hid += 1
    for i in range(2):  # 中层：2 网，权重 2
        recs.append((hid, 0, "SEA-OFF", Fraction(120 + i * 20), Fraction(2)))
        hid += 1
    for i in range(6):  # 远海：6 网，高产，权重 15
        recs.append((hid, 0, "SEA-OFF", Fraction(190 + i * 14), Fraction(15)))
        hid += 1
    return recs


def build_permit_area(offshore_high: bool):
    """审批演示海区：初始高尾 < 180 kg；复秤后可推过放行线。"""
    recs = []
    hid = 0
    for i in range(10):  # 近海低产
        recs.append((hid, 0, "SEA-P", Fraction(60 + i * 5), Fraction(1)))
        hid += 1
    base = 130 if not offshore_high else 240
    for i in range(6):  # 远海高产（大权重）
        recs.append((hid, 0, "SEA-P", Fraction(base + i * 6), Fraction(15)))
        hid += 1
    return recs


def section(title):
    print("\n" + "=" * 70)
    print(title)
    print("=" * 70)


def main():
    section("1. 等权汇总低估 vs 分层加权高尾")
    calc = WeightedHighTailCalculator()
    calc.ingest_many(build_gap_survey())
    gap = calc.weighting_gap("SEA-OFF")
    print(f"  忽略权重的普通高尾 : {gap['unweighted_float']:.1f} kg")
    print(f"  分层加权九成高尾   : {gap['weighted_float']:.1f} kg")
    print(f"  低估缺口           : {gap['gap_float']:.1f} kg  <- 险些砍废合理配额")

    section("2. 复秤翻线：拒批 -> 核准")
    area_calc = WeightedHighTailCalculator()
    area_calc.ingest_many(build_permit_area(offshore_high=False))
    desk = PermitDesk()
    desk.set_remaining_quota("SEA-P", 800)

    low = area_calc.snapshot("SEA-P")
    d_low = desk.decide(low)
    print(f"  初始高尾 {low.high_tail_float:.1f} kg -> {d_low.label}")

    # 靠港复秤：远海高产网修订得更高，把高尾推过 180 kg 放行线
    for i in range(6):
        area_calc.ingest((10 + i, 1, "SEA-P", Fraction(260 + i * 8), Fraction(15)))
    high = area_calc.snapshot("SEA-P")
    d_high = desk.decide(high)
    print(f"  复秤后高尾 {high.high_tail_float:.1f} kg -> {d_high.label}  (证号 {d_high.permit_id})")

    section("3. 旧版快照回查仍停留在拒批")
    d_low_again = desk.decide(low)
    print(f"  用旧快照(版号 {low.version})再审理 -> {d_low_again.label}")
    assert d_low_again.label == d_low.label

    section("4. 禁渔令阻断 / 配额耗尽 / 邻区照常")
    desk2 = PermitDesk()
    desk2.set_remaining_quota("SEA-P", 800)
    desk2.set_remaining_quota("SEA-Q", 800)
    other = WeightedHighTailCalculator()
    other.ingest_many([(i, 0, "SEA-Q", Fraction(260 + i * 5), Fraction(1)) for i in range(10)])
    q_snap = other.snapshot("SEA-Q")

    desk2.close_season("SEA-P")
    print(f"  SEA-P 禁渔令开启 -> {desk2.decide(high).label}")
    print(f"  SEA-Q 未禁渔     -> {desk2.decide(q_snap).label}")

    desk2.open_season("SEA-P")
    desk2.set_remaining_quota("SEA-P", Fraction(49))
    print(f"  SEA-P 配额扣到 49 吨 -> {desk2.decide(high).label}")
    print(f"  SEA-Q 配额富余     -> {desk2.decide(q_snap).label}")

    section("5. 老证不可篡改")
    frozen = desk.lookup(d_high.permit_id)
    before = (frozen.high_tail_kg, frozen.snapshot_version, frozen.remaining_tons)
    desk.set_remaining_quota("SEA-P", 0)
    desk.close_season("SEA-P")
    again = desk.lookup(d_high.permit_id)
    after = (again.high_tail_kg, again.snapshot_version, again.remaining_tons)
    print(f"  签发时定格: 高尾={float(before[0]):.1f}kg 版号={before[1]} 配额={before[2]}吨")
    print(f"  事后回查  : 高尾={float(after[0]):.1f}kg 版号={after[1]} 配额={after[2]}吨")
    print(f"  一致且自校验={desk.verify(d_high.permit_id)}  <- 老证永远定格签发瞬间")
    assert before == after

    section("6. 不变 / 等变性质")
    base = build_gap_survey()
    ref = WeightedHighTailCalculator(); ref.ingest_many(base)
    q = ref.high_tail("SEA-OFF")

    scaled = WeightedHighTailCalculator()
    scaled.ingest_many([(h, r, a, x, w * Fraction(7, 3)) for h, r, a, x, w in base])
    print(f"  权重齐倍(×7/3)不变     : {scaled.high_tail('SEA-OFF') == q}")

    split = []
    for h, r, a, x, w in base:
        p = w * Fraction(1, 4)
        split += [(f"{h}a", r, a, x, p), (f"{h}b", r, a, x, w - p)]
    spl = WeightedHighTailCalculator(); spl.ingest_many(split)
    print(f"  同值权重拆分不变       : {spl.high_tail('SEA-OFF') == q}")

    A, B = Fraction(5, 2), Fraction(17)
    lin = WeightedHighTailCalculator()
    lin.ingest_many([(h, r, a, A * x + B, w) for h, r, a, x, w in base])
    print(f"  渔获线性变换等变       : {lin.high_tail('SEA-OFF') == A * q + B}")

    eq = WeightedHighTailCalculator()
    eq.ingest_many([(h, r, a, x, Fraction(1)) for h, r, a, x, w in base])
    print(f"  等权退化为普通高尾     : {eq.high_tail('SEA-OFF') == eq.naive_high_tail('SEA-OFF')}")

    print("\n演示结束。")


if __name__ == "__main__":
    main()
