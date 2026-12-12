"""捕捞配额审批台。

依据核算服务给出的海区九成加权高尾快照（:class:`~fishery.engine.AreaSnapshot`），
辅以审批台独管的**产卵期禁渔令开关**与**海区剩余可分配总配额（吨）**，
签发或拒绝捕捞许可证。

判定优先级（依次）
------------------

1. **资源偏低拒批**：高尾未达放行线（默认 180 kg）⇒ ``resource_low``。
2. **产卵期禁渔阻断**：该海区禁渔令开启 ⇒ ``closed_season``。
3. **配额告罄拦截**：剩余可分配总配额低于红线（默认 50 吨）⇒
   ``quota_exhausted``。
4. 否则**核准发证** ⇒ ``approved``。

「复秤翻线」：同一海区由低高尾快照切到高高尾快照时，第 1 条不再触发，审批
动作由拒批自然转为核准（其余条件不变时）。

不可篡改
--------

每次签发都依据「快照（含版号/读数）+ 本台当日禁渔令与配额状态」生成一张
不可变的 :class:`Permit` 并登记。已签发许可证按证号回溯时永远返回**签发
瞬间定格**的原始数据与批复；后续快照更新、禁渔令切换或配额调整都不改变
老证。证号内嵌签发载荷摘要并支持 :meth:`PermitDesk.verify` 自校验。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Dict, Hashable, List, Optional, Tuple

from .engine import AreaSnapshot, to_fraction

__all__ = [
    "PermitDesk",
    "Permit",
    "Decision",
    "DECISION_APPROVED",
    "DECISION_RESOURCE_LOW",
    "DECISION_CLOSED_SEASON",
    "DECISION_QUOTA_EXHAUSTED",
    "APPROVAL_THRESHOLD_KG",
    "QUOTA_REDLINE_TONS",
]

# 放行线：高尾须达到（≥）180 kg 才可能核准。
APPROVAL_THRESHOLD_KG = Fraction(180)

# 配额红线：剩余可分配总配额须不少于 50 吨才可能核准。
QUOTA_REDLINE_TONS = Fraction(50)

DECISION_APPROVED = "approved"
DECISION_RESOURCE_LOW = "resource_low"
DECISION_CLOSED_SEASON = "closed_season"
DECISION_QUOTA_EXHAUSTED = "quota_exhausted"

_DECISION_LABEL = {
    DECISION_APPROVED: "核准发证",
    DECISION_RESOURCE_LOW: "资源偏低拒批",
    DECISION_CLOSED_SEASON: "禁渔期阻断",
    DECISION_QUOTA_EXHAUSTED: "配额告罄拦截",
}


def _frac(value: Any) -> Fraction:
    return to_fraction(value)


def _canonical_permit_payload(
    area: Hashable,
    version: Optional[int],
    high_tail: Optional[Fraction],
    threshold: Fraction,
    closed: bool,
    remaining: Fraction,
    redline: Fraction,
) -> str:
    """许可证签发载荷的规范字符串（仅含许可证自身保存的字段）。"""
    ht = "None" if high_tail is None else str(high_tail)
    return "|".join(
        [
            f"area={area!r}",
            f"version={version}",
            f"high_tail={ht}",
            f"threshold={threshold}",
            f"closed={closed}",
            f"remaining={remaining}",
            f"redline={redline}",
        ]
    )


@dataclass(frozen=True)
class Decision:
    """一次审批动作的不可变结果。"""

    area: Hashable
    decision: str
    reason: str
    snapshot_version: Optional[int]
    high_tail_kg: Optional[Fraction]
    high_tail_float: Optional[float]
    threshold_kg: Fraction
    closed_season: bool
    remaining_tons: Fraction
    quota_redline_tons: Fraction
    permit_id: Optional[str] = None

    @property
    def approved(self) -> bool:
        return self.decision == DECISION_APPROVED

    @property
    def label(self) -> str:
        return _DECISION_LABEL.get(self.decision, self.decision)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "area": self.area,
            "decision": self.decision,
            "reason": self.reason,
            "approved": self.approved,
            "snapshot_version": self.snapshot_version,
            "high_tail_kg": None if self.high_tail_kg is None else str(self.high_tail_kg),
            "high_tail_float": self.high_tail_float,
            "threshold_kg": str(self.threshold_kg),
            "closed_season": self.closed_season,
            "remaining_tons": str(self.remaining_tons),
            "quota_redline_tons": str(self.quota_redline_tons),
            "permit_id": self.permit_id,
        }


@dataclass(frozen=True)
class Permit:
    """已签发的捕捞许可证（签发瞬时定格，不可篡改）。"""

    permit_id: str
    area: Hashable
    snapshot_version: Optional[int]
    high_tail_kg: Optional[Fraction]
    high_tail_float: Optional[float]
    threshold_kg: Fraction
    closed_season: bool
    remaining_tons: Fraction
    quota_redline_tons: Fraction
    payload_hash: str

    @property
    def approved(self) -> bool:
        return True

    def canonical_payload(self) -> str:
        return _canonical_permit_payload(
            self.area,
            self.snapshot_version,
            self.high_tail_kg,
            self.threshold_kg,
            self.closed_season,
            self.remaining_tons,
            self.quota_redline_tons,
        )

    def as_dict(self) -> Dict[str, Any]:
        return {
            "permit_id": self.permit_id,
            "area": self.area,
            "snapshot_version": self.snapshot_version,
            "high_tail_kg": None if self.high_tail_kg is None else str(self.high_tail_kg),
            "high_tail_float": self.high_tail_float,
            "threshold_kg": str(self.threshold_kg),
            "closed_season": self.closed_season,
            "remaining_tons": str(self.remaining_tons),
            "quota_redline_tons": str(self.quota_redline_tons),
            "payload_hash": self.payload_hash,
        }


class PermitDesk:
    """捕捞配额审批台。

    :param approval_threshold_kg: 放行线（默认 180 kg，高尾须达到它）。
    :param quota_redline_tons: 配额红线（默认 50 吨，剩余低于它即告罄）。
    """

    def __init__(
        self,
        *,
        approval_threshold_kg: Any = APPROVAL_THRESHOLD_KG,
        quota_redline_tons: Any = QUOTA_REDLINE_TONS,
    ) -> None:
        self.approval_threshold_kg = _frac(approval_threshold_kg)
        self.quota_redline_tons = _frac(quota_redline_tons)
        self._closed: Dict[Hashable, bool] = {}
        self._remaining: Dict[Hashable, Fraction] = {}
        self._permits: Dict[str, Permit] = {}
        self._permit_seq = 0

    # -- 审批台独管状态 ---------------------------------------------------

    def set_closed_season(self, area: Hashable, closed: bool = True) -> None:
        """拉响/解除某海区产卵期禁渔令。"""
        self._closed[area] = bool(closed)

    def close_season(self, area: Hashable) -> None:
        self.set_closed_season(area, True)

    def open_season(self, area: Hashable) -> None:
        self.set_closed_season(area, False)

    def is_closed_season(self, area: Hashable) -> bool:
        return bool(self._closed.get(area, False))

    def set_remaining_quota(self, area: Hashable, tons: Any) -> None:
        """设定该海区剩余可分配总配额（吨）。"""
        self._remaining[area] = _frac(tons)

    def remaining_quota(self, area: Hashable) -> Fraction:
        return self._remaining.get(area, Fraction(0))

    def deduct_quota(self, area: Hashable, tons: Any) -> Fraction:
        """从剩余配额中扣减（可为负，表示回补），返回剩余量。"""
        rem = self.remaining_quota(area) - _frac(tons)
        self._remaining[area] = rem
        return rem

    # -- 核心审批 ---------------------------------------------------------

    def _evaluate(
        self,
        snapshot: AreaSnapshot,
        area: Hashable,
        closed: bool,
        remaining: Fraction,
    ) -> Tuple[str, str]:
        q = snapshot.high_tail_kg
        # 「放行线以上」：高尾须达到（≥）放行线；未达则资源偏低。
        if q is None or q < self.approval_threshold_kg:
            return (
                DECISION_RESOURCE_LOW,
                f"加权高尾 {q} 未达放行线 {self.approval_threshold_kg} kg",
            )
        if closed:
            return (
                DECISION_CLOSED_SEASON,
                "产卵期禁渔令生效，阻断捕捞许可签发",
            )
        # 「扣到红线以下」：剩余配额低于红线即告罄。
        if remaining < self.quota_redline_tons:
            return (
                DECISION_QUOTA_EXHAUSTED,
                f"剩余可分配配额 {remaining} 吨低于红线 {self.quota_redline_tons} 吨",
            )
        return (
            DECISION_APPROVED,
            f"高尾 {q} kg 达到放行线 {self.approval_threshold_kg} kg，"
            f"剩余配额 {remaining} 吨充足，核准发证",
        )

    def decide(
        self,
        snapshot: AreaSnapshot,
        area: Optional[Hashable] = None,
        *,
        remaining_tons: Optional[Any] = None,
        closed: Optional[bool] = None,
    ) -> Decision:
        """依据快照与审批台状态作出审批动作（核准时同步签发许可证）。

        :param snapshot: 核算服务输出的海区快照（含版号）。
        :param area: 海区标识；缺省取快照自带的海区。
        :param remaining_tons: 临时覆盖剩余配额（不写入长期状态）。
        :param closed: 临时覆盖禁渔令状态（不写入长期状态）。
        """
        if area is None:
            area = snapshot.area

        closed_flag = self.is_closed_season(area) if closed is None else bool(closed)
        remaining = (
            self.remaining_quota(area) if remaining_tons is None else _frac(remaining_tons)
        )
        decision, reason = self._evaluate(snapshot, area, closed_flag, remaining)

        permit_id: Optional[str] = None
        if decision == DECISION_APPROVED:
            permit = self._issue(snapshot, area, closed_flag, remaining)
            permit_id = permit.permit_id

        return Decision(
            area=area,
            decision=decision,
            reason=reason,
            snapshot_version=snapshot.version,
            high_tail_kg=snapshot.high_tail_kg,
            high_tail_float=snapshot.high_tail_float,
            threshold_kg=self.approval_threshold_kg,
            closed_season=closed_flag,
            remaining_tons=remaining,
            quota_redline_tons=self.quota_redline_tons,
            permit_id=permit_id,
        )

    # 语义别名
    approve = decide
    evaluate = decide

    def _issue(
        self,
        snapshot: AreaSnapshot,
        area: Hashable,
        closed: bool,
        remaining: Fraction,
    ) -> Permit:
        self._permit_seq += 1
        payload = _canonical_permit_payload(
            area,
            snapshot.version,
            snapshot.high_tail_kg,
            self.approval_threshold_kg,
            closed,
            remaining,
            self.quota_redline_tons,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        permit_id = f"FC-{area}-{snapshot.version}-{self._permit_seq:06d}-{digest[:12]}"
        permit = Permit(
            permit_id=permit_id,
            area=area,
            snapshot_version=snapshot.version,
            high_tail_kg=snapshot.high_tail_kg,
            high_tail_float=snapshot.high_tail_float,
            threshold_kg=self.approval_threshold_kg,
            closed_season=closed,
            remaining_tons=remaining,
            quota_redline_tons=self.quota_redline_tons,
            payload_hash=digest,
        )
        self._permits[permit_id] = permit
        return permit

    # -- 回溯 -------------------------------------------------------------

    def lookup(self, permit_id: str) -> Permit:
        """按证号回溯许可证，返回签发瞬间定格的原始数据与批复。"""
        try:
            return self._permits[permit_id]
        except KeyError as exc:
            raise KeyError(f"未登记的许可证号: {permit_id}") from exc

    def get_permit(self, permit_id: str) -> Permit:
        return self.lookup(permit_id)

    def verify(self, permit_id: str) -> bool:
        """校验证号内嵌摘要与定格载荷是否一致（防篡改自校验）。"""
        permit = self.lookup(permit_id)
        digest = hashlib.sha256(permit.canonical_payload().encode("utf-8")).hexdigest()
        return digest == permit.payload_hash

    def permits(self) -> List[Permit]:
        return list(self._permits.values())

    def permit_count(self) -> int:
        return len(self._permits)
