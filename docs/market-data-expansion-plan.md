# 行情数据扩展方案 —— 从「只监控价格」到「多因子走势研判」

> 状态：**方案阶段（P0 已探测完成，P1-P6 待实施）**
> 决策已定：① LLM 升级为**分析层**（参与走势判断与持有建议）；② 数据**全覆盖**（量价 + 比价 + 宏观 + ETF/库存）；③ tick 走**新增 `market_ticks` 表**，`prices` 保持不动。
> 探测依据：`backend/scripts/probe_market_indicators.py`（实跑 4.03s）+ `probe_market_indicators.json`
> 关联文档：[infra-refactor-plan.md](./infra-refactor-plan.md)（provider 化模式沿用其 §1/§3）

---

## 1. 现状诊断

当前系统能给的输入只有**价格的一维投影**，具体三处硬伤：

| # | 问题 | 位置 | 后果 |
|---|---|---|---|
| 1 | 数据源明明返回 14-44 个字段，只取 3 个 | `providers/price/base.py:15` `FIELD_INDEX_MAP = {"price": 0, "time": 6, "date": 12}` | 成交量、持仓量、买卖价、今开、最高、最低、昨收**全部在响应里被丢弃**，零成本信息浪费 |
| 2 | 派生指标只有纯价格统计 | `service/advice/context.py:20` `MarketIndicators` | 只有均值/标准差/斜率/均线/区间位置，**没有量、没有跨品种、没有宏观** |
| 3 | LLM 只是措辞层 | `service/advice/advisor.py` `SYSTEM_PROMPT` | 硬约束禁止模型改结论、禁止重算，只改写 `rationale`。**它现在不分析，只润色** |

第 3 点是本次方案的核心变量：需求「LLM 综合判断走势」不是加字段能解决的，要改契约。

---

## 2. 探测结论（实测，2026-12-03 11:36）

### 2.1 可用源

