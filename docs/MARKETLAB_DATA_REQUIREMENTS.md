# MarketLab 数据需求与缺口（2026-10-23，只读审计）

**范围：**依据代码、配置和既有报告盘点；只列举已存在的快照路径，没有打开受授权保护的真实行情负载、重扫 `data/` 或调用网络行情接口。既有报告的行数/覆盖是历史记录，**不是本轮重新核验**。免费访问、项目研究授权、数据权利和交易权限是四个不同的问题。

## 现有目标与实际能力

| 研究对象 | 目标数据与时间语义 | 当前能力/缺口 |
|---|---|---|
| 工程 ETF 教学基线 | 沪深 510300/510500，2018–2025 未复权日线；收盘信号、下一开盘，企业行动、交易日历和历史参考价须有来源 | [基线配置](<../config/backtest_baseline.json>)为 20/10 教学规则；[研究授权](<../config/research_authorization.json>)只覆盖构建、历史回测和复盘，且优化/模拟/实盘为 false。仓库含腾讯、BaoStock 和新浪等历史目录，但全局[数据同意](<../config/data_access_consent.json>)仍 `pending`，不能据此读取或运行真实行情；510500 拆分价格尺度、授权第二源及完整交易日历仍有缺口。 |
| 原系统一：期货趋势 | 原始需求约 40 种商品期货、20 年以上逐合约/展期/OI、夜盘与结算、交易所日历和点时可得性 | 已有中金所/上期所/郑商所逐日文件适配及局部归档，不能推出满足长期全品种覆盖；原策略规则尚未冻结。加密货币分钟线不是期货长期历史的替代。见[验收差距](<PRODUCTION_ACCEPTANCE_GAPS.md>)。 |
| 原系统二：跨资产宏观 | 发布时刻、观察期、修订 vintage、共识预期、政策利率/期权隐含与独立来源 | 已有[FRED 采集器](<../marketlab/fred_source.py>)和 World Bank 路径；但当前[FRED API 条款](https://fred.stlouisfed.org/legal/#api)禁止通过 API 归档/缓存，现有原始响应留存路径**不应运行，待书面澄清**。注册密钥、单条序列许可、修订链及多数需求仍缺；年末观察日期不得冒充发布日期。 |
| 纯合成机制 | 虚构 24 会话 OHLC 和账户事件，无网络/绩效 | [夹具审查](<SYNTHETIC_FIXTURE_AUDIT_20261023.md>)覆盖有限未来扰动、跳空、延迟和拒绝/取消；它既不授予真实数据权利，也不验证策略盈利。 |

## 已有实现，避免重复建造

- [数据合同](<../marketlab/contracts.py>)已区分经济类型与生命周期（`DISCOVERED → FETCHED → QUALITY_CHECKED → LICENSED_RESEARCH → CROSS_VERIFIED → PERFORMANCE_ELIGIBLE`）；现有类型包括 ETF/A 股/指数/期货/宏观/企业行动，但**没有加密货币 K 线、逐笔或通用分钟线的已批准类型**。`dataset_type_for` 按符号前缀和复权方式推断，不能把 BTCUSDT 或韩国/日本代码塞进沪深 ETF 命名空间。
- [数据访问门禁](<../marketlab/data_authorization.py>)要求明确 provider、symbols、日期范围、本地原始存储/衍生历史使用、禁止再分发、目的、未来留存截止；`external_model_processing` 须与 `isolated_x1_review` 一致。源可下载和价格可用于绩效仍须分别判断；JSON `granted` 是本机操作者声明，不是许可证核验。不能以本轮调查修改任何现有同意记录。
- [快照加载器](<../marketlab/data.py>)会先读同意并匹配范围，再读归档价格及逐个原件 SHA-256；[覆盖扫描](<../marketlab/coverage.py>)则会直接读 `bars.json`，**本轮不得用它扫描受保护归档**。[来源解析器](<../marketlab/source_resolver.py>)按现有证据列候选和上游血缘，不是失败后换免费端点的抓取回退链；当前仅注册腾讯/新浪/东财/AKShare ETF/交易所日统计/FRED/World Bank/本地归档等，没有 Binance、KRX、J-Quants、Tushare 或 CoinGecko 接口。
- 现有离线解析例子：[AKShare 原始字节解析](<../marketlab/akshare_source.py>)与[FRED 观测解析](<../marketlab/fred_source.py>)；代码库另有 BaoStock、交易所逐日、企业行动、窗口覆盖/日历和许可限制。无需再建第二个通用抓取框架。
- 仅从目录名称盘点到 `data/tencent`、`data/sina`、`data/archive_benchmark`、`data/exchange`、`data/actions` 等归档；[既有缺口报告](<DATA_GAPS_AND_BREAKPOINTS.md>)记载腾讯 ETF 各 1,942 根及四个 benchmark 快照。**本轮未核读内容、未赋予新使用权限。**

## 缺口与验收门槛

1. **权利与用途：**每个真实来源分别记录原始服务方、条款版本、书面/官方许可、允许自动访问、缓存/长期存储、衍生研究、绩效、再分发、外部模型处理和商业场景；未明示的一律 `待核实`，不是自动 `允许`。
2. **统一语义：**同一交易时点区分交易事件、公开发布/修订、系统检索；记录市场时区、K 线开闭区间、成交量单位、计价货币、价格尺度/企业行动、instrument ID 与上市/退市点时状态。不同市场交易日历、加密货币 UTC 全天市场不可直接共用沪深日会话。
3. **质量与可重复：**固定请求参数、数据集版本、原始字节/哈希、首末日期、返回条数及分页；按官方日历/上市日区分缺失、停牌、假日、截断、无权限；第二源须验证真实上游独立性，不因换 SDK 就认定独立。见[数据质量清单](<DATA_QUALITY_CHECKLIST.md>)。
4. **研究/交易分层：**历史验证须另有精确数据范围与用途授权；参数搜索、模拟委托、实盘各自独立批准。现有账户和合成测试不能替代券商结算、成交质量或交易权限。

**当前结论：**没有一个本轮新调查的数据源获 MarketLab 实际生产下载/本地留存/绩效许可；下一步仍是文件级许可及项目适配审查，而不是开通真实数据抓取。各候选证据和阻断详见[免费来源审计](<FREE_DATA_SOURCE_AUDIT.md>)。
