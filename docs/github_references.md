# GitHub 调研与实际整合记录

日期：2026-10-19。研究外部代码而不执行不可信仓库脚本；本项目目前不依赖第三方包。以下开源软件许可不授予行情数据再分发权。

## 已采用的参考

### AkShare / 腾讯历史日线

- 仓库：https://github.com/akfamily/akshare
- 实际阅读源码：https://github.com/akfamily/akshare/blob/main/akshare/stock_feature/stock_hist_tx.py
- 软件许可证：https://github.com/akfamily/akshare/blob/main/LICENSE （MIT）
- 学到并采用：历史数据按年分段取回、明确不复权/前复权/后复权、显式OHLC字段顺序、去重排序。没有复制或执行其源码，也没有引入pandas/requests/JS解码依赖。
- 本机实际验证的轻量端点：https://web.ifzq.gtimg.cn/appstock/app/fqkline/get ，param=symbol,day,start,end,640, 。本项目独立用urllib/json实现适配器。
- 发现并处理：2018—2025一次性请求会静默截640行；改16个年度请求。两ETF各1942行。字段为date/open/close/high/low/volume，不是惯常open/high/low/close顺序。
- 前复权风险：2025-12-31的510300当下前复权close=4.630，不复权=4.753。截止日期不冻结后来分红造成的复权版本。本次保留不复权价格，不冒充时点总收益；现金分红缺口保留。

### 新增：分红静态数据安全适配

- 参考AkShare的[fund_em.py](https://github.com/akfamily/akshare/blob/main/akshare/fund/fund_em.py)和[fund_etf_sina.py](https://github.com/akfamily/akshare/blob/main/akshare/fund/fund_etf_sina.py)的端点，不复制/调用其eval或JS执行路径。
- 已验证并独立实现标准库HTMLParser按列名选表、JSONDecoder解析严格JS变量包装（不执行尾部注释）：https://fundf10.eastmoney.com/fhsp_510300.html 、https://fundf10.eastmoney.com/fhsp_510500.html 、https://finance.sina.com.cn/realstock/company/sh510300/hfq.js 及510500同名端点。
- 现金为每10份金额除10；新浪u为累计现金，排序保留窗前基准后差分，不把累计值当本次分红；相同窗口逐日Decimal金额核对，不一致则拒绝保存完成快照。
- 2018—2025：二手源完整表为510300 8次/¥0.535每份、510500 2次/¥0.178每份。现已归档10份发行人公告（510300八次/¥0.535，510500两次/¥0.178）及PDF/text哈希，包括510300 2018年¥0.046公告，见[规范化发行人事件](../data/actions/issuer_events.json)和[逐项复核](../runs/ISSUER_DIVIDEND_VERIFICATION.md)。新增现金账本支持显式输入事件，但 issuer 快照仍被拒绝，尚未运行真实现金事件。
- 意外发现510500在2022-08-26折算，腾讯8月29日价格随之下调。旧收益没有匹配增加份额，已[撤销](../runs/CORPORATE_ACTION_INVALIDATION.md)，不把它描述成一般不含分红限制。
- 未使用pingzhongdata的unitMoney：实际事件文字缺现金数值，不能补造。其epoch毫秒也需转上海日期，不能按UTC截日期。登记日/除息日/付款日分开保存，不假定除息日收到现金。

## 调研但未集成

- AkShare Eastmoney基金日线：https://github.com/akfamily/akshare/blob/main/akshare/fund/fund_etf_em.py 。本机腾讯可用，Eastmoney实际RemoteDisconnected；不把源码存在等同接口可用。
- AkShare Sina ETF：https://github.com/akfamily/akshare/blob/main/akshare/fund/fund_etf_sina.py 。压缩历史日线JS可取但需安全解码；该日线端点未采用。现金分红hfq.js已按上文独立安全适配，不照搬任何eval逻辑。
- mootdx：https://github.com/mootdx/mootdx ，参考quotes.py；分页历史及xdxr是候选。尚未验证ETF完整历史/分红正确性，不宣称接通。
- BaoStock官方Python包：https://pypi.org/project/baostock/ ，软件BSD；参考非官方协议https://github.com/millken/baostock 。TCP端口可达不代表登录、行情和ETF覆盖已验收，不采用为已工作数据源。

## 工程决策

只加入本次能实际验证的日线功能；不因找到仓库就安装全部依赖或执行脚本。当前回测引擎独立编写，以明确验证时点、费用、持有期和可复现性。宏观/新闻/产业API、分红与第二行情源后续逐个接入并记录覆盖、许可证、可知时间及失败状态，不填造缺失字段。

## 策略学习笔记：资料收集、独立判断与拓展（整理于 2026-12-03）

本节整理本地 `策略学习/notes/` 中的代表性研究笔记，保留资料、研究判断与待验证假设之间的区别；它们是关联研究，不代表均已集成到 MarketLab，也不代表生产或实盘验证。

### 开源策略与因子研究

- **资料收集**：系统阅读并对照交易策略、因子研究与回测框架，包括 [je-suis-tm/quant-trading](https://github.com/je-suis-tm/quant-trading)、[DolphinDBModules](https://github.com/dolphindb/DolphinDBModules) 等；按信号、持仓、风控和回测假设整理，留意示例策略缺少交易成本或存在前视偏差的情况。依据本地《8仓库交易策略学习笔记》《wq101-gtja191因子库学习笔记》。
- **独立判断**：高频换手的因子即使在低成本环境中表现良好，也不能直接移植到小资金账户；需要将最低佣金、换手、滑点和持仓约束放在同一口径下检验。依据《WorldQuant因子挖掘方法-从语法到工厂》；其中成本算术是情景估算，不是实测收益。
- **拓展与验证**：按数据字段、表达式、股票池、相关性和子样本表现筛选候选；保留失败和消融实验，区分平台提交与独立有效性。BRAIN 台账截至 2026-12-03 约 196 次平台试验、至少 6 个不同 ID 已提交；后续试验不在这一基线内。

### 策略研究与风险约束

- **研究问题**：考察小资金、只做多和有限持仓槽位下，趋势策略能否覆盖成本并经受样本外检验。
- **研究方法**：2005—2014 年筛选标的，2015—2025 年样本外回测；对照交易成本、持仓广度和暂停机制，辅以消融与 Bootstrap。依据本地《结论与验证报告-小资金3槽位》。
- **判断与限制**：最低佣金方案年化 −0.11%，同期等权基准 6.31%；该配置不建议实盘。数据存在幸存者偏差，滑点未建模；Bootstrap 的 3 年亏损概率来自 100 只标的序列，不能解释为三槽位策略结果。

### 产业链分析与认识修正

- **资料收集和框架**：从有来源、口径及时间的可验证事件出发，沿上游、下游及相邻产业链追踪；先做量价区分，再讨论宏观映射与待观察的失效条件。依据《产业链分析-由点到面-方法论》。
- **独立审视**：将会计事实、可数结构、机制判断与不可直接观测的估值假设分层；对缺乏样本与推导的估值折价数字保留质疑，不将残差项视作可独立测量的风险阈值。依据《个股研究框架复核-可观测性分层》；该分层是个人研究方法，不是普遍有效的定价结论。
- **后续拓展**：使用认知账本记录事先写明的证伪条件、判定时点和对错结果，对口径偏差、数据静默失败等错误建立复核清单；部分防护仅在笔记中提出，不能一概称为已实现。依据《认知账本》。
