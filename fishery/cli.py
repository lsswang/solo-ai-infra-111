"""命令行入口：从 JSONL 拖网流水核算各海区九成加权高尾并可选审批。

用法::

    # 仅核算：读取 JSONL，逐行 {"haul_id","revision","area","catch","weight"}
    python3 -m fishery.cli calc survey.jsonl

    # 核算并审批：额外给每区剩余配额（吨）与可选禁渔海区
    python3 -m fishery.cli calc survey.jsonl \\
        --quota '{"SEA-1": 800, "SEA-2": 30}' --closed '["SEA-3"]'

输出为 JSON（有理数以字符串保留精度）。
"""

from __future__ import annotations

import argparse
import json
import sys
from fractions import Fraction
from typing import Any, Dict, List

from .engine import WeightedHighTailCalculator
from .permit import PermitDesk


def _iter_jsonl(path: str):
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def _load_records(path: str) -> List[Any]:
    if path == "-":
        rows = []
        for line in sys.stdin:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
        return rows
    return list(_iter_jsonl(path))


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fishery", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_calc = sub.add_parser("calc", help="核算各海区九成加权高尾")
    p_calc.add_argument("records", help="JSONL 文件路径，或 '-' 表示标准输入")
    p_calc.add_argument("--quantile", default="9/10", help="分位（默认 9/10）")
    p_calc.add_argument("--quota", default=None, help="JSON：海区->剩余配额(吨)")
    p_calc.add_argument("--closed", default=None, help="JSON 列表：禁渔海区")
    p_calc.add_argument("--show-gap", action="store_true", help="同时输出等权低估缺口")

    args = parser.parse_args(argv)

    if args.cmd == "calc":
        records = _load_records(args.records)
        calc = WeightedHighTailCalculator(args.quantile)
        calc.ingest_many(records)

        quota = json.loads(args.quota) if args.quota else {}
        closed = set(json.loads(args.closed)) if args.closed else set()
        desk = PermitDesk()
        for area, tons in quota.items():
            desk.set_remaining_quota(area, Fraction(str(tons)))
        for area in closed:
            desk.close_season(area)

        out: Dict[str, Any] = {"areas": {}}
        for area in calc.areas():
            snap = calc.snapshot(area)
            entry: Dict[str, Any] = {
                "version": snap.version,
                "high_tail_kg": None if snap.high_tail_kg is None else str(snap.high_tail_kg),
                "high_tail_float": snap.high_tail_float,
                "haul_count": snap.haul_count,
            }
            if args.show_gap:
                gap = calc.weighting_gap(area)
                if gap is not None:
                    entry["unweighted_high_tail_float"] = gap["unweighted_float"]
                    entry["underestimation_kg"] = gap["gap_float"]
            if quota or closed:
                decision = desk.decide(snap)
                entry["decision"] = decision.as_dict()
            out["areas"][str(area)] = entry
        json.dump(out, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0

    parser.error("未知子命令")
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
