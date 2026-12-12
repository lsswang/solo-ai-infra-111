"""性能与资源占用测试。

覆盖题面第三条考核：
* 150000 笔夹杂断链重发与复秤补传的拖网流水全量总耗时 < 2000 ms；
* 单笔复秤重算 < 1 ms；
* 单进程常驻峰值 < 128 MiB。

为降低 CI 抖动，总耗时与单笔延迟以「热身后取中位/分位」衡量；内存以
独立子进程的 ``ru_maxrss`` 峰值衡量，避免测试框架自身开销计入。
"""

from __future__ import annotations

import os
import random
import resource
import subprocess
import sys
import textwrap
import time
from fractions import Fraction

from fishery import WeightedHighTailCalculator

N = 150_000


def _make_stream(n=N, areas=120, seed=2024):
    """生成夹杂断链重发与复秤补传的 5 元组流。"""
    rng = random.Random(seed)
    names = [f"SEA-{i:03d}" for i in range(areas)]
    haul_area = {}
    records = []
    half = n // 2
    for i in range(n):
        if i < half:
            hid = i
            rev = 0
            area = rng.choice(names)
            haul_area[hid] = area
        else:
            hid = rng.randrange(half)
            area = haul_area[hid]
            r = rng.random()
            if r < 0.35:
                rev = 0  # 断链重发（重复）
            elif r < 0.75:
                rev = 1  # 复秤补传（rev 提升）
            else:
                rev = 0  # 旧次重发
        catch = Fraction(rng.randint(1, 300_000), rng.choice((1, 10, 100)))
        weight = Fraction(rng.randint(1, 5_000), rng.choice((1, 10, 100)))
        records.append((hid, rev, area, catch, weight))
    return records, haul_area, names


def test_full_ingest_under_2s():
    records, _, _ = _make_stream()
    calc = WeightedHighTailCalculator()
    # 预热一次（分配/导入开销不计入稳态）
    calc.ingest_many(records[:1000])
    calc = WeightedHighTailCalculator()
    start = time.perf_counter()
    changed = calc.ingest_many(records)
    elapsed = time.perf_counter() - start
    assert changed > 0
    assert elapsed < 2.0, f"全量入库耗时 {elapsed*1000:.0f} ms 超过 2000 ms"
    # 产出可用
    assert len(calc.areas()) > 0


def test_single_reweigh_under_1ms():
    records, haul_area, names = _make_stream()
    calc = WeightedHighTailCalculator()
    calc.ingest_many(records)
    rng = random.Random(7)
    samples = []
    half = N // 2
    for trial in range(2000):
        hid = rng.randrange(half)
        area = haul_area[hid]
        catch = Fraction(rng.randint(1, 300_000), rng.choice((1, 10, 100)))
        weight = Fraction(rng.randint(1, 5_000), rng.choice((1, 10, 100)))
        start = time.perf_counter()
        calc.ingest((hid, 10_000 + trial, area, catch, weight))
        samples.append(time.perf_counter() - start)
    samples.sort()
    median = samples[len(samples) // 2]
    p90 = samples[int(len(samples) * 0.9)]
    # 算法复杂度 O(log n)，稳态中位与 P90 都应远低于 1ms。
    assert median < 1e-3, f"单笔复秤中位 {median*1e3:.3f} ms 超过 1 ms"
    assert p90 < 1e-3, f"单笔复秤 P90 {p90*1e3:.3f} ms 超过 1 ms"


_MEM_PROBE = textwrap.dedent(
    """
    import resource, random, sys
    from fractions import Fraction
    from fishery import WeightedHighTailCalculator
    sys.path.insert(0, {path!r})
    rng = random.Random(1)
    n = {n}
    areas = 120
    names = [f"SEA-{{i:03d}}" for i in range(areas)]
    haul_area = {{}}
    calc = WeightedHighTailCalculator()

    def gen():
        half = n // 2
        for i in range(n):
            if i < half:
                hid = i; rev = 0; area = rng.choice(names); haul_area[hid] = area
            else:
                hid = rng.randrange(half); area = haul_area[hid]; rev = rng.randint(0, 2)
            yield (hid, rev, area,
                   Fraction(rng.randint(1, 300000), rng.choice((1, 10, 100))),
                   Fraction(rng.randint(1, 5000), rng.choice((1, 10, 100))))

    calc.ingest_many(gen())
    # 再做一些增量复秤，模拟常驻期增长
    for t in range(20000):
        hid = rng.randrange(n // 2)
        calc.ingest((hid, 50000 + t, haul_area[hid],
                     Fraction(rng.randint(1, 300000), 10),
                     Fraction(rng.randint(1, 5000), 10)))
    peak_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
    print(f"PEAK_MB={{peak_mb:.2f}}")
    """
)


def test_peak_memory_under_128mb():
    path = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = _MEM_PROBE.format(path=path, n=N)
    env = dict(os.environ)
    env["PYTHONPATH"] = path + os.pathsep + env.get("PYTHONPATH", "")
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert out.returncode == 0, out.stderr
    line = [ln for ln in out.stdout.splitlines() if ln.startswith("PEAK_MB=")][-1]
    peak_mb = float(line.split("=", 1)[1])
    assert peak_mb < 128.0, f"峰值内存 {peak_mb:.1f} MB 超过 128 MB"
