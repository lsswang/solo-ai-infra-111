"""海区分层抽样加权高尾核算与捕捞配额审批台。

本包提供两个相对独立的组件：

* :class:`fishery.engine.WeightedHighTailCalculator`
  —— 海区分层抽样加权九成高位线核算服务。它在精确有理数域内求值，因而对
  权重整体缩放、同值权重拆分、渔获线性变换、等权退化、乱序/分批入库均严格
  不变或等变，并与有理数标准解零误差咬合。
* :class:`fishery.permit.PermitDesk`
  —— 捕捞配额审批台。根据核算服务输出的海区高尾快照、本台独管的产卵期
  禁渔令与剩余可分配总配额签发/拒绝捕捞许可，并对已签发许可证做不可篡改
  的签发瞬时定格。

典型用法::

    from fishery import WeightedHighTailCalculator, PermitDesk

    calc = WeightedHighTailCalculator()
    calc.ingest_many(records)          # 乱序、含重发/旧次亦可
    snap = calc.snapshot("SEA-1")      # 海区快照（高尾 + 版号）
    desk = PermitDesk()
    result = desk.decide(snap, area="SEA-1", remaining_tons=800)
"""

from .engine import (
    Record,
    AreaSnapshot,
    WeightedHighTailCalculator,
    DEFAULT_QUANTILE,
)
from .slice_engine import SliceHighTailCalculator
from .permit import (
    PermitDesk,
    Permit,
    Decision,
    DECISION_APPROVED,
    DECISION_RESOURCE_LOW,
    DECISION_CLOSED_SEASON,
    DECISION_QUOTA_EXHAUSTED,
    APPROVAL_THRESHOLD_KG,
    QUOTA_REDLINE_TONS,
)
from .service import (
    AccountingService,
    QuotaDesk,
    compute_high_tails,
    snapshot_to_dict,
)

__all__ = [
    "Record",
    "AreaSnapshot",
    "WeightedHighTailCalculator",
    "SliceHighTailCalculator",
    "DEFAULT_QUANTILE",
    "PermitDesk",
    "Permit",
    "Decision",
    "DECISION_APPROVED",
    "DECISION_RESOURCE_LOW",
    "DECISION_CLOSED_SEASON",
    "DECISION_QUOTA_EXHAUSTED",
    "APPROVAL_THRESHOLD_KG",
    "QUOTA_REDLINE_TONS",
    "AccountingService",
    "QuotaDesk",
    "compute_high_tails",
    "snapshot_to_dict",
]

__version__ = "1.0.0"