| 源 | 端点 | 频率 / 延迟 | 拿到什么 | 实测值 |
|---|---|---|---|---|
| 新浪 hq（已在用） | `hq.sinajs.cn/list=` | 实时，批量 | `gds_AUTD` 14 字段：现价/买/卖/高/低/时间/昨收/今开/**成交量** | 786.61，买卖 786.40/786.90，高 788.39，低 777.52，量 **32,648 手** |
| 新浪 hq `nf_`（新增用法） | 同上，同一次请求 | 实时 | 国内期货 **44 字段**，含**持仓量 + 成交量 + 5 档盘口** | 沪金主力 持仓 **164,311** 手，成交 **302,370** 手 |
| 上期所官方 | `/data/tradedata/future/dailydata/kx{YYYYMMDD}.dat` | T+1（收盘后） | 每个合约开/高/低/结算/成交/持仓/**持仓变化** | 9 个黄金合约，au2612 持仓 3,627（变化 **-615**） |
| FRED CSV | `fred.stlouisfed.org/graph/fredgraph.csv?id=` | T+1，无需 Key | 实际利率/通胀预期/名义利率 | DFII10 **2.88%**、T10YIE **2.16%**、DGS10 **5.06%**（自洽：5.06−2.16≈2.90） |
| CFTC COT | `/dea/newcot/deafut.txt` | 周度，滞后 3 天 | 黄金非商业多空/商业多空/总持仓 | 2026-11-24：OI 373,563，非商业 **多 202,707 / 空 45,358 → 净多 157,349** 手 |
| 东方财富 | `push2.eastmoney.com/api/qt/stock/get?secid=1.518880` | 实时 | 国内黄金 ETF：成交额/换手率/**规模** | 成交额 **26.66 亿**，换手 3.16%，规模 **844.3 亿** |
| 上金所官方 | `/sjzx/mrhq_data` POST `date=` | T+1 | 各合约 OHLC + 涨跌幅（**无成交量**） | Au(T+D) 784.5/773.29/788.0/766.25，−0.748% |

### 2.2 实测坑（必须写进实现，否则线上表现为「偶发故障」）

1. **FRED 会挂起伪装成 Chrome 的 UA**：同一 URL，Chrome UA 40s 超时 ×4 全失败；requests 默认 UA 0.6s 返回。→ FRED 单独用默认 UA，不复用 `SINA_HEADERS`。
2. **SGE 每日行情没有成交量**：只有 7 列（合约/开/收/高/低/涨跌/涨跌幅）。→ 成交量必须走新浪或上期所，SGE 只做 T+1 校验。
3. **SPDR 持仓吨数取不到**：`spdrgoldshares.com` 的 CSV 重定向到 `api.spdrgoldshares.com` 但返回 PDF；`gold.org`/`jijinhao` 均无干净 JSON。→ 用 **IAU 市值 ÷ 金价 ÷ 32150.7 反推隐含吨数**（实测 540.8 亿 ÷ 3671 ÷ 32150.7 ≈ 458 吨，量级合理）。这是数学恒等式，不是估算。
4. **`gds_` 尾部两列含义未确认**：AUTD 为 `7.00, 12.00`，AGTD 为 `46.00, 1.00`，无法与延期费/交收量/买量对上。→ **不猜、不用**。
5. **成交量是当日累计值**：不做日切就跨日累加，量比会严重失真。
6. **单位三套**：T+D 1 手 = 1kg、沪金 1 手 = 1000g、沪银 1 手 = 15kg。混用必错。

### 2.3 一次请求能拿到的比价（零新增依赖）

| 指标 | 公式 | 实测 |
|---|---|---|
| 金银比 | XAU / XAG | **80.05** |
| 内外溢价率 | (AuTD − XAU×USDCNY/31.1035) / 伦敦金 | **+0.288 元/g（+0.037%）** |
| 期现基差 | GC − XAU | **+25.90 USD/oz** |
| 沪金−T+D 价差 | nf_AU0 − gds_AUTD | **+0.89 元/g** |
| 油金比 | CL / XAU × 1000 | 23.70 |
| 铜金比 | HG / XAU | 0.155 |
| 美元指数 / VIX | DINIW / znb_VIX | 105.00 / 18.37 |

---

## 3. 目标架构

### 3.1 分层

```
采集层                    指标层（纯函数）              消费层
─────────────────────    ────────────────────────    ──────────────────────
tick · 10s               量价 8 · 波动 4             规则信号 signals.py
  新浪批量（1 次请求）    动量 3 · 位置 4       ──▶    ├─ 阈值判定 → 动作/克数
比价 · 5min              比价 5 · 宏观 3              └─ 硬约束不可越权
  新浪批量（同源）        结构 2
                                    │
宏观 · 日/周              ─────────┘                LLM 分析层 analyst.py（新）
  上期所 / FRED / COT                               ├─ 走势研判（短/中）
  ETF 规模（东财/新浪）                              ├─ 持有建议（定性）
                                                    └─ 失效条件（可证伪）
```

### 3.2 表设计

**`market_ticks`（新增，不动 `prices`）**

```sql
CREATE TABLE market_ticks (
    id            INTEGER PRIMARY KEY,
    timestamp     INTEGER NOT NULL,      -- epoch 秒
    symbol        TEXT    NOT NULL,
    trade_date    TEXT,                  -- 源日期，用于成交量日切
    price         REAL    NOT NULL,
    bid           REAL, ask        REAL,
    open          REAL, high       REAL,   low        REAL, prev_close REAL,
    volume        REAL,                  -- 当日累计，单位见 units.py
    open_interest REAL,
    source        TEXT
);
CREATE INDEX idx_ticks ON market_ticks(symbol, timestamp);
```

**`market_daily`（新增，日/周低频指标，参考 `calendar_cache` 的「缓存落库、无过期」做法）**

```sql
CREATE TABLE market_daily (
    series     TEXT NOT NULL,   -- real_yield / cot_net / shfe_oi / etf_tonnes ...
    day        TEXT NOT NULL,   -- YYYY-MM-DD（周度用发布日）
    value      REAL NOT NULL,
    as_of      TEXT,            -- 数据自身时点（COT 用报告日）
    meta       TEXT,            -- JSON：原始字段，便于回溯
    PRIMARY KEY (series, day)
) WITHOUT ROWID;
```

**`prices` 保持只增不改**：历史 tick、`prices_daily` 聚合、图表 SQL、回测口径全部不动。

### 3.3 模块落位

| 模块 | 路径 | 职责 |
|---|---|---|
| 行情采集 | `providers/market/sina_batch.py` | 一次请求拉 N 品种，返回 `MarketTick` 列表 |
| 官方日线 | `providers/market/shfe.py` | kx{date}.dat → 合约级 OHLC/成交/持仓/持仓变化 |
| 宏观 | `providers/market/fred.py` · `cot.py` | 日/周序列 |
| ETF | `providers/market/etf.py` | 东财规模 + IAU 隐含吨数 |
| 单位/换算 | `providers/market/units.py` | symbol → (手→克, 币种, 精度) |
| 指标 | `service/indicators/*.py` | 纯函数，输入序列输出指标，可单测 |
| 分析 | `service/advice/analyst.py` | LLM 研判（新）+ 校验 + 降级 |

---

## 4. 指标清单

分三级：**A 级进规则信号**（确定性、可回测）、**B 级进 LLM 上下文**（辅助解释）、**C 级仅存不展示**（先攒历史再定阈值）。

### 4.1 量价类（A 级，本次最大增量）

| 指标 | 公式 | 阈值建议 | 为什么有用 |
|---|---|---|---|
| 量比 | 本时段成交量 / 近 5 日同时段均量 | > 1.5 放量、< 0.7 缩量 | 判断异动是否有资金配合 |
| 持仓变化率 | (OI_t − OI_{t-1}) / OI_{t-1} | ±3% | **增仓上涨=趋势确认，减仓上涨=空头回补**，这两者含义相反，是当前完全缺失的判断维度 |
| 量价配合 | 价格变化方向 × 成交量分位 | 价涨量缩 → 背离 | 顶背离/底背离的标准检测 |
| OBV 斜率 | 累积量能线性回归斜率 | 斜率符号 vs 价格符号 | 量能是否领先价格转向 |
| 点差 | (ask − bid) / mid × 10000 bp | > 常态 2 倍 → 流动性变差 | 冲击成本、异常时段识别 |
| 日内振幅 | (high − low) / prev_close | 分位 | 比 std 更贴近真实波动 |
| 跳空 | (open − prev_close) / prev_close | ±0.5% | 隔夜消息面强度 |
| 当日涨跌幅 | (price − prev_close) / prev_close | — | 目前要靠自己攒 tick 才能算，源里就有 |

### 4.2 波动与动量（A/B）

| 指标 | 说明 |
|---|---|
| ATR(14) % | 真实波幅，比现有 `std/avg` 抗跳空，用于设止损与价位区间宽度 |
| 布林 %B + 带宽 | %B>1 突破上轨；带宽收缩=挤压，常预示方向选择 |
| RSI(14) | >70 超买 / <30 超卖；**震荡市有效，单边市会钝化**——只在趋势判定为 stable 时启用 |
| MACD 柱 | 零轴上下 + 柱体收敛/扩张，判断动量转折 |
| ROC(20) | 20 周期变化率，与 MA20 偏离互为验证 |

### 4.3 比价（B 级）

金银比 80.05 / 内外溢价 +0.037% / 期现基差 +25.90 / 沪金−TD +0.89 / 油金比 / 铜金比 / DXY / VIX。

**注意相关性冗余**：DXY、实际利率、金银比三者高度相关，若同时作为独立信号会**放大同一个观点**。规则层只允许「实际利率 + 金银比」进入，DXY 仅作上下文展示。

### 4.4 宏观（B/C 级）

实际利率 2.88%（黄金持有的机会成本，理论上的第一性负相关）、通胀预期 2.16%、COT 净多 157,349 手（拥挤度）、上期所持仓变化（-615 手）、ETF 隐含吨数（458 吨 + 周变化）。

**频率决定用途**：日级/周级数据**只做背景，绝不做触发**。否则会出现「周二的数据在周四触发一条买入」。

### 4.5 趋势结构（B 级）

用摆动高低点序列判定 HH/HL（上升结构）、LH/LL（下降结构）、区间震荡。当前只有「斜率方向」，分不清「趋势中的回调」和「趋势反转」。

---

## 5. LLM 分析层改造（核心）

### 5.1 契约变更

| | 现状 `advisor.py` | 新增 `analyst.py` |
|---|---|---|
| 输入 | 规则理由 + 少量指标 | 完整指标 + 规则信号 + 持仓 + 计划 + stale 标记 |
| 输出 | `{rationale}` 一段话 | 结构化研判（见下） |
| 权限 | 禁改结论、禁重算 | **可给方向判断，仍禁克数与金额** |
| 失败 | 回退规则措辞 | 回退「无研判」并在通知里省略该段 |

输出 schema：

```json
{
  "stance": "bullish | neutral | bearish",
  "confidence": 0.0,
  "horizon": { "short": "一句话", "mid": "一句话" },
  "drivers": [{ "factor": "实际利率", "reading": "2.88%", "impact": "negative" }],
  "risks": ["..."],
  "hold_advice": "定性建议：继续持有 / 逢高减 / 分批补 / 观望",
  "invalidations": ["若实际利率跌破 2.5%，本条看空失效"]
}
```

**为什么保留「禁克数/金额」**：LLM 无法知道用户可用现金与计划批次，让它说克数只会制造不可执行的建议。定性方向 + 系统给的克数，才是可落地组合。

### 5.2 校验与降级（三道闸）

1. **Schema 校验**：字段缺失/类型错 → 丢弃该次输出，回退无研判。
2. **一致性检查**：`stance` 与规则动作方向严重冲突（如规则判 `BUY` 而 LLM 判 `bearish` 且 confidence>0.7）→ **记录冲突、保留规则动作**，研判标注「与系统结论存在分歧」，交给用户自己看。不静默覆盖，也不静默丢弃。
3. **数字白名单**：输出里出现的数字必须能在输入指标中找到，否则视为编造 → 整段丢弃。这是防幻觉最有效的一招。

### 5.3 缓存

`cache_key = hash(指标快照 + 信号集 + 持仓摘要)`。指标不变就不重复调用，沿用 `ai_service.complete(..., cache_key)` 现有机制。

---

## 6. 采集调度

| 频率 | 任务 | 请求数 | 失败影响 |
|---|---|---|---|
| 10s | 监控品种（`gds_AUTD`、`hf_XAU`）批量 | 1 | 主链路，沿用现有回退链 |
| 5min | 比价品种 10 个批量（含监控品种，保证同一时刻） | 2 | 比价降级为 N/A，不影响主链路 |
| 1h | 宏观四源（上期所 / FRED / COT / ETF），按「库里最新一天」节流 | ≤7 | 宏观层滞后，不影响主链路 |
比价那 2 次请求的构成：huilvbiao 只带 3 个品种（AUTD/XAU/GC），其余 7 个由新浪一次补齐。
把监控品种也算进比价批次，是为了让一次快照内的所有输入来自**同一时刻** ——
拿 10 秒前的金价和 5 分钟前的银价算比值，波动大时误差足以翻转结论。

---

## 7. 实施阶段

| 阶段 | 内容 | 验收标准 |
|---|---|---|
| **P1** 采集扩展 | `PriceQuote` → `MarketTick`；`market_ticks` 建表与迁移；新浪解析支持全字段 | 库里每个 tick 有 volume/OI/bid/ask/open/high/low；`fetch` 失败仍返回 None 不抛异常 |
| **P2** 比价层 | 批量 provider + `market_daily` 落库；金银比/溢价/基差计算 | 一次请求 7 品种，溢价率与手工核算一致（误差 < 0.01） |
| **P3** 宏观层 | 上期所 + FRED + COT + ETF，各自日/周调度与缓存 | 断网时不影响 tick 主链路；`as_of` 正确回填 |
| **P4** 指标层 | `service/indicators/` 纯函数 + 单测 | 量比/ATR/RSI/%B/OI 变化各有边界用例（空序列、单点、累计值日切） |
| **P5** 分析层 | `analyst.py` + schema 校验 + 三道闸 + 降级 | 断 LLM 时主流程不报错；编造数字的注入用例被拦截 |
| **P6** 展示 | 前端指标分组展示 + stale 角标 | 陈旧数据显示为灰值而非错误值 |

依赖顺序：P1 → P2 → P4 可并行 P3 → P5 依赖 P4/P3 → P6 最后。

---

## 8. 风险与对策

| 风险 | 对策 |
|---|---|
| 指标越多，prompt 越长，LLM 注意力被稀释 | 分层投喂：A 级全给、B 级给结论不给原始序列、C 级只给一句趋势描述；硬上限字符数 |
| 宏观数据陈旧被误当实时 | 每个指标带 `as_of` + `stale`，过期 > 2 倍周期即在上下文标注「陈旧，仅供参考」 |
| 相关性冗余放大单一观点 | 规则层白名单：DXY/实际利率/金银比三者只取一主两辅 |
| LLM 编造数字 | 数字白名单校验，不在输入里的数字整段丢弃 |
| 单位混用 | `units.py` 集中定义，交易量入库前统一折算为克；单测覆盖三种手数 |
| 成交量跨日累加 | 入库前按 `trade_date` 比对，日切则归零并记一次 `session_reset` |
| 新增 4 个外部源 → 故障面扩大 | 全部走独立调度、独立表、失败不阻断主链路；日历 provider 的回退链模式复用 |

---

## 9. 待决项

1. **A 级阈值谁来定**？量比 1.5、OI 变化 3% 是行业惯例起点，但需要拿到 2-4 周真实数据后校准，否则一开始就会频繁误报。建议 P1 先只入库不判定，攒够数据再开阈值。
2. **`hold_advice` 与 `action` 冲突时前端怎么展示**？两条并列（规则动作 + LLM 研判）还是折叠展示？
3. **COT 周度数据的网络可用性**：本次探测通过，但 435KB 文本下载在弱网下可能超时，是否需要本地缓存最近一份快照兜底。

---

## 10. 实施记录

### P1 采集扩展（已完成，2026-12-03）

**改动清单**

| 文件 | 变更 |
|---|---|
| `providers/price/base.py` | `PriceQuote` 扩 8 个可选字段（bid/ask/open/high/low/prev_close/volume/open_interest）+ `source`；新增 `LAYOUTS` 三套前缀布局、`resolve_layout`、`parse_field`、`parse_positive`、`normalize_trade_time`；`PriceProvider.supports()` 默认 True；`spread_bp` 派生属性 |
| `providers/price/sina.py` | 改为按前缀布局解析全字段；价格 ≤0 视为无数据；`nf_` 的 HHMMSS 时间归一 |
| `providers/price/huilvbiao.py` | 同构升级；`supports()` 限定 `gds_`/`hf_`（无 `nf_` 系列） |
| `providers/price/manager.py` | 不支持该品种的源**跳过且不计失败**；成功时回填 `quote.source`；`_on_success` 仅在「真失败过」时才提升备源 |
| `providers/market/units.py` | 新增：品种口径表（价格单位、成交量单位、每单位克数）+ `volume_in_grams()` |
| `models/market.py` | 新增：`MarketTick`（与表同构的落库 DTO）+ `from_quote`/`from_mapping`/`as_row` |
| `mapper/price_mapper.py` | 新增 `market_ticks` 表与索引；`save_prices(items, ticks=None)` 同事务写快照；`get_latest_tick` / `count_market_ticks` / `prune_market_ticks` |
| `service/price_service.py` | 展示字典透传新字段（核心 5 键不变） |
| `service/monitor_service.py` | `_save_prices` 组装快照；日志清理定时器顺带裁剪过期快照 |

**实测冒烟（真实网络，2026-12-03 12:39）**

| 品种 | 价格 | 买/卖 | 高/低 | 昨收 | 成交量 | 持仓量 | 源 |
|---|---|---|---|---|---|---|---|
| gds_AUTD | 785.38 | 785.00/785.78 | 788.39/777.52 | 773.29 | 33,168 | — | huilvbiao |
| hf_XAU | 3663.11 | 3663.11/3663.46 | 3678.60/3637.66 | 3660.58 | — | — | huilvbiao |
| nf_AU0 | 787.50 | 787.48/787.52 | 790.82/779.48 | 0.00→None | 302,370 | 164,311 | sina |
| gds_AGTD | 10853.00 | 10850.00/10878.00 | 10910.00/10209.00 | 10248.00 | 381,286 | — | sina |

**P1 期间做的三个判断（都有代价，记下来避免以后被「优化」掉）**

1. **非正数折成 None 而不是 0**：`nf_` 昨收恒为 `0.000`、`hf_` 成交量恒为 `0`，都是「源不提供」的占位。原样入库会让涨跌幅除零、量比分母恒为 0。
2. **`supports()` 跳过不计失败**：`nf_AU0` 交给 huilvbiao 会解析出错误价格而非失败。但若把「跳过」算成「失败」，一次 `nf_` 查询就会把主源永久降级，之后连 `gds_` 都改走备源。
3. **快照与价格同事务、同时间戳**：量比、持仓变化都是「同一时点」的比值，跨事务写会出现价格是 12:00、成交量是 12:01 的错配。

**测试**：新增 `test/test_market_ticks.py`（13 项：布局位序、0/空串区分、nf_ 时间归一、价格 ≤0 拒绝、跳过不降级、单位不可互换、落库/读回/裁剪）；全量 510 项通过；`ruff` 与 `mypy` 对本次改动文件无告警。

**未做（按计划留给后续阶段）**：`nf_AU0` 尚未加入默认 `monitor_symbols`（改配置会影响现有触发阈值，留到 P4 指标层一起评估）；阈值判定未启用，只入库。

### P2 比价层（已完成，2026-12-03）

**最终品种清单**（这一版定稿，P3 只加宏观序列、不再动清单）

| 品种 | 角色 | 频率 | 去向 | 理由 |
|---|---|---|---|---|
| `gds_AUTD` | 监控主体 | 10s | `prices` + `market_ticks` | 现有建议链路的估值基准 |
| `hf_XAU` | 监控主体（外盘口径） | 10s | `prices` + `market_ticks` | 休市期折算口径、金银比分母之一 |
| `nf_AU0` | 持仓量来源 | 5min | 仅 `market_ticks` | **唯一能拿到持仓量与持仓变化的地方**；不进 `prices`，避免污染首页统计与回测口径 |
| `gds_AGTD` | 国内白银 | 5min | 仅 `market_ticks` | 内外白银比价、验证内盘资金 |
| `hf_XAG` | 伦敦银 | 5min | 仅 `market_ticks` | 金银比 |
| `hf_GC` | 纽约金 | 5min | 仅 `market_ticks` | 期现基差 GC−XAU |
| `DINIW` | 美元指数 | 5min | 仅 `market_ticks` | 金价第一负相关量 |
| `znb_VIX` | 恐慌指数 | 5min | 仅 `market_ticks` | 风险偏好 |
| `hf_CL` | 原油 | 5min | 仅 `market_ticks` | 油金比（通胀代理） |
| `hf_HG` | 美铜 | 5min | 仅 `market_ticks` | 铜金比（增长代理） |

为什么 `nf_AU0` 不进 `monitor_symbols`：它会多写一份 `prices` 行，而现有阈值（区间位置、
均线偏离）都是按单品种价格设计的，多品种会改变首页「总记录数」与日线聚合的口径。
持仓量是**背景指标**，5 分钟采样足够，没有理由挤进 10 秒主链路。

**改动清单**

| 文件 | 变更 |
|---|---|
| `providers/price/base.py` | `LAYOUTS` 增 `znb` 前缀；新增 `EXACT_LAYOUTS`（`DINIW` 专用）；`resolve_layout` 改为「精确 → 前缀 → 兜底」；`PriceProvider.fetch_many()` 默认实现 |
| `providers/price/sina.py` | `fetch_many`：逗号拼 list，**N 个品种 1 次请求** |
| `providers/price/huilvbiao.py` | `fetch_many`：端点固定 3 品种，一次请求；`supports` 改为**按实际服务的品种集合**声明 |
| `providers/price/manager.py` | `fetch_many`：本轮顺序固定、按品种回退、一轮最多切换一次数据源 |
| `mapper/market_mapper.py` | 新增：`market_context` 表（`timestamp` 主键，天然幂等）+ 读写/裁剪 |
| `service/market_context_service.py` | 新增：`CONTEXT_SYMBOLS`、`compute_context` 纯函数、`MarketContextService.refresh` |
| `service/price_service.py` | 改走 `fetch_many`；抽出 `_to_payload` |
| `service/monitor_service.py` | 5 分钟比价定时器；日级裁剪顺带清比价快照 |
| `config.py` / `test/conftest.py` | `MARKET_DB_FILE`（`data/market.db`） |

**实测冒烟（真实网络，2026-12-03 12:49，10 品种批量 1.80s）**

| 指标 | 实测值 |
|---|---|
| 金银比 | 80.30 |
| 内外价差 / 溢价率 | +1.34 元/g / +0.1711% |
| 期现基差 GC−XAU | +22.62 USD/oz |
| 沪金−T+D | +2.80 元/g |
| 美元指数 / VIX | 105.08 / 18.37 |
| 油金比 / 铜金比 | 23.78 / 0.1556 |
| 沪金持仓 / 成交 | 164,311 手 / 302,370 手 |
| T+D 成交量 | 33,282 kg |

落库校验：`market_context` 1 行、读回一致；`market_ticks` 8 行；
`prices` 中 `nf_AU0` 行数 **0**（比价品种不污染价格表）。

**P2 期间踩到并修掉的两个真问题**

1. **`DINIW`/`znb_VIX` 不能按 `hf_` 布局解析**：美元指数只有 11 个字段、时间打头、
   日期在末尾；VIX 是「名称打头 + 日期在时间之前」。首轮冒烟这两个指标直接判为
   「字段不足」而丢失 —— 而它们恰是比价层最常用的两个外部变量。
   校验方法：VIX 的 `18.37 − 19.25 = −0.88` 与源给出的涨跌额完全吻合，据此确认
   `[9]` 是昨收而不是开盘。
2. **huilvbiao 的能力声明不能按前缀**：它同属新浪格式，但端点**固定只返回 3 个品种**。
   按 `gds_`/`hf_` 前缀声明「支持」的后果是：一次比价采集里 6 个品种全部「失败」，
   失败计数瞬间到阈值，整条链路被切到备源 —— **一次比价采集把主源降级了**。
   改为按实际服务集合声明后，这些品种直接跳过、不计失败。

**测试**：新增 `test/test_market_context.py`（13 项：比价计算、缺项不补 0、
批量只发 1 次请求、按品种回退、幂等落库、裁剪）；`test_market_ticks.py` 增 3 项
（指数类布局、huilvbiao 能力声明）；全量 **525 项通过**。

### P3 宏观层（已完成，2026-12-03）

**序列清单（定稿）**

| 序列 | 中文名 | 单位 | 容忍陈旧 | 用途 |
|---|---|---|---|---|
| `shfe.au_oi_total` | 沪金全市场持仓 | 手 | 4 天 | 资金规模 |
| `shfe.au_oi_change` | 沪金持仓变化 | 手 | 4 天 | **增仓/减仓上涨的区分依据** |
| `shfe.au_volume` | 沪金成交量 | 手 | 4 天 | 量能验证 |
| `shfe.au_main_oi` | 沪金主力合约持仓 | 手 | 4 天 | 与 `nf_AU0` 交叉校验 |
| `fred.DFII10` | 10年期TIPS实际利率 | % | 4 天 | 持有黄金的机会成本 |
| `fred.T10YIE` | 10年期通胀预期 | % | 4 天 | 盈亏平衡通胀 |
| `fred.DGS10` | 10年期美债名义利率 | % | 4 天 | 仅作自洽校验，不进上下文 |
| `cot.gold_nc_net` | CFTC黄金非商业净多 | 手 | 10 天 | 拥挤度 |
| `cot.gold_open_interest` | CFTC黄金总持仓 | 手 | 10 天 | 分母 |
| `etf.iau_tonnes` | IAU隐含持仓 | 吨 | 3 天 | 机构资金流 |
| `etf.iau_aum_usd` | IAU总市值 | 美元 | 3 天 | 吨数的分子 |
| `etf.cn518880_turnover` | 518880成交额 | 元 | 3 天 | 国内 ETF 资金活跃度 |

**改动清单**

| 文件 | 变更 |
|---|---|
| `providers/market/shfe.py` | 新增：kx 日行情解析（成交量取品种汇总、持仓量逐合约求和） |
| `providers/market/fred.py` | 新增：CSV 直取（**不传 Chrome UA**、空值跳过） |
| `providers/market/cot.py` | 新增：COT 文本解析 + 算术自检（不通过就丢弃） |
| `providers/market/etf.py` | 新增：IAU 市值 → 隐含吨数、518880 成交额 |
| `mapper/market_mapper.py` | 新增 `market_daily` 表（`series` 点号命名空间）+ 读写 |
| `service/macro_service.py` | 新增：四源编排、按「库里最新一天」节流、`snapshot()` 带 stale 与自洽校验 |
| `service/monitor_service.py` | 1 小时宏观定时器 |
| `test/test_macro.py` | 新增 17 项 |

**实测冒烟（真实网络，2026-12-03 13:2x，全量刷新 2.95 秒）**

| 序列 | 值 | 日期 |
|---|---|---|
| 沪金全市场持仓 / 持仓变化 | 599,974 手 / **−24,904 手** | 12-02 |
| 沪金成交量 | 400,832 手 | 12-02 |
| 沪金主力合约持仓 | 299,987 手 | 12-02 |
| 实际利率 / 通胀预期 / 名义利率 | 2.88% / 2.16% / 5.06% | 12-01~02 |
| CFTC 非商业净多 | 157,349 手 | 11-24 |
| IAU 隐含持仓 | 459.62 吨 | 12-03 |
| 518880 成交额 | 29.90 亿元 | 12-03 |

自洽性校验：名义 5.06 − 通胀 2.16 = 2.90，与 TIPS 实际利率 2.88 相差 **0.02**，
三条序列口径一致。

**P3 期间发现并处理的问题**

1. **上期所逐合约 `VOLUME` 求和会翻倍**：9 个合约求和 732,808，而品种汇总
   `o_curproduct` 是 366,404，恰好一半 —— 合约明细是双边计数。成交量必须取汇总，
   持仓量必须逐合约求和（汇总里没有持仓量字段）。这类错误不会报错，只会让
   「放量」判断整体失真一倍。
2. **FRED 对 Chrome UA 限流**（P0 已发现，本次落实到代码）：`fred.py` 刻意不传
   headers，并写明原因，避免以后有人「顺手统一 UA」把它改回去。
3. **COT 位序必须算术自检**：`总多头 = 非商业 + 价差 + 商业`，不成立就丢弃整次结果。
   位序错一格不会抛异常，只会给出一个看起来合理的净持仓。
4. **IAU 而非 GLD**：新浪 `gb_gld` 的市值字段恒为 0，`gb_iau` 正常；
   东财接口走 http 时被本机代理拦截（实测失败），故国内 ETF 改用新浪 `sh518880`。

**测试**：`test/test_macro.py` 17 项（成交量口径、持仓求和、FRED 空值、COT 算术校验、
ETF 吨数、节流幂等、15:35 前目标日回退、非交易日跳过、陈旧标记、实际利率自洽、
序列正序与幂等）；全量 **542 项通过**。

### P4 指标层（已完成，2026-12-03）

**模块**

| 文件 | 职责 |
|---|---|
| `service/indicators/types.py` | `TickPoint` / `Bar` 值对象（不可变，无 IO） |
| `service/indicators/bars.py` | 快照 → K 线：OHLC 聚合、**成交量差分与日切** |
| `service/indicators/series.py` | `sma` / `ema` / `stdev` / `linear_slope` / `percentile_rank` / `change_pct` / `max_drawdown` |
| `service/indicators/volatility.py` | 真实波幅、ATR（Wilder）、ATR%、布林带 `%B` + 带宽 |
| `service/indicators/momentum.py` | RSI（Wilder）、MACD（柱体 + 斜率）、ROC |
| `service/indicators/volume.py` | 量比、OBV 及其斜率、持仓变化率、**四象限状态**、量价背离、日内振幅/跳空/涨跌幅/点差 |
| `service/indicators/structure.py` | 摆动高低点、趋势结构（HH/HL）、区间位置、**斜率兜底** |
| `service/indicators/compute.py` | 组装入口 `compute_all(ticks, interval)` |

**本层刻意不做的事**：不含任何阈值。「量比 1.8」是计算，「1.8 算放量」是判断。
把阈值写进计算层，校准数据一变就要改算法；分开之后只需调常数。

**三个必须处理的口径问题**

1. **成交量是当日累计值，必须差分**。直接比较两根 tick 的 `volume`，比值永远
   接近 1:1，「量比」这个指标会变成常数 1 而看不出任何异常。
2. **差分必须跨日归零**。隔夜累计值从头开始，`v_t − v_{t−1}` 会变成负数。
   检测 `trade_date` 变化时，把新会话第一个值直接当成本段增量。
   不变量（有测试保证）：同一交易日内各段增量之和 == 最后一条累计值。
3. **结构法在单边窗口会失效**。`trend_structure` 要求两个高点 + 两个低点，
   近乎单边的行情里一个摆动点都找不到 → 返回 None。此时用
   `slope_pct_per_bar`（每根线涨跌百分之几）兜底，它返回原始斜率、不做判定。

**真实数据验证（2026-12-03，开发库 3467 条 gds_AUTD 历史价格）**

| 粒度 | 根数 | ATR% | %B | RSI14 | MACD 柱 | 趋势 |
|---|---|---|---|---|---|---|
| 1 分钟 | 54 | 0.0400 | 0.4485 | 42.44 | +0.0804 | None（摆动点不足） |
| 5 分钟 | 12 | — | — | — | — | — |
| 1 小时 | 2 | — | — | — | — | — |

结论：**指标根数与数据密度必须匹配**。同一批数据在 1 分钟粒度能算出全部指标，
在 1 小时粒度只有 2 根线、全部返回 None（这是正确降级，不是 bug）。
生产环境 10 秒一条，5 分钟线一天 288 根，密度充足；历史库是稀疏采样，
所以回填时要按实际密度选粒度。

**老库升级验证**：在既有 6,684 行的 `prices.db` 上构造 `PriceMapper`，
`market_ticks` 自动建表、`prices` 行数保持 3,467 不变 —— 新增表不影响既有数据。

**测试**：`test/test_indicators.py` 47 项，全部对着**手算值**断言
（ATR = 11/3、布林标准差 = √33.25、OBV 序列 [0,20,−10,30]、四象限六种组合等）；
全量 **589 项通过**。

