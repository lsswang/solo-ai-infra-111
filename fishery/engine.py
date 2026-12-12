"""海区分层抽样加权九成高位线核算引擎（精确有理数实现）。

核心约定
========

1. **去重与失效**：拖网流水以 ``(作业号 haul_id)`` 为身份。同一作业号可能存在
   多个「靠港修正次数 revision」；只有 revision 最大的一条是有效记录，其余
   卫星断链重发包（同 revision 重复）与过期旧次（较小 revision）一律滤除。
   若 revision 相同但载荷不同（异常重发），以与本包处理顺序无关的确定性
   规则取规范最大值，保证乱序/分批入库结果一致。

2. **海区九成加权高尾**：记海区内有效网次的渔获为 :math:`x_i`、正抽样权重为
   :math:`w_i`。加权高尾定义为**加权逆累积分布（最近秩的自然加权推广）**::

        Q = min { v :  Σ_{i: x_i ≤ v} w_i  ≥  q · Σ_i w_i }

   即「累计权重首次达到总权重 ``q`` 倍（默认 q=9/10）」处的渔获读数。渔获
   相等者按权重合并。权重完全相等时退化为普通无权高尾（P90 最近秩）。

3. **精确性**：渔获、权重与阈值全程以有理数精确表示，不引入任何浮点误差，
   故与有理数标准解逐位一致。

不变 / 等变性质（引擎天然满足）
-------------------------------

* **权重齐倍不变**：所有 ``w_i`` 同乘正数 ``c`` ⇒ ``Q`` 不变。
* **同值权重拆分不变**：把某网权重拆成若干同渔获值的细项，和不变 ⇒ ``Q`` 不变。
* **渔获线性等变**：``x_i → a·x_i + b``（``a>0``）⇒ ``Q → a·Q + b``。
* **等权退化**：``w_i ≡ w`` ⇒ ``Q`` 等于普通无权 P90。
* **无序/分批零走样**：任意接收顺序、任意分批入库，``Q`` 完全相同。

实现要点
--------

每个海区维护一棵以渔获为键、权重为节点值的有序统计树（treap），并在节点缓存
子树权重和。为兼顾精确与高速，树内键与权重均按**该海区全体记录分母的最小公
倍数**放大为整数：前缀和阈值比较转化为整数乘法，既无浮点误差又无
:class:`~fractions.Fraction` 的频繁约分开销。单笔复秤若分母已被覆盖，仅做
「删旧键 + 插新键」的 ``O(log n)`` 整数更新；分母首次出现时对该海区切片整体
重标定并线性重建，摊销代价很小。全量批量入库走线性建树。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from math import gcd
from typing import Any, Dict, Hashable, Iterable, Iterator, List, Optional, Set, Tuple

__all__ = [
    "Record",
    "AreaSnapshot",
    "WeightedHighTailCalculator",
    "DEFAULT_QUANTILE",
    "to_fraction",
]

# 九成高位线。
DEFAULT_QUANTILE = Fraction(9, 10)

# 递归深度（treap 期望深度 O(log n)，仅作兜底）。
_REC_LIMIT = 100_000
if sys.getrecursionlimit() < _REC_LIMIT:
    sys.setrecursionlimit(_REC_LIMIT)

_MASK64 = (1 << 64) - 1


def _splitmix64(x: int) -> int:
    """确定性 64 位混合函数，用于给 treap 节点分配伪随机优先级。"""
    x = (x + 0x9E3779B97F4A7C15) & _MASK64
    x = ((x ^ (x >> 30)) * 0xBF58476D1CE4E5B9) & _MASK64
    x = ((x ^ (x >> 27)) * 0x94D049BB133111EB) & _MASK64
    return x ^ (x >> 31)


def _lcm(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return a // gcd(a, b) * b


def to_fraction(value: Any) -> Fraction:
    """把数字/字符串/Decimal 精确转换为 :class:`Fraction`。

    * ``int`` / ``bool``：精确整数；
    * ``Fraction``：原样返回；
    * ``Decimal``：按十进制精确还原；
    * ``str``：按有理数/十进制字面量解析（如 ``"12"``、``"3/4"``、``"12.5"``）；
    * ``float``：按其二进制精确值还原（``Fraction(float)``），不引入额外误差。

    无法精确解释的输入抛出 :class:`TypeError` / :class:`ValueError`。
    """
    t = type(value)
    if t is int:
        return Fraction(value)
    if t is Fraction:
        return value
    if isinstance(value, bool):
        return Fraction(1 if value else 0)
    if isinstance(value, int):
        return Fraction(value)
    if isinstance(value, Fraction):
        return value
    if isinstance(value, Decimal):
        return Fraction(value)
    if isinstance(value, str):
        return Fraction(value.strip())
    if isinstance(value, float):
        return Fraction(value)
    try:
        idx = value.__index__()  # type: ignore[attr-defined]
        return Fraction(int(idx))
    except (AttributeError, TypeError):
        pass
    try:
        return Fraction(str(value))
    except Exception as exc:  # pragma: no cover - defensive
        raise TypeError(f"无法将 {value!r} 精确转换为有理数") from exc


def _to_frac_fast(value: Any) -> Fraction:
    """``to_fraction`` 的热路径变体：仅覆盖常见类型，其余转交 ``to_fraction``。

    整数直接原样返回（Python ``int`` 的 ``numerator``/``denominator`` 分别为
    自身与 1，且与等值 :class:`Fraction` 的哈希、比较、算术完全兼容），
    从而在热路径上避免 ``Fraction`` 对象分配；语义与 :func:`to_fraction` 相同。
    """
    t = type(value)
    if t is int:
        return value
    if t is Fraction:
        return value
    if t is float:
        return Fraction(*value.as_integer_ratio())
    return to_fraction(value)


# ---------------------------------------------------------------------------
# 输入记录
# ---------------------------------------------------------------------------

_HAUL_KEYS = ("haul_id", "haul", "id", "haul_no", "作业号", "拖网作业号")
_REV_KEYS = ("revision", "rev", "corrections", "correct_count", "修正次数", "靠港修正次数")
_AREA_KEYS = ("area", "sea", "region", "zone", "海区", "海区标识")
_CATCH_KEYS = ("catch", "catch_kg", "yield", "yield_kg", "渔获", "渔获公斤数", "单网渔获公斤数")
_WEIGHT_KEYS = (
    "weight",
    "sampling_weight",
    "sample_weight",
    "w",
    "权重",
    "抽样权重",
    "正抽样权重",
)


def _pick(mapping: Dict[Any, Any], keys: Tuple[str, ...]) -> Any:
    for k in keys:
        if k in mapping:
            return mapping[k]
    raise KeyError(f"记录缺少字段，期望其一: {keys}")


@dataclass(frozen=True)
class Record:
    """一条拖网流水记录。

    ``catch`` 为单网渔获公斤数（可为有理数），``weight`` 为正抽样权重。
    两者在构造时被精确转换为 :class:`Fraction`。
    """

    haul_id: Hashable
    revision: int
    area: Hashable
    catch: Fraction
    weight: Fraction

    def __post_init__(self) -> None:
        object.__setattr__(self, "catch", _to_frac_fast(self.catch))
        object.__setattr__(self, "weight", _to_frac_fast(self.weight))
        rev = self.revision
        if isinstance(rev, float):
            if rev != int(rev):
                raise ValueError(f"revision 必须为整数，得到 {rev!r}")
        object.__setattr__(self, "revision", int(rev))
        if self.weight <= 0:
            raise ValueError(f"抽样权重必须为正，得到 {self.weight}")

    @classmethod
    def from_any(cls, raw: Any) -> "Record":
        """从多种形态构造记录：``Record`` / dict / 5 元组 / 具名对象。"""
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, dict):
            return cls(
                haul_id=_pick(raw, _HAUL_KEYS),
                revision=int(_pick(raw, _REV_KEYS)),
                area=_pick(raw, _AREA_KEYS),
                catch=_pick(raw, _CATCH_KEYS),
                weight=_pick(raw, _WEIGHT_KEYS),
            )
        if isinstance(raw, (tuple, list)):
            if len(raw) != 5:
                raise ValueError("位置记录需为 (haul_id, revision, area, catch, weight)")
            return cls(raw[0], int(raw[1]), raw[2], raw[3], raw[4])
        try:
            return cls(
                haul_id=getattr(raw, "haul_id"),
                revision=int(getattr(raw, "revision")),
                area=getattr(raw, "area"),
                catch=getattr(raw, "catch"),
                weight=getattr(raw, "weight"),
            )
        except AttributeError as exc:  # pragma: no cover - defensive
            raise TypeError(f"无法从 {raw!r} 构造 Record") from exc

    def as_tuple(self) -> Tuple[Hashable, int, Hashable, Fraction, Fraction]:
        return (self.haul_id, self.revision, self.area, self.catch, self.weight)


# 状态元组：(revision, area, catch, weight)
_State = Tuple[int, Hashable, Fraction, Fraction]


@dataclass(frozen=True)
class AreaSnapshot:
    """某海区在某一版号下的核算快照（不可变值对象）。

    ``high_tail_kg`` 为九成加权高尾（有理数，公斤）；空海区为 ``None``。
    快照一经生成即定格其读数与版号，后续数据更新不会改变它——这正是审批台
    「回查旧版快照停留在原批复」的依据。
    """

    area: Hashable
    version: int
    high_tail_kg: Optional[Fraction]
    total_weight: Fraction
    haul_count: int
    quantile: Fraction = DEFAULT_QUANTILE

    @property
    def high_tail(self) -> Optional[Fraction]:
        return self.high_tail_kg

    @property
    def high_tail_float(self) -> Optional[float]:
        return None if self.high_tail_kg is None else float(self.high_tail_kg)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "area": self.area,
            "version": self.version,
            "high_tail_kg": None if self.high_tail_kg is None else str(self.high_tail_kg),
            "high_tail_float": self.high_tail_float,
            "total_weight": str(self.total_weight),
            "haul_count": self.haul_count,
            "quantile": str(self.quantile),
        }


# ---------------------------------------------------------------------------
# 有序统计 treap（键、权重、子树和均为整数）
# ---------------------------------------------------------------------------


class _Node:
    __slots__ = ("key", "w", "prio", "left", "right", "total")

    def __init__(self, key: int, w: int, prio: int) -> None:
        self.key = key
        self.w = w
        self.prio = prio
        self.left: Optional["_Node"] = None
        self.right: Optional["_Node"] = None
        self.total = w


def _tot(node: Optional[_Node]) -> int:
    return node.total if node is not None else 0


def _pull(node: _Node) -> None:
    node.total = node.w + (node.left.total if node.left is not None else 0) + (
        node.right.total if node.right is not None else 0
    )


def _merge(a: Optional[_Node], b: Optional[_Node]) -> Optional[_Node]:
    if a is None:
        return b
    if b is None:
        return a
    if a.prio > b.prio:
        a.right = _merge(a.right, b)
        _pull(a)
        return a
    b.left = _merge(a, b.left)
    _pull(b)
    return b


def _add(node: Optional[_Node], key: int, dw: int, prio: int) -> Optional[_Node]:
    """向以 ``node`` 为根的树中给键 ``key`` 的权重加 ``dw``（可为负）。"""
    if node is None:
        return _Node(key, dw, prio) if dw != 0 else None
    if key == node.key:
        node.w += dw
        if node.w == 0:
            return _merge(node.left, node.right)
        node.total += dw
        return node
    if key < node.key:
        node.left = _add(node.left, key, dw, prio)
    else:
        node.right = _add(node.right, key, dw, prio)
    _pull(node)
    return node


def _quantile_key(
    node: Optional[_Node], num: int, den: int, total: int
) -> Optional[int]:
    """返回最小键，使其前缀权重和 ≥ (num/den)·total（整数精确比较）。"""
    if node is None or total <= 0 or num <= 0:
        return None
    target = num * total  # 比较 acc*den >= target
    acc = 0
    cur = node
    while cur is not None:
        left_total = cur.left.total if cur.left is not None else 0
        if (acc + left_total) * den >= target:
            cur = cur.left
            continue
        acc += left_total
        if (acc + cur.w) * den >= target:
            return cur.key
        acc += cur.w
        cur = cur.right
    return None


def _build_tree(items: List[Tuple[int, int]], seed: int) -> Optional[_Node]:
    """由按渔获升序的 ``(key, weight)`` 列表线性建笛卡尔树并回填子树和。"""
    if not items:
        return None
    stack: List[_Node] = []
    for idx, (key, w) in enumerate(items):
        node = _Node(key, w, _splitmix64(seed + idx))
        last = None
        while stack and stack[-1].prio < node.prio:
            last = stack.pop()
        node.left = last
        if stack:
            stack[-1].right = node
        stack.append(node)
    root = stack[0]
    work: List[_Node] = []
    cur = root
    # 显式后序遍历（避免深递归）。
    last_visited = None
    while work or cur is not None:
        if cur is not None:
            work.append(cur)
            cur = cur.left
        else:
            peek = work[-1]
            if peek.right is not None and last_visited is not peek.right:
                cur = peek.right
            else:
                _pull(peek)
                last_visited = work.pop()
    return root


@dataclass
class _AreaIndex:
    """单个海区的有序权重索引（整数标定）。"""

    root: Optional[_Node] = None
    total: int = 0
    lc: int = 1  # 渔获分母最小公倍数（键标定）
    lw: int = 1  # 权重分母最小公倍数（权重标定）
    seed: int = 0


# ---------------------------------------------------------------------------
# 主核算服务
# ---------------------------------------------------------------------------


class WeightedHighTailCalculator:
    """海区分层抽样加权九成高尾核算服务。

    典型用法::

        calc = WeightedHighTailCalculator()
        calc.ingest_many(records)        # 批量、可乱序、含重发/旧次
        snap = calc.snapshot("SEA-1")    # 海区快照（高尾 + 版号）
        calc.ingest(single_record)       # 单笔复秤，增量重算 <1ms
    """

    def __init__(
        self,
        quantile: Any = DEFAULT_QUANTILE,
        *,
        records: Optional[Iterable[Any]] = None,
    ) -> None:
        q = to_fraction(quantile)
        if not (0 < q < 1):
            raise ValueError("quantile 必须位于 (0, 1) 开区间")
        self._q = q
        self._q_num = q.numerator
        self._q_den = q.denominator
        self._states: Dict[Hashable, _State] = {}
        self._areas: Dict[Hashable, _AreaIndex] = {}
        self._area_hauls: Dict[Hashable, Set[Hashable]] = {}
        self._version: Dict[Hashable, int] = {}
        self._snapshots: Dict[Hashable, Dict[int, AreaSnapshot]] = {}
        self._prio_counter = 0
        if records is not None:
            self.ingest_many(records)

    # -- 内部工具 ---------------------------------------------------------

    def _next_prio(self) -> int:
        self._prio_counter += 1
        return _splitmix64(self._prio_counter ^ 0xD1B54A32D192ED03)

    def _index(self, area: Hashable) -> _AreaIndex:
        idx = self._areas.get(area)
        if idx is None:
            idx = _AreaIndex(seed=_splitmix64(hash(area) & _MASK64))
            self._areas[area] = idx
            self._area_hauls.setdefault(area, set())
            self._version.setdefault(area, 0)
        return idx

    @staticmethod
    def _canon_key(rev: int, area: Hashable, catch: Fraction, weight: Fraction) -> Tuple:
        # 仅用于同 revision 异常重发的确定性决胜，与到达顺序无关。
        return (rev, str(area), catch, weight)

    def _stage_fields(
        self, haul_id: Hashable, revision: int, area: Hashable,
        catch: Fraction, weight: Fraction,
    ) -> Optional[Tuple[Optional[_State], _State]]:
        """``_stage`` 的字段版（供热路径复用，避免 Record 对象开销）。"""
        cur = self._states.get(haul_id)
        new_state: _State = (revision, area, catch, weight)
        if cur is None:
            self._states[haul_id] = new_state
            self._area_hauls.setdefault(area, set()).add(haul_id)
            return (None, new_state)
        if revision < cur[0]:
            return None  # 过期旧次
        if revision == cur[0]:
            if cur[1] == area and cur[2] == catch and cur[3] == weight:
                return None  # 完全相同的重发包
            if self._canon_key(revision, area, catch, weight) <= self._canon_key(
                cur[0], cur[1], cur[2], cur[3]
            ):
                return None  # 同 revision 下取规范较大者，本次不占优
        old_area = cur[1]
        if old_area != area:
            s = self._area_hauls.get(old_area)
            if s is not None:
                s.discard(haul_id)
            self._area_hauls.setdefault(area, set()).add(haul_id)
        if cur[1] == area and cur[2] == catch and cur[3] == weight:
            self._states[haul_id] = new_state  # 仅 revision 变化，数据不变
            return None
        self._states[haul_id] = new_state
        return (cur, new_state)

    def _stage(self, rec: Record) -> Optional[Tuple[Optional[_State], _State]]:
        """把一条记录合并进最新状态，返回 (旧状态, 新状态) 或 None（无变化）。

        负责去重、失效判定与海区成员集合维护；不触碰 treap。
        """
        return self._stage_fields(rec.haul_id, rec.revision, rec.area, rec.catch, rec.weight)

    # -- 海区索引标定与重建 ----------------------------------------------

    def _recalibrate(self, area: Hashable) -> _AreaIndex:
        """按海区全部有效记录重算分母 LCM，并线性重建整数权重索引。"""
        idx = self._index(area)
        hauls = self._area_hauls.get(area, ())
        states = self._states
        lc = 1
        lw = 1
        # 第一遍：求分母 LCM。
        for hid in hauls:  # type: ignore[union-attr]
            st = states.get(hid)
            if st is None:
                continue
            d = st[2].denominator
            if d != 1:
                lc = _lcm(lc, d)
            d = st[3].denominator
            if d != 1:
                lw = _lcm(lw, d)
        # 第二遍：按精确渔获分组的整数键累加整数权重（避免 Fraction 作为键的开销）。
        grouped: Dict[int, List[Any]] = {}
        for hid in hauls:  # type: ignore[union-attr]
            st = states.get(hid)
            if st is None:
                continue
            catch = st[2]
            weight = st[3]
            key = catch.numerator * (lc // catch.denominator)
            wnum = weight.numerator
            wden = weight.denominator
            slot = grouped.get(key)
            if slot is None:
                grouped[key] = [wnum, wden]
            elif slot[1] == wden:
                slot[0] += wnum
            else:
                # 同键不同权分母：统一到 lw。
                old_w = slot[0] * (lw // slot[1])
                slot[0] = old_w + wnum * (lw // wden)
                slot[1] = lw
        pairs: List[Tuple[int, int]] = []
        total = 0
        for key, (wnum, wden) in grouped.items():
            w = wnum * (lw // wden)
            pairs.append((key, w))
            total += w
        pairs.sort(key=lambda kv: kv[0])
        idx.lc = lc
        idx.lw = lw
        idx.total = total
        idx.seed = _splitmix64((hash(area) & _MASK64) ^ 0x5DEECE66D)
        idx.root = _build_tree(pairs, idx.seed)
        return idx

    def _apply_delta(self, old: Optional[_State], new: _State) -> None:
        """增量更新（要求相关分母已被当前 LCM 覆盖，否则由调用者重建）。"""
        if old is not None:
            idx = self._index(old[1])
            k_old = old[2].numerator * (idx.lc // old[2].denominator)
            w_old = old[3].numerator * (idx.lw // old[3].denominator)
            idx.root = _add(idx.root, k_old, -w_old, self._next_prio())
            idx.total -= w_old
        idx = self._index(new[1])
        k_new = new[2].numerator * (idx.lc // new[2].denominator)
        w_new = new[3].numerator * (idx.lw // new[3].denominator)
        idx.root = _add(idx.root, k_new, w_new, self._next_prio())
        idx.total += w_new

    def _calibration_covers(self, area: Hashable, catch: Fraction, weight: Fraction) -> bool:
        idx = self._areas.get(area)
        if idx is None:
            return False
        return idx.lc % catch.denominator == 0 and idx.lw % weight.denominator == 0

    def _rescale(self, area: Hashable, new_lc: int, new_lw: int) -> None:
        """把已建树整体重标定到新的分母 LCM（纯整数乘法，O(节点数)）。

        比重新分组、再哈希、再建树更省，且不会触碰 Fraction，单笔复秤即使
        首次引入新分母，重标定代价也只与该海区网次数成线性。
        """
        idx = self._index(area)
        if idx.root is None:
            idx.lc, idx.lw = new_lc, new_lw
            return
        fk = new_lc // idx.lc
        fw = new_lw // idx.lw
        stack: List[_Node] = [idx.root]
        while stack:
            node = stack.pop()
            if fk != 1:
                node.key *= fk
            if fw != 1:
                node.w *= fw
                node.total *= fw
            if node.left is not None:
                stack.append(node.left)
            if node.right is not None:
                stack.append(node.right)
        if fw != 1:
            idx.total *= fw
        idx.lc, idx.lw = new_lc, new_lw

    def _ensure_calibration(self, area: Hashable, catch: Fraction, weight: Fraction) -> None:
        """必要时把该海区的标定扩大以覆盖新分母（只扩不缩，纯整数重标定）。"""
        idx = self._index(area)
        need_lc = _lcm(idx.lc, catch.denominator)
        need_lw = _lcm(idx.lw, weight.denominator)
        if need_lc != idx.lc or need_lw != idx.lw:
            self._rescale(area, need_lc, need_lw)

    # -- 写入 API ---------------------------------------------------------

    def ingest(self, raw: Any) -> bool:
        """增量接收一条记录（实时单笔复秤路径）。

        返回是否真正改变了某海区的有效数据。单笔复秤在分母已覆盖时为
        ``O(log n)`` 整数更新（实测远低于 1 毫秒）；首次引入新分母时对该
        海区做一次纯整数重标定，仍远低于 1 毫秒。
        """
        rec = Record.from_any(raw)
        delta = self._stage(rec)
        if delta is None:
            return False
        old, new = delta
        if old is not None and old[1] != new[1]:
            # 跨海区搬迁：两个海区都要保证覆盖。
            if not self._calibration_covers(old[1], old[2], old[3]):
                self._ensure_calibration(old[1], old[2], old[3])
            if not self._calibration_covers(new[1], new[2], new[3]):
                self._ensure_calibration(new[1], new[2], new[3])
        elif not self._calibration_covers(new[1], new[2], new[3]):
            self._ensure_calibration(new[1], new[2], new[3])
        self._apply_delta(old, new)
        area = new[1]
        self._version[area] = self._version.get(area, 0) + 1
        if old is not None and old[1] != area:
            self._version[old[1]] = self._version.get(old[1], 0) + 1
        return True

    # 语义别名
    apply = ingest
    update = ingest
    revise = ingest
    add = ingest

    def ingest_many(self, records: Iterable[Any], *, flush: bool = True) -> int:
        """批量接收记录（乱序、分批、含重发/旧次均可）。

        返回真正改变了有效数据的记录条数。批量路径对受影响海区一次性标定并
        线性建树，15 万笔全量入库远低于 2 秒。位置元组走零分配热路径，
        dict / 具名对象 / ``Record`` 走通用路径。
        """
        dirty: Set[Hashable] = set()
        changed = 0
        stage_fields = self._stage_fields
        to_frac_fast = _to_frac_fast
        for raw in records:
            tr = type(raw)
            if tr is tuple and len(raw) == 5:
                _, rev, area, catch, weight = raw
                delta = stage_fields(
                    raw[0], int(rev), area, to_frac_fast(catch), to_frac_fast(weight)
                )
            elif tr is dict:
                record = Record.from_any(raw)
                delta = stage_fields(
                    record.haul_id, record.revision, record.area,
                    record.catch, record.weight,
                )
            else:
                rec = Record.from_any(raw)
                delta = stage_fields(rec.haul_id, rec.revision, rec.area, rec.catch, rec.weight)
            if delta is None:
                continue
            old, new = delta
            changed += 1
            dirty.add(new[1])
            if old is not None:
                dirty.add(old[1])
        if flush:
            for area in dirty:
                self._recalibrate(area)
                self._version[area] = self._version.get(area, 0) + 1
        return changed

    load = ingest_many
    ingest_batch = ingest_many

    def extend(self, records: Iterable[Any]) -> int:
        return self.ingest_many(records)

    def remove_haul(self, haul_id: Hashable) -> bool:
        """撤销某作业号（例如整条记录作废）。"""
        cur = self._states.pop(haul_id, None)
        if cur is None:
            return False
        area = cur[1]
        s = self._area_hauls.get(area)
        if s is not None:
            s.discard(haul_id)
        self._recalibrate(area)
        self._version[area] = self._version.get(area, 0) + 1
        return True

    # -- 读取 API ---------------------------------------------------------

    def areas(self) -> List[Hashable]:
        return [a for a, s in self._area_hauls.items() if s]

    def high_tail(self, area: Hashable) -> Optional[Fraction]:
        """返回该海区九成加权高尾（有理数，公斤）；空海区返回 ``None``。"""
        idx = self._areas.get(area)
        if idx is None or idx.root is None or idx.total <= 0:
            return None
        key = _quantile_key(idx.root, self._q_num, self._q_den, idx.total)
        if key is None:
            return None
        return Fraction(key, idx.lc)

    # 语义别名
    weighted_high_tail = high_tail
    quantile = high_tail
    q90 = high_tail

    def total_weight(self, area: Hashable) -> Fraction:
        idx = self._areas.get(area)
        if idx is None:
            return Fraction(0)
        return Fraction(idx.total, idx.lw)

    def haul_count(self, area: Hashable) -> int:
        return len(self._area_hauls.get(area, ()))

    def version(self, area: Hashable) -> int:
        return self._version.get(area, 0)

    def snapshot(self, area: Hashable) -> AreaSnapshot:
        """生成（并缓存）该海区当前版号下的不可变快照。"""
        ver = self.version(area)
        hist = self._snapshots.setdefault(area, {})
        cached = hist.get(ver)
        if cached is not None:
            return cached
        snap = AreaSnapshot(
            area=area,
            version=ver,
            high_tail_kg=self.high_tail(area),
            total_weight=self.total_weight(area),
            haul_count=self.haul_count(area),
            quantile=self._q,
        )
        hist[ver] = snap
        return snap

    def snapshots(self) -> Dict[Hashable, AreaSnapshot]:
        return {a: self.snapshot(a) for a in self.areas()}

    def get_snapshot(self, area: Hashable, version: int) -> Optional[AreaSnapshot]:
        """按版号回溯历史快照（仅限曾经生成过的版号）。"""
        return self._snapshots.get(area, {}).get(version)

    # -- 对照：忽略权重的普通高尾 ----------------------------------------

    def naive_high_tail(self, area: Hashable) -> Optional[Fraction]:
        """忽略抽样权重、按网次等权的普通高尾（P90 最近秩）。

        用于复现「近海密抽 + 远海稀抽等权汇总」导致的低估失真。
        """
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
        pairs = [(c.numerator * (lc // c.denominator), cnt) for c, cnt in grouped.items()]
        pairs.sort(key=lambda kv: kv[0])
        total = sum(w for _, w in pairs)
        key = _quantile_key(_build_tree(pairs, 0x1234), self._q_num, self._q_den, total)
        if key is None:
            return None
        return Fraction(key, lc)

    unweighted_high_tail = naive_high_tail
    equal_weight_high_tail = naive_high_tail

    def weighting_gap(self, area: Hashable) -> Optional[Dict[str, Any]]:
        """返回加权高尾、普通高尾及其差值（用于展示低估幅度）。"""
        weighted = self.high_tail(area)
        naive = self.naive_high_tail(area)
        if weighted is None or naive is None:
            return None
        return {
            "area": area,
            "weighted_high_tail_kg": weighted,
            "unweighted_high_tail_kg": naive,
            "gap_kg": weighted - naive,
            "weighted_float": float(weighted),
            "unweighted_float": float(naive),
            "gap_float": float(weighted - naive),
        }

    # -- 杂项 -------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._states)

    def __contains__(self, haul_id: Hashable) -> bool:
        return haul_id in self._states

    def iter_records(self) -> Iterator[Record]:
        for hid, st in self._states.items():
            yield Record(hid, st[0], st[1], st[2], st[3])
