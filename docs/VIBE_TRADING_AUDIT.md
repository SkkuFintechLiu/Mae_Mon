# Vibe-Trading 源码审计与可迁移数据机制

审计对象：[HKUDS/Vibe-Trading](https://github.com/HKUDS/Vibe-Trading)，克隆到 `/tmp/vibe-research`（只读研究副本）。

- **Git 提交 SHA：`097b29feab9793e3c302e1a7a4f3c0dac6344904`**（2026-10-19 18:38:14 +0800，提交说明 `docs(portfolio): explain snapshot invalidation after symbol normalization`）
- 许可证：MIT（`LICENSE`，Copyright (c) 2026 Vibe-Trading Contributors），只覆盖代码，不覆盖其访问的第三方行情
- 包元数据：`pyproject.toml` name `vibe-trading-ai` 0.1.16，`requires-python >=3.11`，依赖 langchain / langgraph / httpx / pyyaml 等

## 一、实际检查范围（不声称全面学习）

| 范围 | 实际情况 |
|---|---|
| `agent/src/skills/data-routing/SKILL.md` | 175 行，逐条读完；含 Source Overview、Capability→Tool、Ban-Risk、Data Verification Discipline |
| `agent/src/backtest/loaders/` | **该路径不存在**。真实位置 `agent/backtest/loaders/`，48 个文件 15,409 行；逐字读完 `registry.py`、`base.py`、`_http.py`、`additive_conversion.py`，抽样读 `tencent_loader.py`、`eastmoney_loader.py`、`sina_loader.py`、`baostock_loader.py`、`stooq_loader.py`、`gildata_loader.py`、`local_loader.py` |
| `agent/src/skills/` | 90 个 skill 目录，只读 `data-routing` 一个，其余按目录名登记未展开 |
| `agent/src/tools/` | 约 90 个模块；读 `market_data_tool.py`(245 行)、`fred_macro_tool.py`、`stock_news_tool.py` |
| `agent/src/market_data.py` | 579 行，读完 |
| `agent/backtest/loader_health.py`、`agent/tests/loader_contract.py` | 读完 |
| `agent/src/swarm/` | 读 `grounding.py` 与 preset 结构；30 个 YAML 未逐个展开 |
| `agent/backtest/runner.py` | 只读了 `mixed_caliber_warning` 调用点，未通读 |

未检查：策略、组合、优化、实盘相关模块一律未读——本轮不在范围内。

## 二、架构与调用流程（实际实现，非 README）

```
Agent 工具层  agent/src/tools/market_data_tool.py  (name="get_market_data")
   │  args: codes / start_date / end_date / source(enum=VALID_SOURCES, 默认 "auto") / interval / max_rows
   ▼
取数入口      agent/src/market_data.py::fetch_market_data   (579 行)
   │  max_fallback_attempts=5，逐 symbol 独立回退
   ▼
解析来源      agent/backtest/loaders/registry.py
   │  resolve_loader(market) → get_loader_cls_with_fallback(source)
   │  FALLBACK_CHAINS：a_share = tencent→eastmoney→baostock→akshare→tushare→gildata→local
   │  _NO_NETWORK_FALLBACK_SOURCES：local/tickerall/fmp/nobitex/wallex 拒绝静默降级到网络
   ▼
适配器        @register 自注册的 DataLoaderProtocol 实现
   │  name / markets / requires_auth / is_available() / fetch()
   │  可选 volume_units: {market: "lots" | "shares"}
   │  统一走 _http.throttled_get（按 host 最小间隔 + jitter + Session）
   ▼
元数据       每条 symbol 的 _provenance：
   │  source / requested_source / detected_source / fallback_used /
   │  currency_conversion / volume_unit / adjustment(frame_caliber) / quote_currency
   ▼
质量通道     agent/backtest/loader_health.py（每周）
   │  子进程隔离 + 独立 HOME + VIBE_TRADING_DATA_CACHE=0 + PYTHONNOUSERSITE=1
   │  check_frame：schema / index_order / numeric / nonfinite / ohlc_order / future_bar / 过期
   │  状态：healthy / invalid / stale / missing_dependency / unavailable / unreachable / error
   │  requires_auth 的源返回 not_public_canary，不拿操作者 key 去打真实接口
   ▼
存档         cached_loader_cache：~/.vibe-trading/cache/loaders
              key = sha256(source, symbol, timeframe, start, end, fields)
              loader_cache_range_is_final(end) 只缓存 end 早于今天的区间（不固化未定 bar）
```

值得注意的两个诚实点：`data-routing` 的源表有测试（`agent/tests/test_data_routing_sources_subset.py`）断言它是 `VALID_SOURCES` 的子集——文档不能出现代码没注册的源；`loader_contract.py` 让每个适配器共用同一套结构断言，与健康通道用同一套词汇。

## 三、逐源登记（真实实现，非宣传）

| 源 | 真实文件 | 端点 / SDK | 参数要点 | 凭证 | 实际上游 | 可返回字段 | 覆盖 | 访问限制 | 本地保存/研究许可 | 回退行为 |
|---|---|---|---|---|---|---|---|---|---|---|
| Tencent | `tencent_loader.py` | `https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=…` | `_PAGE_SIZE=500`，`_MAX_PAGES=12`，向后分页；行 36-46 注释记 2026-09-11 实测单次最多 500 根且返回窗口末尾 | 无 | 腾讯财经（免费网页转发族） | 日期/开/收/高/低/量 + 复权形态 | 未声明 | 无正式 SLA；注释自述可能被限流 | 仓库无许可说明；`PRICE_CALIBER_BY_SOURCE[tencent]="split_dividend"`（除 hk_equity 为 raw） | 失败进 FALLBACK_CHAINS |
| Eastmoney | `eastmoney_loader.py` + `eastmoney_client.py` | `https://push2his.eastmoney.com/api/qt/stock/kline/get` | `fqt=1`（前复权） | 无 | 东方财富 | K 线全字段 | 未声明 | 按 IP 限流 | 无；caliber=split_dividend_additive | 同上 |
| Sina | `sina_loader.py` | `https://stock.finance.sina.com.cn/usstock/api/jsonp_v2.php/...` | JSONP | 无 | 新浪（免费网页转发族） | OHLCV | 未声明 | 按 IP 限流 | 无 | 同上 |
| BaoStock | `baostock_loader.py` | 自有 TCP 协议，非 HTTP | 0.9.3 无超时会占满 CPU，`_READ_TIMEOUT_ENV` 守护默认 30s | 无 | 证券宝（第三方镜像） | OHLCV | 未声明 | 协议稳定性无保证 | 无 | 同上 |
| AKShare | `akshare_loader.py` | 内部转调东方财富 push2his | 同 Eastmoney | 无 | **东方财富**（AKShare 只是包装） | OHLCV | 未声明 | 同 Eastmoney | MIT 只覆盖代码 | 同上 |
| Tushare | （VALID_SOURCES 内，loader 需 `TUSHARE_TOKEN`） | `pro.stk_mins` 等 | 分钟数据需积分 ≥2000，`_RATE_LIMIT_MARKERS` 识别限流 | Token | Tushare | 多市场 | 未声明 | 积分限制 | 无 | 同上 |
| Yahoo | `yahoo` loader | `https://query1.finance.yahoo.com/v8/finance/chart` | — | 无 | Yahoo | OHLCV | 未声明 | 按 IP 限流 | 无 | us_equity 链首位 |
| Stooq | `stooq_loader.py` | `https://stooq.com/q/d/l/` | CSV | 无 | Stooq | OHLCV | 未声明 | 无 | 无 | us_equity 链第 2 |
| FRED | `agent/src/tools/fred_macro_tool.py` | `https://api.stlouisfed.org/fred/series/observations` | — | **`FRED_API_KEY`，缺失时工具整体不注册** | FRED | 观测值 | 全历史 | key 必填 | 无 | 无回退 |
| Gildata | `gildata_loader.py` | MCP JSON-RPC `POST https://api.gildata.com/mcp-servers/aidata-assistant-srv-rawapi?format=json` | Bearer `GILDATA_TOKEN`；`restorationStatus=1` 前复权；`turnovervolume` 万股→股；HK/index 用聚源内码；**US 故意不提供** | Token（付费） | 聚源 | 多市场行情+资金流 | 未声明 | 付费 | 无 | 无 |
| 本地 | `local_loader.py` | 本地 CSV/Parquet | — | 无 | 操作者自己 | 同列结构 | 取决于文件 | 无 | 由操作者负责 | **拒绝静默降级到网络** |

`PRICE_CALIBER_BY_SOURCE`（registry.py:273-303）把复权口径写成"加性 / 乘性"两类，`additive_conversion.py` 把腾讯/东财/AKShare 的 qfq 加性序列折算成乘性——注释给出真实量级：600519.SH 2019 买入持有，加性 +184.07% vs 乘性 +100.43%。这个坑对本项目同样成立，而 `_NA_CALIBER_MARKETS` 把 futures/macro 排除在外，说明作者知道复权口径不是普适概念。

## 四、MarketLab × Vibe-Trading 对照

| 能力 | Vibe-Trading | MarketLab 现状 | 结论 |
|---|---|---|---|
| 来源注册 | `@register` + `LOADER_REGISTRY` + `VALID_SOURCES` | 各模块各自 `download()`；`cli.fetch --source` 硬编码分支 | **复用设计**：新增注册表式 `source_resolver.discover()` |
| 失败回退 | 按市场固定 FALLBACK_CHAINS + 逐 symbol 回退 | 无自动回退（有意） | **不引入**：回退顺序不能表达"这一源是否有权用于绩效" |
| 行数/分页 | `_PAGE_SIZE`/`_MAX_PAGES` 向后分页 | 按年请求，**跨年窗口静默截断**（实测） | **改写并加保险**：`window_guard.require_within_cap` |
| 空窗口 | 未见专门处理 | 无专门处理 | **必须引入**：`window_guard.require_rows` |
| 元数据 | `_provenance`（source/fallback/volume_unit/adjustment） | manifest + sha256 + consent 副本（更强） | **保留 MarketLab 的**，只借鉴字段命名 |
| 成交量单位 | `volume_units` 声明 + `_provenance.volume_unit` | `volume_units.normalise()` 派生文件，原件不改 | **保留 MarketLab 的**（可逆） |
| 复权口径 | 加性/乘性表 + 折算器 | ETF 走不复权（"none"），qfq 单独类型且禁绩效 | **保留 MarketLab 的**；`additive_conversion` 作为"为什么不能混用"的证据引用 |
| 缓存 | `~/.vibe-trading/cache/loaders`，只缓存已定区间 | 无缓存，快照即档案 | **不引入**：本项目要的是可复现档案，不是加速缓存 |
| 健康检查 | 每周 canary + 子进程隔离 + 7 状态 | 无定期健康检查（有 `coverage` 事后复核） | **P1 参考**：状态词汇与 `requires_auth→not_public_canary` 的做法值得照搬 |
| 契约测试 | `loader_contract.py` 全 loader 共用断言 | 每个源各自测试 | **P1 参考** |
| 文档/代码一致性 | `test_data_routing_sources_subset.py` 断言文档源 ⊆ 注册表 | 无 | **P1 值得照搬** |
| 许可证校验 | 无（明确不处理） | consent 闸门 + 生命周期四态 | **保留 MarketLab 的**，这是本项目唯一不能省的部分 |
| 上游独立性 | `Data Verification Discipline` 只要求"≥2 独立源"，无来源族概念 | 逐适配器记录 `adapter/endpoint/upstream_provider` 与 `independence_status`，从不把"未证实独立"写成"已证实同源" | **保留 MarketLab 的**，见 `source_resolver.lineage()`（2026-10-20 修订：不再用单一来源族标签，改为逐适配器血缘） |
| Agent 编排 | 30 个 Swarm preset，同模型 + 不同 tools 白名单 + system_prompt | A0–A11 + X1 staged review | **不引入**：preset 不是认知隔离，不能替换现有编排 |

## 五、值得复用 / 需要改写 / 不应引入

**值得复用（已在本次实现）**
1. 适配器注册表 + 能力声明（dataset_type / market / credential）→ `source_resolver.ADAPTERS`
2. 一致性测试思路：注册表里的源必须与文档一致
3. 健康通道的状态词汇（healthy / stale / missing_dependency / unreachable / error）

**需要改写后才能用**
1. 失败回退 → 改为**证据排序**：先问"这个源在本地是否已通过质量与授权"，再决定可读性；回退不等于合并
2. `_provenance` → 已经在 MarketLab 的 manifest 里，不要重复造
3. 源族概念 → 改为**逐适配器血缘记录** `source_resolver.lineage()`：AKShare 是接口集合不是供应商，`fund_etf_hist_em` 记东财上游且独立未证实，`fund_etf_hist_sina` 单独记新浪上游；没有证据证明独立即不通过独立性验收，但也不据此宣称已证明同源

**不应引入**
1. `FALLBACK_CHAINS` 的自动切换（会制造"看起来有第二源"的假象）
2. loader 缓存（本项目的档案必须可复现，不接受缓存命中）3. 加性→乘性折算（本项目 ETF 走不复权；个股 qfq 数据直接标为不可绩效）
4. Swarm preset（换提示词的"多智能体"不是隔离）
5. 任何回测 / 策略生成 / 参数优化模块

## 六、探针结果（本机实测，2026-10-20）

### 6.1 510300 / 510500 历史 OHLCV

| 项目 | 实测结果 |
|---|---|
| Tencent 单次响应上限 | **本次观察为 640 根**（Vibe-Trading 注释写 500）。这是观察值，不是永久规则，代码里不作为常量判断依据 |
| 跨年窗口 | **静默截断**：2015-01-01..2016-12-31 返回 488 根；2024-01-01..2025-12-31 返回 485 根；2020-01-01..2021-06-30 返回 361 根。**485/488 都没触到 640**，所以只用"是否达到上限"判断会漏 |
| 分段交叉核对（2026-10-20 实测） | 2015-01-01..2025-12-31：单次 640 根自 2023-05-17，分段（逐年 11 次）2674 根，`only_in_segments=2034`；2018-2025 单次 640 vs 分段 1942（缺 1302）；2022-2025 单次 640 vs 分段 969（缺 329）；2020-01-01..2021-06-30 单次 361 = 分段 361，逐日一致 |
| 窗口校验（`window_guard`） | 逐项比对返回首末日期与请求窗口/上市日、工作日差集、分段与整段交叉核对；空列表区分"早于上市日"与"无法区分"（停牌/空窗/无权限） |
| 单年窗口 | 完整（2018 年 243 根、2019 年 244 根） |
| 空窗口 | 起点之前的年份返回 HTTP 200 + `code:0` + `day: []`，**不是网络失败** |
| sh510300 历史起点 | **2012-05-28** |
| sh510500 历史起点 | **2013-03-15** |
| ETF 前复权 | 请求带 `,qfq` 只返回 `day`，**ETF 无前复权序列** |
| 成交额 | Tencent 日线返回里**没有成交额字段**（只有成交量） |

结论：现有 `data/tencent/*/2018-2025` 快照（按年请求）本身没有截断，但任何"一次调用取多年"的新适配器都必须分页并加 `window_guard` 拦截；510300/510500 的**成交额**目前仍无来源。

### 6.2 上期所 2019–2025 逐合约

`https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{yyyymmdd}.dat`：2019-01-02（204 行）、2025-06-30、2025-12-31、2026-01-05 均返回 200 且可解析。2019 年文件同样**没有 `PRODUCTCLASS` 字段**，与 2018 年一致，说明现有解析器（已去掉该字段依赖）可以处理 2019–2025。

大商所 `dce.com.cn` 返回 412，未绕过；郑商所与中金所历史路径可用（各测 1 日，均 200）。

### 6.3 A 股交易日历 / 停复牌 / 公司行动

| 目标 | 结果 |
|---|---|
| `query.sse.com.cn` 公告接口 `queryCompanyBulletinNew.do` | 对 600519 与 510300 都返回 `total: 0`；带全量 pagination 参数、换 Referer 均无数据 → **端点已失效或改版，未获得公告数据** |
| `np-anotice-stock.eastmoney.com/api/security/ann` | 600519 返回 5 条正常；**510300/510050/159915/588000 全部 0 条** → 该接口不覆盖 ETF 公告 |
| `query.sse.com.cn` ETF 列表 | 200，但只有当日代码/名称/成交额，**无历史、无日历** |
| 深交所接口 | Connection reset |
| 交易日历 | 无可用官方 JSON 接口；现有 2018 年缺口只能"用节假日推断"，2018-10-24 仍无法解释 |

公司行动方面，**发行人公告仍只能靠人工从交易所网站下载 PDF**（即此前已归档的 10 份），接口化未成功，这一点没有进展。

### 6.4 WRDS

`wrds`/`psycopg2` 已安装，`wrds-www` 与 `wrds-pgdata` 443 可达，`~/.pgpass` 已有条目（0600）。但 `wrds.Connection(wrds_username="skku_liu", verbose=False)` 每次都落到 `wrds/sql.py:216` 的交互式 `getpass`，非交互环境抛 `EOFError`。**结论：`~/.pgpass` 里的密码与该用户名不匹配，或密码已变更**。这需要在操作者终端手工登录一次，本轮未获得任何 WRDS 数据。

### 6.5 FRED vintage

`MARKETLAB_FRED_API_KEY`（配置清单里那个）实测长度为 **29**，请求返回：

```
HTTP 400 {"error_code":400,"error_message":"Bad Request.  The value for variable api_key is not a 32 character alpha-numeric lower-case string."}
```

即该值是占位符，不是有效 key。FRED vintage 采集代码已就绪（`output_type=1`、可指定 `realtime_start/end`、`"."` 保留为 `null`、key 不入 manifest 且有测试断言），**只差一个 32 位小写字母数字的真实 key**。

### 6.6 A 股公告与产业链

公告接口全部失败（见 6.3）；产业链、库存、仓单数据未找到公开且可授权的入口，本轮未采集。

## 七、本轮最小代码改动

| 文件 | 改动 | 理由 |
|---|---|---|
| `marketlab/source_resolver.py` | `lineage()`、`ESTABLISHED_SAME_LINEAGE`、`ADAPTERS`、`discover()`、`resolve()` | 用证据排序替代回退链；逐适配器记录上游与独立性状态，`independence_verdict` 在无已证实独立源时直接给出"no verified independent sources" |
| `marketlab/window_guard.py`（新增 30 行） | `EmptyWindow`、`TruncatedWindow`、`require_rows()`、`require_within_cap()` | 空窗口和触顶截断必须失败，不能当成完整历史 |
| `marketlab/source_probe.py`（新增 70 行） | `_day_count()`、`tencent_first_year()`、`probe_tencent()` | 问供应商"历史真正从哪年开始"，而不是相信 `code:0` |
| `tests/test_source_resolver.py`（新增 12 项） | 覆盖族判定、缺凭证拒绝、未授权拒绝、覆盖窗口判定、空/截断守卫 | 新增非平凡逻辑必须带测试 |

未改动：`contracts.py`、`coverage.py`、`data_v2.py`、所有 consent 闸门、默认 `config/data_access_consent.json`（仍为 `pending`）。未新增任何数据文件。

测试：**全套 216 项通过**（原 204 项 + 12 项），`pyflakes marketlab/ tests/` 干净。

## 八、仍未解决的缺口

1. **没有任何真正独立的第二价格源**。腾讯/新浪/东财/AKShare 同属一个免费网页转发族，实测 831 个共同交易日 OHLC 完全一致。
2. **ETF 成交额缺失**：Tencent 日线不含成交额，新浪与腾讯同源；510300/510500 的成交额至今无来源。
3. **书面许可全部缺失**：所有 consent 都是操作者断言，明确写着"无书面许可、禁止再分发"。
4. **公司行动未接口化**：交易所公告接口实测失效或不覆盖 ETF，发行人公告仍需人工下载。
5. **交易日历无官方来源**：2018-10-24 这类缺口无法解释，不能用于连续序列。
6. **FRED 缺有效 key**；**WRDS 缺匹配凭据**。
7. 上期所 2019–2025 仅验证了端点可用，**未实际批量抓取**（28 MB/年的量级需要先确认授权与保留期限）。

## 九、后续可执行任务

| 优先级 | 任务 | 前置 |
|---|---|---|
| P0 | 用 `exchange_days.walk` 抓取上期所 2019–2025 全年逐合约，按年落盘并进 coverage | 确认 consent 覆盖到 2025 并在 `retention_until` 内 |
| P0 | 给 `source_resolver.resolve()` 接上 CLI（`sources --symbol --dataset-type --window`），输出可复现 JSON | 无 |
| P1 | 把健康检查的 7 个状态词汇引入 `coverage`，定期 canary | 无 |
| P1 | 照 Vibe-Trading 的做法加"文档源 ⊆ 注册表"的一致性测试 | 无 |
| P1 | 找 ETF 成交额来源（交易所官方日行情或签约数据商） | 授权 |
| P2 | 若获得 WRDS 凭据再取宏观不确定性与外汇序列 | 操作者手工登录修 `.pgpass` |
| P2 | 若获得 32 位 FRED key，跑 vintage 采集 | 操作者自建 key |
