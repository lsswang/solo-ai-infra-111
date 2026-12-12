"""门面服务、便捷函数与命令行接口测试。"""

from __future__ import annotations

import contextlib
import io
import json
from fractions import Fraction

from fishery import (
    AccountingService,
    QuotaDesk,
    compute_high_tails,
    snapshot_to_dict,
    WeightedHighTailCalculator,
    PermitDesk,
)
from fishery.cli import main as cli_main


def test_accounting_service_summary_matches_engine():
    recs = [
        (1, 0, "A", Fraction(100), Fraction(1)),
        (2, 0, "A", Fraction(300), Fraction(5)),
        (3, 0, "B", Fraction(50), Fraction(1)),
    ]
    svc = AccountingService()
    svc.ingest_many(recs)
    ref = WeightedHighTailCalculator()
    ref.ingest_many(recs)
    summary = svc.summary()
    for area in ref.areas():
        assert summary[area]["high_tail_kg"] == str(ref.high_tail(area))
    assert isinstance(svc.high_tails(), dict)


def test_quota_desk_is_permit_desk():
    desk = QuotaDesk()
    assert isinstance(desk, PermitDesk)


def test_compute_high_tails_one_shot():
    recs = [(i, 0, "A", 100 * (i + 1), 1) for i in range(5)]
    res = compute_high_tails(recs)
    assert res["A"] == 500


def test_snapshot_to_dict_json_serializable():
    calc = WeightedHighTailCalculator()
    calc.ingest_many([(1, 0, "A", Fraction(1, 3), Fraction(1))])
    d = snapshot_to_dict(calc.snapshot("A"))
    json.dumps(d)  # 不应抛异常
    assert d["high_tail_kg"] == "1/3"


def test_cli_calc(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text(
        "\n".join(
            [
                json.dumps({"haul_id": 1, "revision": 0, "area": "A", "catch": 40, "weight": 1}),
                json.dumps({"haul_id": 2, "revision": 0, "area": "A", "catch": 250, "weight": 15}),
                json.dumps({"haul_id": 2, "revision": 1, "area": "A", "catch": 300, "weight": 15}),
            ]
        ),
        encoding="utf-8",
    )
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = cli_main(["calc", str(path), "--quota", '{"A": 800}', "--show-gap"])
    assert rc == 0
    out = json.loads(buf.getvalue())
    entry = out["areas"]["A"]
    assert entry["high_tail_kg"] == "300"
    assert entry["decision"]["decision"] == "approved"
