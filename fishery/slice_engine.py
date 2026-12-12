"""备选工程方案：紧致状态 + 海区切片临时排序求值。

对应题面第二种思路：只紧致保存各拖网最新状态与海区成员索引，修正命中后
对该海区切片临时归并排序求值。相比 :class:`~fishery.engine.WeightedHighTailCalculator`
的常驻有序权重索引，本实现常驻内存更省，但单笔复秤延迟受该海区网次数左右。

两者语义完全一致（同样的去重/失效规则、同样的加权最近秩高尾定义），
可互换使用；本模块复用主引擎的输入解析与快照/对照逻辑，仅替换海区索引为
「切片快照」。
"""

from __future__ import annotations

from fractions import Fraction
from typing import Any, Dict, Hashable, Iterable, List, Optional, Set, Tuple

from .engine import (
    AreaSnapshot,
    DEFAULT_QUANTILE,
    Record,
    _State,
    _lcm,
    _to_frac_fast,
    to_fraction,
)

__all__ = ["SliceHighTailCalculator"]


class SliceHighTailCalculator:
    """紧致状态的加权高尾核算（临时排序求值）。

    每笔写入只更新「拖网最新状态」与「海区成员索引」；读取某海区高尾时，
    才将该海区切片临时归并排序、按整数标定求最近秩加权分位。语义与
    :class:`WeightedHighTailCalculator` 一致。
    """

    def __init__(self, quantile: Any = DEFAULT_QUANTILE) -> None:
        q = to_fraction(quantile)
        if not (0 < q < 1):
            raise ValueError("quantile 必须位于 (0, 1) 开区间")
        self._q = q
        self._q_num = q.numerator
        self._q_den = q.denominator
        self._states: Dict[Hashable, _State] = {}
        self._area_hauls: Dict[Hashable, Set[Hashable]] = {}
        # 读取缓存：海区 -> 版号 / 求值结果；写入时仅失效受影响海区。
        self._cache: Dict[Hashable, Tuple[int, Optional[Fraction], Fraction, int]] = {}
        self._version: Dict[Hashable, int] = {}
        self._snapshots: Dict[Hashable, Dict[int, AreaSnapshot]] = {}

    # -- 写入 -------------------------------------------------------------

    @staticmethod
    def _canon_key(rev: int, area: Hashable, catch: Fraction, weight: Fraction):
        return (rev, str(area), catch, weight)

    def _stage_fields(
        self, haul_id: Hashable, revision: int, area: Hashable,
        catch: Fraction, weight: Fraction,
    ) -> Optional[Tuple[Hashable, ...]]:
        """合并一条记录；返回受影响海区（去重）或 None（无变化）。"""
        cur = self._states.get(haul_id)
        new_state: _State = (revision, area, catch, weight)
        if cur is None:
            self._states[haul_id] = new_state
            self._area_hauls.setdefault(area, set()).add(haul_id)
            return (area,)
        if revision < cur[0]:
            return None
        if revision == cur[0]:
            if cur[1] == area and cur[2] == catch and cur[3] == weight:
                return None
            if self._canon_key(revision, area, catch, weight) <= self._canon_key(
                cur[0], cur[1], cur[2], cur[3]
            ):
                return None
        old_area = cur[1]
        if old_area != area:
            s = self._area_hauls.get(old_area)
            if s is not None:
                s.discard(haul_id)
            self._area_hauls.setdefault(area, set()).add(haul_id)
        if cur[1] == area and cur[2] == catch and cur[3] == weight:
            self._states[haul_id] = new_state
            return None
        self._states[haul_id] = new_state
        if old_area != area:
            return (old_area, area)
        return (area,)

    def _bump(self, area: Hashable) -> None:
        self._version[area] = self._version.get(area, 0) + 1
        self._cache.pop(area, None)

    def ingest(self, raw: Any) -> bool:
        rec = Record.from_any(raw)
        dirty = self._stage_fields(rec.haul_id, rec.revision, rec.area, rec.catch, rec.weight)
        if dirty is None:
            return False
        for area in dirty:
            self._bump(area)
        return True

    apply = ingest
    update = ingest
    revise = ingest
    add = ingest

    def ingest_many(self, records: Iterable[Any], *, flush: bool = True) -> int:
        changed = 0
        dirty: Set[Hashable] = set()
        for raw in records:
            if type(raw) is tuple and len(raw) == 5:
                hid, rev, area, catch, weight = raw
                res = self._stage_fields(
                    hid, int(rev), area, _to_frac_fast(catch), _to_frac_fast(weight)
                )
            else:
                rec = Record.from_any(raw)
                res = self._stage_fields(
                    rec.haul_id, rec.revision, rec.area, rec.catch, rec.weight
                )
            if res is not None:
                changed += 1
                dirty.update(res)
        if flush:
            for area in dirty:
                self._bump(area)
        return changed

    load = ingest_many
    ingest_batch = ingest_many
    extend = ingest_many

    def remove_haul(self, haul_id: Hashable) -> bool:
        cur = self._states.pop(haul_id, None)
        if cur is None:
            return False
        s = self._area_hauls.get(cur[1])
        if s is not None:
            s.discard(haul_id)
        self._bump(cur[1])
        return True

    # -- 求值 -------------------------------------------------------------

    def _compute(self, area: Hashable) -> Tuple[Optional[Fraction], Fraction, int]:
        hauls = self._area_hauls.get(area)
        if not hauls:
            return (None, Fraction(0), 0)
        states = self._states
        entries: List[Tuple[Fraction, Fraction]] = []
        lc = 1
        lw = 1
        for hid in hauls:
            st = states.get(hid)
            if st is None:
                continue
            catch = st[2]
            weight = st[3]
            entries.append((catch, weight))
            lc = _lcm(lc, catch.denominator)
            lw = _lcm(lw, weight.denominator)
        if not entries:
            return (None, Fraction(0), 0)
        # 临时归并排序（按精确渔获），再按整数标定求最近秩加权分位。
        entries.sort(key=lambda kv: kv[0])
        total = 0
        cum_keys: List[int] = []
        cum_ws: List[int] = []
        last_key = None
        run_w = 0
        for catch, weight in entries:
            key = catch.numerator * (lc // catch.denominator)
            w = weight.numerator * (lw // weight.denominator)
            if key == last_key:
                run_w += w
            else:
                if last_key is not None:
                    cum_keys.append(last_key)
                    cum_ws.append(run_w)
                last_key = key
                run_w = w
            total += w
        if last_key is not None:
            cum_keys.append(last_key)
            cum_ws.append(run_w)
        # 最近秩：累计权重首次达到 q·总权重。
        target_num = self._q_num * total
        acc = 0
        result = None
        for k, w in zip(cum_keys, cum_ws):
            acc += w
            if acc * self._q_den >= target_num:
                result = Fraction(k, lc)
                break
        total_weight = Fraction(total, lw)
        return (result, total_weight, len(entries))

    def high_tail(self, area: Hashable) -> Optional[Fraction]:
        ver = self._version.get(area, 0)
        cached = self._cache.get(area)
        if cached is not None and cached[0] == ver:
            return cached[1]
        result, tw, cnt = self._compute(area)
        self._cache[area] = (ver, result, tw, cnt)
        return result

    weighted_high_tail = high_tail
    quantile = high_tail
    q90 = high_tail

    def total_weight(self, area: Hashable) -> Fraction:
        self.high_tail(area)  # 确保缓存已填充
        c = self._cache.get(area)
        return c[2] if c is not None else Fraction(0)

    def haul_count(self, area: Hashable) -> int:
        return len(self._area_hauls.get(area, ()))

    def version(self, area: Hashable) -> int:
        return self._version.get(area, 0)

    def areas(self) -> List[Hashable]:
        return [a for a, s in self._area_hauls.items() if s]

    def snapshot(self, area: Hashable) -> AreaSnapshot:
        q = self.high_tail(area)
        ver = self.version(area)
        hist = self._snapshots.setdefault(area, {})
        snap = hist.get(ver)
        if snap is not None and snap.high_tail_kg == q:
            return snap
        snap = AreaSnapshot(
            area=area,
            version=ver,
            high_tail_kg=q,
            total_weight=self.total_weight(area),
            haul_count=self.haul_count(area),
            quantile=self._q,
        )
        hist[ver] = snap
        return snap

    def snapshots(self) -> Dict[Hashable, AreaSnapshot]:
        return {a: self.snapshot(a) for a in self.areas()}

    def get_snapshot(self, area: Hashable, version: int) -> Optional[AreaSnapshot]:
        return self._snapshots.get(area, {}).get(version)

    def naive_high_tail(self, area: Hashable) -> Optional[Fraction]:
        hauls = self._area_hauls.get(area)
        if not hauls:
            return None
        grouped: Dict[Fraction, int] = {}
        for hid in hauls:
            st = self._states.get(hid)
            if st is None:
                continue
            grouped[st[2]] = grouped.get(st[2], 0) + 1
        if not grouped:
            return None
        lc = 1
        for c in grouped:
            lc = _lcm(lc, c.denominator)
        pairs = [(c.numerator * (lc // c.denominator), n) for c, n in grouped.items()]
        pairs.sort(key=lambda kv: kv[0])
        total = sum(w for _, w in pairs)
        target = self._q_num * total
        acc = 0
        for k, w in pairs:
            acc += w
            if acc * self._q_den >= target:
                return Fraction(k, lc)
        return None

    unweighted_high_tail = naive_high_tail
    equal_weight_high_tail = naive_high_tail

    def __len__(self) -> int:
        return len(self._states)
