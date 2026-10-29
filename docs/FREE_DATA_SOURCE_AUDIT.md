# MarketLab 免费数据源可行性与许可审计

**基准日：2026-10-23（Asia/Seoul）。** 只读核对公开的官方产品说明与条款、现有仓库配置/代码；**没有**注册账户、调用市场数据 API、下载行情、打开受许可保护的历史快照、发模型真实数据或运行回测。公开网页文档和 SDK 源码能证实“接口声称有什么”，不能证明本账号权限、历史数据实际完整度或在本项目的法律许可。法律解释请由有权主体/服务方最终确认。

## 先给结论

1. **本轮可直接接入并留存真实行情的新增源：0。** [全局同意](<../config/data_access_consent.json>)仍 `pending`；[研究授权](<../config/research_authorization.json>)不含优化、模拟/实盘。任何单一免费服务都不能自动覆盖工程 ETF、原系统一期货和原系统二宏观的共同需求。
2. **Binance Vision 是有条件的纯技术候选，不是默认首个真实数据接入。** 官方[数据条款 v1.0，2026-08-26](https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md) §3–4 明定 CC BY-NC-SA 4.0、仅非商业学术/教育/纯个人**非生产**历史回测等，商业利用需单独书面企业许可，衍生指标也受条款约束；§4.2 禁止用数据做实时自营交易执行/有偿信号。这与用户强调的将来真实交易能力分离，且加密货币不等于现有中国 ETF/期货策略资产。本站[归档说明](https://github.com/binance/binance-public-data/blob/master/README.md)有公开 ZIP/CHECKSUM、日/月归档与 K 线/逐笔/聚合交易格式，不等于 MarketLab 已获研究范围批准。
3. **FRED 是当前最强的反例：免费 API 并不等于可做本地归档。** 当前[完整 FRED 服务及 API 条款](https://fred.stlouisfed.org/legal/#api) 的 API 禁令 (l) 明确禁止借 API 存储、缓存或归档 FRED 内容；总则/API 禁令又限制利用内容开发或训练任何 AI/ML 系统，第三方版权所有序列须另取授权。因此现有[存储原始响应的 FRED 采集器](<../marketlab/fred_source.py>)与这些条款存在**明显冲突风险**；即使有人递交本机 `granted` 同意，也不得在未取得服务方明确书面许可及法律复核之前运行其归档路径。本轮未调用它、未改旧档案。
4. **KRX/Tushare/日本等有产品级与个人/非商业条件。** 目录、免费积分或 SDK 许可证都不能作为商业使用、长期再分发、外部模型处理或 MarketLab 现有沪深 ETF 数据权利的证明。

## 来源许可矩阵（`未知`=未找到可适用的明确授权，非默认允许）

| 候选及实际对象 | 产品、免费额度/历史/字段已核实情况 | 自动访问、存储、衍生、外发/商业约束 | 项目匹配与判定 |
|---|---|---|---|
| **Binance Public Data / Binance Vision**，现货与 USD-M/COIN-M 衍生品 | [官方 README](https://github.com/binance/binance-public-data/blob/master/README.md)：公开每日/每月 K 线、trades、aggTrades ZIP 与 `.CHECKSUM`；现货 interval 1s–1mo；每日数据通常次日、月度首个星期一上架。**现货自 2025-01-01 时间戳微秒**，期货示例仍是毫秒；逐品种早期覆盖未实测。归档无 API key 的示例，交易 API 是另一产品。 | [2026-08-26 条款](https://github.com/binance/binance-public-data/blob/master/TERMS_AND_CONDITIONS.md) §3–4 限定 CC BY-NC-SA 非商业用途（算法历史回测限纯个人非生产）、衍生内容同受限；§7 遵守下载规范。下载与缓存受条款约束，**商业/生产交易需单独书面许可**；向外部模型传数据是否在具体目的内未明示，暂禁止。 | **有条件技术 PoC**，仅在确定加密资产是预定研究对象、核清个人非商业用途及另行授权后；不能替代 ETF/中国商品期货，无交易许可。 |
| **KRX OPEN API**，韩国市场官方日统计 | [官方目录](https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd)列 KOSPI/KOSDAQ 日度数据自 2010-01-04、KONEX 自 2013-07-01；**不是**所有 ETF/个股各字段都有同样覆盖。[申请流程](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO003.jsp)要求注册、密钥及逐 API 审批，未实测账号/实际字段。 | [官方条款（2025-12-26）](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO002.jsp) 明示密钥一年有效可续、10,000 次/密钥/天、**非商业** (§6②)、不可向第三方提供接收信息 (§11②)、终止后不得继续使用 (§11③)；展示衍生结果需标 `한국거래소 통계정보` (§10③)。自动 API 使用有流程，但长期存储及向外部模型传输未获明确许可。 | 与现有中国市场目标不直接相符；账号、产品范围/存储权利未实测，**暂不接入**。 |
| **J-Quants API**，日本 JPX 个股 | [官方数据范围](https://jpx-jquants.com/en/spec/data-spec)显示免费日度价格仅最近约两年、**排除最近 12 周**；[频率](https://jpx-jquants.com/en/spec/rate-limits)免费 5 次/分，Light/Standard/Premium 60/120/500 次/分；需要个人账户认证。企业行动、复权字段及当前实际可见日期未实测。 | [个人服务日文条款](https://jpx-jquants.com/ja/termsofservice?lang=ja)将商业或学术用途与私人使用区分、处理后数据仍在数据定义内；[官方 FAQ](https://jpx-jquants.com/ja?lang=ja)限制持续向第三方提供基于数据的投资分析。[Pro](https://pro.jpx-jquants.com/termsofservice)是另行合同，不等于免费层许可；存储及外部模型传输未获核准。 | 日本股票可作延迟源概念对照，非现有沪深 ETF/期货目标；**候选待核**。上述 J-Quants 页面直取返回 HTTP 202 空正文，细项取自官方页面搜索索引片段，需人工完整阅读现行条款确认。 |
| **Tushare Pro**，中国 A 股/部分其他产品 | [积分权限表](https://tushare.pro/document/1?doc_id=290)列免费 120 积分未复权 A 股日线、50 次/分/8,000 次/日；历史分钟另约 ¥2,000/年，不能推及 ETF、复权/企业行动及本账号。[日线说明](https://tushare.pro/document/2?doc_id=27)称通常北京时间 15–16 时更新、停牌日无行；各品种最早日期未实测。 | [服务/数据协议](https://tushare.pro/document/1?doc_id=405)对数据使用注明**个人、不可转让、非商业、可撤销且仅个人查看**，限制营利/商业服务。积分表列机构价不等于商业用途授权；归档、衍生、外部模型权限须书面确认。[用户协议](https://tushare.pro/document/1?doc_id=409)不扩权。 | A 股基础日线较接近中国市场，但**不是 ETF 全量或企业行动替代品**；不因免费积分而许可商业研究。 |
| **FinanceDataReader (FDR)**，多市场 Python 工具 | [项目 README](https://raw.githubusercontent.com/FinanceData/FinanceDataReader/master/README.md)明确是抓取工具，韩国默认 NAVER 价格示例自 2000 年，显式 `KRX:` 示例自 1995 年；还支持 Yahoo。示例起点不是服务保证，更不等于 KRX Open API 自 2010 年的产品覆盖；无统一免费配额/SLA。 | [MIT 许可证](https://raw.githubusercontent.com/FinanceData/FinanceDataReader/master/LICENSE.txt)只覆盖代码；NAVER/KRX/Yahoo 上游的机器人、原始存储、衍生及外发权利需分别核实。 | 仅离线研究接口样式，**不得作为已授权独立第二源**。 |
| **AKShare**，中国市场 Python 工具 | 已有[本地离线解析器](<../marketlab/akshare_source.py>)及[来源台账](<SOURCE_LEDGER.md>)：ETF `fund_etf_hist_em` 实际指向 Eastmoney `push2his`；与另一东财包装不独立。[官方 README](https://raw.githubusercontent.com/akfamily/akshare/main/README.md)还列新浪/交易所等异源接口，无统一配额或历史范围。 | [AKShare MIT](https://raw.githubusercontent.com/akfamily/akshare/main/LICENSE)仅许可软件，README 将数据标为学术研究用，≠ 东方财富行情许可；[既有授权差距](<PRODUCTION_ACCEPTANCE_GAPS.md>)记载东财协议需交易所事先书面同意复制行情。 | **复用现有惰性适配，不新增采集器**；当前禁止真实接入。 |
| **Alpha Vantage**，美股/国际金融 API | [官方定价](https://www.alphavantage.co/premium/)免费每天 25 次；[日线文档](https://www.alphavantage.co/documentation/#daily)的免费 `TIME_SERIES_DAILY` 仅近期约 100 个交易日原始 OHLCV，`full` 25 年历史及 intraday 属付费，不可称免费全历史；需免费 key。 | [实时数据政策](https://www.alphavantage.co/realtime_data_policy/)单列美国交易所实时/15 分钟行情授权；[服务条款](https://www.alphavantage.co/terms_of_service/)以 PDF 提供，本轮未成功阅读其全文，存储、商业/外部模型许可均未证实。 | 近期少量辅助核对候选，不适合长期历史或现有中国 ETF；不作为独立交叉验证保证。 |
| **CoinGecko Demo**，加密资产价格/市值 | [当前价格页](https://www.coingecko.com/en/api/pricing)列 Demo 100 次/分、10,000 次/月；[历史窗口](https://support.coingecko.com/articles/5723073761-what-granularity-do-you-support-for-historical-data)滚动 365 天，≤1 天约 5 分钟、1–90 天小时、更长按日。[market_chart](https://docs.coingecko.com/demo/reference/coins-id-market-chart)使用 Demo key 返回汇总价格/市值/交易量，非单所原始 OHLCV/逐笔。旧 FAQ 30 次/分与现价页冲突，以账户条款再确认。 | [官方许可说明](https://support.coingecko.com/articles/1043089972-what-are-the-differences-between-commercial-and-custom-licenses)称 Demo **无商业许可**；付费订阅缓存/终止删除与 AI 训练限制不能反推 Demo 归档许可。[API 条款](https://www.coingecko.com/en/api_terms)另需核对；本地长期存储及外部模型推理传输不明，默认不用。 | 可辅助粗粒度交叉观察，但**不能自动视作 Binance 逐笔独立第二源**。 |
| **yfinance / Yahoo**，全球股票 Python 工具 | [yfinance 官方说明](https://ranaroussi.github.io/yfinance/)自述非官方，与 Yahoo 无关联、主要供个人使用；历史窗口/延迟不承诺 SLA。 | [Yahoo 服务条款](https://legal.yahoo.com/us/en/yahoo/terms/otos/index.html) §2.4(9) 禁止未经事先明确许可为任何目的自动收集；§2.4(10) 限制竞争数据库、§2.5 限制商业再用。库的代码许可不能代替数据访问/存储/外发权。 | **不适合作为本轮无人值守适配/合规后备源**。 |
| **SEC EDGAR**，美国公司申报 | [SEC API 介绍](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)列免费 submissions/XBRL companyfacts；[访问要求](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)要求标识 User-Agent，公平访问上限 10 次/秒；申报接受时间与财期分离。**官方页面本轮返回 403 限流，细项来自官方搜索索引，未请求数据端点。** | 公共申报可能含第三方版权/个人信息；不等于完整股票 OHLCV，也不默认授予将内容送外部模型的权利。 | 适合未来明确美国财报问题的点时材料，不作为当前 ETF 行情候选。 |
| **FRED/ALFRED**，宏观时间序列 | [观测 API](https://fred.stlouisfed.org/docs/api/fred/series_observations.html)支持 realtime vintage，需注册 API key；[官方错误/限流](https://fred.stlouisfed.org/docs/api/fred/errors.html)列 120 次/分；观察期≠发布时刻，系列可有第三方版权。 | [当前完整 API 条款](https://fred.stlouisfed.org/legal/#api)禁止存储/缓存/归档 API 内容，也禁止以 FRED 内容开发/训练 AI/ML；**未能确认其是否禁止每一种第三方模型推理，故默认不传输**。现有归档型[FRED 路径](<../marketlab/fred_source.py>)**停用待书面澄清**。 | 宏观研究候选需重新设计不留存模式/取得例外许可；不能作 OHLCV。 |

**矩阵的“免费额度”是官方产品宣传或条款页面截至本日所见，不是本机账号实测；历史首末、具体 ETF 产品、速率及字段未实测处均以“待核”处理。**没有从屏蔽/限流错误绕路，也没验证 200 响应，更没把 GitHub 代码许可证误写成市场数据授权。

## 对原建议的修订和可用性排序

- **真正立即可用于本轮：**上述官方公开**文档的人工阅读**与仓库已有纯合成响应解析；没有新增真实行情下载候选。Binance 仅在明确符合条款列明的**非商业研究**（若做算法回测则必须是**纯个人、非生产**）、加密资产技术目的且另获项目范围批准后，才可排为首个**技术试点候选**；不能排为沪深 ETF / 期货目标的优先真实源。
- **需许可及项目适配核验：**若坚持中国 ETF，优先询问交易所/可签约来源关于目标证券、窗口、原件保存/衍生回测/第二源的书面权利；Tushare A 股与 AKShare 转发不能自动替代。若目标扩为韩国/日本/美股，应先单独变更资产研究范围，核实 KRX/J-Quants/Alpha 账户、产品与许可，再考虑适配器。
- **暂不作为本项目自动采集选项：**FRED 归档型 API、未经许可的 Yahoo/yfinance、未核真实上游及许可的 FDR/AKShare；CoinGecko 不充当未经证明的交易所逐笔独立源。未经专门条款澄清不得向外部模型发送任何真实源数据。

## 下一步最小方案（未获授权，尚不执行）

A. 让有权操作人先确定研究对象（原 ETF/期货/宏观或另立非商业加密技术试点）、使用人是否商业、是否含自动化与长期存储，并向服务方取得适用条款版本/书面许可；任何本地授权仍需与源条款相容。保留现有 `pending`；不在本轮改 [许可](<../config/data_access_consent.json>)。

B. **仅设计/测试离线合成解析**，复用[数据接口设计](<DATA_ADAPTER_DESIGN.md>)和[数据质量清单](<DATA_QUALITY_CHECKLIST.md>)；此时不注册真实源、不要求凭据、不落地真实数据。

C. 权利核实后由用户**单独批准**一品种、两个预定会话、一次请求、一个新目录和固定留存期（服务方产品规则允许才成立）。核对原件/双哈希、官方时区/日历、缺口、复权、来源与点时可得性；结果只描述数据质量。扩大窗口、历史回放、参数实验、模拟或实盘均另请授权。

**证据来源：**本页各行均链接相应原始服务说明/条款或本地代码；仍未知的具体账户、免费窗口及历史可用性不以二手图文或本页的推断填补。
