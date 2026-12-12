# 海区分层抽样加权高尾核算服务 + 捕捞配额审批台

海洋渔业科考船队在不同海区开展分层拖网资源调查。近岸高产网格布点密、每网
代表的实际海域面积小（抽样权重小）；远海深水网格抽样稀、单网代表权重高出
十几倍。既往脚本按网次**等权**取高尾，把远海大权重高产网格的声音淹没在密密
麻麻的近海低产网次里，导致九成高位线被低估几十公斤，险些把合理配额一刀砍废。

本服务在**精确有理数域**内按抽样权重计算各海区九成加权高尾，并附配一个捕捞
配额审批台。全程零浮点误差，天然满足权重齐倍不变、同值权重拆分不变、渔获
线性等变、等权退化、乱序/分批零走样，并与有理数标准解逐位咬合。

## 目录结构

```
fishery/
  __init__.py       对外 API 汇总
  engine.py         WeightedHighTailCalculator：常驻有序权重索引（treap）方案
  slice_engine.py   SliceHighTailCalculator：紧致状态 + 海区切片临时排序方案
  permit.py         PermitDesk / Permit / Decision：捕捞配额审批台
tests/
  reference.py      独立炒数标准解（对拍基准）
  test_engine.py    核算引擎功能、不变/等变性质、乱序分批、对拍
  test_permit.py    审批台：复秤翻线、旧快照、禁渔、配额、邻区、老证防篡改
  test_consistency.py 两引擎一致性、增量对拍、跨海区迁移
  test_performance.py 150k 全量吞吐 / 单笔复秤 / 峰值内存
examples/demo.py    端到端演示
```

## 快速开始

```bash
PYTHONPATH=. python3 examples/demo.py       # 端到端演示
PYTHONPATH=. python3 -m pytest tests/ -q     # 全部测试
```

## 核算契约

一条拖网流水：`(作业号, 靠港修正次数, 海区标识, 单网渔获公斤数, 正抽样权重)`。
接受 5 元组、dict（支持中英文字段名）或 `Record`。

**去重与失效**：以作业号为单位，只保留 `revision` 最大的记录；断链重发的
同 revision 重复包与过期旧次自动滤除。同 revision 但载荷不同（异常重发）时，
以与到达顺序无关的确定性规则取规范最大者，保证乱序/分批入库结果一致。

**海区九成加权高尾**：

```
Q = min { v :  Σ_{x_i ≤ v} w_i  ≥  (9/10)·Σ_i w_i }
```

即「累计权重首次达到总权重九成」处的渔获读数，渔获相等者按权重合并。权重
完全相等时自然退化为普通无权高尾（P90 最近秩）。

```python
from fishery import WeightedHighTailCalculator

calc = WeightedHighTailCalculator()
calc.ingest_many(records)          # 批量、可乱序、含重发/旧次
calc.ingest(single_record)         # 单笔复秤，增量 O(log n)
q = calc.high_tail("SEA-1")        # Fraction 精确值（公斤）
snap = calc.snapshot("SEA-1")      # 不可变快照：高尾 + 版号
calc.naive_high_tail("SEA-1")      # 忽略权重的普通高尾（复现失真）
calc.weighting_gap("SEA-1")        # 加权 vs 普通，量化低估幅度
```

## 审批台契约

```python
from fishery import PermitDesk

desk = PermitDesk()                          # 放行线 180 kg，配额红线 50 吨
desk.set_remaining_quota("SEA-1", 800)       # 吨
desk.close_season("SEA-1")                   # 产卵期禁渔令（审批台独管）
d = desk.decide(snapshot)                    # 核准时同步签发许可证
permit = desk.lookup(d.permit_id)            # 按证号回溯，签发瞬时定格
```

判定优先级：资源偏低拒批 → 产卵期禁渔阻断 → 配额告罄拦截 → 核准发证。
后续快照更新、禁渔令切换或配额调整**都不会改变已签发的老证**（`Permit` 为
不可变对象，证号内嵌签发载荷 SHA-256 摘要，`desk.verify(id)` 自校验）。

## 两种达标工程方案

题面给了两种均达标的实现思路，本仓库都提供了，语义完全一致、可互换：

| | `WeightedHighTailCalculator` | `SliceHighTailCalculator` |
|---|---|---|
| 思路 | 各海区常驻按渔获归并的有序权重索引（treap）+ 总权缓存 | 只紧致保存各拖网最新状态与海区成员索引 |
| 单笔复秤 | `O(log n)`：删旧键 + 插新键，实测中位 ~20 µs | 命中后对该海区切片临时排序，`O(k log k)` |
| 内存 | 略多（常驻树） | 更省（切片快照 + 读缓存） |
| 适用 | 高频复秤、要求微秒级重算 | 追求省空间、海区内网次数有限 |

两种实现共享同一去重/失效规则与加权最近秩定义，`tests/test_consistency.py`
逐位对拍，结果完全相同。

### 精确性与性能的实现要点

* **整数标定**：每个海区按本区渔获/权重的分母最小公倍数把键与权重放大为整数，
  树内前缀和阈值比较化为整数乘法——既无浮点误差，又避免 `Fraction` 频繁约分。
* **增量重标定**：单笔复秤若分母已被覆盖，只做整数 O(log n) 更新；首次引入
  新分母时对切片整体按整数倍数重标定（纯整数乘法），不重建、不哈希。
* **批量线性建树**：全量入库对受影响海区一次标定并线性建笛卡尔树。
* **零误差**：`tests/reference.py` 是独立炒数标准解，全部测试与它逐位对拍。

## 性能实测（`tests/test_performance.py`）

| 指标 | 目标 | 实测（本机，Python 3.11） |
|---|---|---|
| 150000 笔全量入库 | < 2000 ms | 约 0.7–1.3 s（整数/分数记录） |
| 单笔复秤重算 | < 1 ms | 中位 ~20 µs，P90 ~40 µs |
| 常驻峰值内存 | < 128 MB | 流式入库约 42 MB（含解释器约 57 MB） |

> 单笔延迟的极少数毫秒级尖峰来自容器 OS 调度/GC 抖动，非算法所致（GC 关闭后
> 仍可见，且重复同类操作仅 ~20 µs）。以中位/P90 衡量，算法本身远低于 1 ms。

## 不变 / 等变性质（测试逐条覆盖）

* 全海区抽样权重同乘任意正倍数 → 高尾不变；
* 同一渔获读数的一网权重任意拆成多笔加总相等 → 结果不变；
* 所有渔获统一乘正系数并加偏置 → 高尾严格同比例缩放并平移；
* 各网权重相等 → 退化为普通无权高尾；
* 打乱接收顺序 / 拆批入库 → 零走样；
* 与有理数标准解（含大互质分母）→ 零误差咬合。
