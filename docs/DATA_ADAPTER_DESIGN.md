# MarketLab 免费来源候选适配设计（2026-10-23，未实现）

**目的：**复用现有 [数据访问门禁](<../marketlab/data_authorization.py>)、[数据合同](<../marketlab/contracts.py>)、[来源解析器](<../marketlab/source_resolver.py>)、[窗口检查](<../marketlab/window_guard.py>)及快照原件/SHA-256 格式。此文只设计离线解析与将来受权采集的接口；**不注册新来源、不发网络请求、不改授权文件、不启用回测或交易**。若数据类型、字段或时区不清楚，离线解析应拒绝而非猜测。

## 最小分层

1. **目录声明：**`source_id` 是调用的产品/端点，`upstream_provider` 是实际出数者；`lineage_evidence` 说明为何两端点可/不可算独立。源目录只描述资料与明确 `unprobed`/`unlicensed`，不因可免费访问就打 `LICENSED_RESEARCH`。现有解析器仍作为唯一来源决策入口。
2. **纯解析器（第一批仅离线合成响应）：**`parse(raw_bytes, declared_request) -> rows + metadata`；校验精确字段、型别、时间单位、分页/行数、价格/量的有限值与原件哈希，不打开路径、不访问网络、不接受 URL/可执行模型代码。用与目标格式相同的**本地虚构响应**测试无网络、坏行/截断/时区/重复处理。合成测试标 `SYNTHETIC_ONLY`，不能伪称 provider 实测。
3. **采集器（本轮不实现）：**在建立目录/连接前验证具体服务条款和本机授权；按 provider/symbol/window/purpose 固定请求，限定单次调用/响应大小/超时与预算；不自动 fallback，不绕过 403/限速/登录/验证码。仅用新目录保留原始响应、请求参数（密钥脱敏）、检索时间、条款版本/授权哈希及原始/标准化 SHA-256；失败可记录状态，但不能将空答当作上市前缺口。
4. **消费层：**在 `read_consent`、`check_data_access`、快照逐字节复核、日历/独立性/企业行动检查后，才允许相应本地读取；现有真实历史回放必须额外过价格绩效与研究阶段门禁。未来模拟/实盘必须使用另一套独立批准，不能复用源适配器许可作为交易许可。

## 规范化行与清单建议（不是现有 Python API）

| 字段 | 含义与拒绝条件 |
|---|---|
| `source_id`, `upstream_provider`, `source_version`, `endpoint_version` | 分离工具、端点及真实出数方；上游未知时标未知，不声明独立。 |
| `instrument_id`, `symbol`, `exchange`, `market`, `asset_class`, `instrument_type` | 原码与标准码并存；跨交易所同名不得合并；BTC 现货、A 股、ETF、指数、期货主力/单合约各自类型。 |
| `timeframe`, `currency`, `timezone`, `calendar_id` | 保留原粒度、报价币/成交量单位及 IANA 时区；不从 UTC 日线虚构沪深交易日。 |
| `open_time`, `close_time`, `interval_semantics` | ISO-8601 含时区，明确 `[open,close)` 或官方语义；日线若仅给交易日期，保留日期并标收盘/发布时间 `unknown`，不能推断当时可见。 |
| `open`, `high`, `low`, `close`, `volume`, `volume_unit`, `turnover` | 严格正价/非负量和 OHLC 区间；交易量的股/手/币、笔数必须声明，不能混算。缺字段用缺失记录，不填零。 |
| `adjustment`, `corporate_action`, `settlement_price`, `price_scale` | 未复权/前复权/后复权/未明；公司行动单独有类型、公告时刻、生效时刻和来源；未知实际参考价绝不按模拟公式补值。 |
| `event_time`, `availability_time`, `retrieval_time`, `revision_time` | 交易发生、服务首次可供使用、系统实际取得、后续修订分开；`availability_time=unknown` 时该行不能用于声称无前瞻历史信号。全用明确时区，不能把交易日日期等同于可用时刻。 |
| `source_checksum`, `normalized_checksum`, `license_status`, `permission_reference` | 原件和派生字节 SHA-256、许可/来源文件版本及使用用途；`license_status` 必须是显式证据状态，不从 HTTP 200 推导。 |

标准化字段**不强塞现有 `date/open/high/low/close/volume` 六列**；老 ETF 和新的分钟/crypto/bar/宏观类型通过显式有版本的映射过渡。特别是 [现有类型推断](<../marketlab/contracts.py>)会把非沪深股票默认归入 `EQUITY_OHLCV`，不能拿来替 Binance、KRX、J-Quants 自动分类；需获准且证明需求后才增加类型与适配器注册。宏观 observation/release/revision 应另立语义，不能降格成可交易 OHLC。

## 来源特定风险（只设计，不探测）

- **Binance Vision：**现货/期货与 API/归档分清；确认是 kline、trade 还是 aggTrade，UTC 开盘毫秒/微秒版本、时区、quote/base 单位、合约/退市、月/日文件及官方 CHECKSUM。只在条款允许本地归档与研究、用户确定要技术验证加密资产时才考虑新增 `CRYPTO_SPOT_OHLCV`；这不实现或批准加密交易。
- **KRX / J-Quants：**认证凭据、按账号产品权限/发布日期、韩国/日本节假日、分红/拆分与官方调整口径、首末覆盖需以产品实际返回和条款核验；不可把 API 目录覆盖说成所有 ETF 或全部 2010 年起记录。
- **Tushare / FDR / AKShare：**区分 SDK 代码许可证和实际市场数据权利，逐端点记录真实上游；A 股未复权日线需要点时上市/停牌/企业行动，ETF 需求不能直接用 A 股日线替代；遇同源转发不当独立交叉验证。
- **SEC / FRED：**申报或宏观观察值不是股票 OHLC；取公告发布/修订 vintage 与检索时间，按系列/附件条款检查权利。[当前 FRED API 条款](https://fred.stlouisfed.org/legal/#api)禁止缓存/存储/归档 API 内容，**现有原始响应归档实现不得按此通用存储设计启用**；除非服务方另行书面授权，否则不把 FRED 纳入本设计的采集器。

## 离线合成验收例

给定明确声明的虚构分钟响应两条：一条 UTC 时间 `[00:00,00:01)` 且 OHLC 匹配，另一条同 `open_time` 或高低范围矛盾。解析器须保留原始版本与哈希、拒绝重复/乱序/无时区/整数毫秒当秒/缺量单位；不得产生市场网络请求。许可为 `pending` 时，即便解析器单测通过也**不得运行采集器或开放真实快照读**。超出这一个接口目的的通用框架、批量拉取器和策略链接均延期。
