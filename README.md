# MarketLab：多Agent研究与历史回测

Python 3.10+，标准库实现，无需安装下载仓库脚本。已接入ETF历史数据、冻结工程基线和持久成果；13个角色有独立调用上下文与模型API适配器，并完成一次A0→A1→A6→A2学习流程及一次同模型A6内部对抗复核。**这是本机单用户研究原型，不是生产系统；同模型复核不等于独立X1或业务验收。**

**更正：510500跨2022年份额折算的旧绩效已撤销**，原始价不能脱离份额调整直接回测。发行人拆分公告确认比例1.14539、日终拆分、零碎份额进位及管理人补足规则；个人成本基础、历史价格尺度及交易细则仍需验证。10份现金分红发行人公告已归档（510300八次、510500两次）。新增最小现金应收/付款账本，只接受显式JSON现金事件；份额拆分现支持“仅拆分复权”价格序列（显式`--splits`：拆分日前价格除以后续累计比例、成交量相乘，账户整体在复权尺度运行，不做份额换算与进位，分红不复权，标`price_basis=split_only`、`split_adjustment_applied=true`，非总收益；拆分日可成交性/官方参考价/零股未核验；2015-04-15份额折算（`share_conversion`，`conversion_ratio=0.28032483`，同样价格÷比例、成交量×比例）现也支持，但零碎份额按每持有人截断（非2022年进位）且截断残余不计入收益，冻结/解冻/质押分区不建模（单一模拟账户视为一个分区），假设性比例0.28035332一律拒绝；账本仍为`NOT_LEDGER_READY`，未用真实数据验证）；不自动晋级发行人快照，尚未基于真实事件重跑，故不可称完整总收益。详见[拆分撤销说明](runs/CORPORATE_ACTION_INVALIDATION.md)、[分红发行人公告复核](runs/ISSUER_DIVIDEND_VERIFICATION.md)、[研究验收差距](docs/PRODUCTION_ACCEPTANCE_GAPS.md)。

本轮公司行动取证已将索引扩为20条（18条现金分红、2015年份额折算、2022年拆分），并纠正登记日/除息日混淆；旧段落的“10份公告”为历史基线。日期累计、2018-10-24解析缺档、官方日历与许可边界见[公司行动与日历核验报告](<runs/COMPANY_ACTION_CALENDAR_REVIEW_20261020.md>)。未重跑真实回测、修改价格或升级绩效权限。

后续已修复上期所“合计”行解析，并在用户确认个人非商业用途后仅将2018-10-24补入独立目录；原242个快照不改、日历仍未认证、权限不升级。修复、单日清单与许可边界见[上期所解析修复报告](<runs/SHFE_PARSER_REPAIR_20261020.md>)。

## 关联策略研究与因子实验（截至 2026-12-03）

以下为相关独立研究记录的摘要，不表示已并入 MarketLab 回测引擎，亦不改变本仓库的冻结实验、数据授权或实盘限制。

- **A 股小资金趋势策略**：使用 2005—2014 年训练期筛选标的，在 2015—2025 年进行样本外回测，比较佣金、风险约束及暂停机制等设置。在 1 万元、三槽位、每笔风险 3% 且最低佣金 5 元的配置下，策略年化 −0.11%，同期等权买入持有基准为 6.31%；该方案不建议实盘。样本存在幸存者偏差，未模拟滑点，一字板只是交易限制的近似，不能将结果视作可交易收益。
- **WorldQuant BRAIN 因子实验**：截至 2026-12-03 的合并台账汇总约 196 次平台试验，ACTIVE 列表至少有 6 个不同 Alpha ID。列表中一个兄弟版本复用了所列 ID，不将其重复计为独立 ID；这是一份台账统计，并非独立有效性或真实收益的证明。后续单发实验未计入此基线。

**研究笔记整理**：开源策略学习、独立判断与方法拓展见[策略学习笔记](docs/github_references.md)。

**完整笔记**：[按主题浏览研究笔记与图表](docs/research-notes/README.md)。

## 私有仓库快照与本机配置

私有仓库仅保存筛选后的代码、测试与文档，不含行情、研究数据库、原始授权、完整配置或历史回执；不是完整可恢复备份。新克隆可运行 `python3 -B -m marketlab.init_local_storage` 创建仅供本机使用的路径配置；已有配置时拒绝覆盖。该命令不创建持久库、不恢复历史、不授予数据或回测权限，依赖原账本的入口仍会安全拒绝运行。新克隆的配置由 `.gitignore` 忽略；已经被 Git 跟踪的配置不受忽略规则保护，提交前仍需核对。合成测试可运行 `python3 -B -m pytest -q tests/test_init_local_storage.py tests/test_github_strategy_learning.py tests/test_synthetic_sma_research.py tests/test_synthetic_temporal_research.py tests/test_synthetic_zscore_research.py`。

## 当前执行入口与规则

- 20/10/20仅是冻结比较基线，不是全系统唯一研究方向。累计558个真实开发单元：V4 432、机制试验72、退出机制36、独立批准的均值回归18。均值回归通过自身冻结门槛，仅为DEVELOPMENT_SUPPORT，不是独立验证赢家，也未获准替换基准。V4邻域研究降为低优先级，不据此否定所有趋势机制。2018只做暖机、2019–2021仅开发；2022排除、2023仅历史诊断、2024–2025已揭盲且禁止新选择。原计划、结果和授权不改，[优化策略](<config/optimization_policy.json>)绑定的两假设36/36已耗尽，不自动扩充或重置。
- `python3 -B -m marketlab.research_recovery status`核实真实持久库与策略；`reproduce`从Strategy Registry加载20/10/20并实际复现2019–2021六个开发期前向单元，`--strategy <id>`复现已登记候选，`director`或`families`执行下述多策略族离线任务链；`optimize`已实现：先验证用户确认、全局`optimization`授权与本地数据许可，全部通过才按绑定顺序执行适配器合成测试→每假设18个预注册单元→冻结门槛判定→写Registry/Memory，最高`DEVELOPMENT_SUPPORT`；无逐笔台账结果无效，未确认时在行情读取与回测前拒绝；`verify`验证历史行、备份恢复、新进程及工作树幂等。`optimize`仅执行旧绑定假设；`family-backtest`仅执行另经用户批准、协议/任务绑定的均值回归18单元，不复用或扩大旧预算，其余入口不追加市场搜索。`python3 -B -m marketlab.research_recovery diagnose`读取已冻结504次回测中的机制逐笔记录，确定性重建持仓诊断、匹配和收益差恒等分解，向现有Registry/Memory追加失败知识及未测试的新机制预注册；不重跑回测、不授权新搜索，缺失的旧过滤候选交易路径明确不可唯一恢复。`python3 -B -m marketlab.execution_reliability`仅执行有界维护/方法审查，不代表优化成果验收；不依赖社区插件。
- `python3 -B -m marketlab.autonomous_supervisor status` 只读显示持久任务、阻塞和实际已登记效果；`run --max-tasks 8 --max-minutes 60` 有界运行现有策略族离线任务（包括跨族续行），并且仅在历史绑定优化任务已入队且当前授权及预算仍有效时复用旧优化器；`pause` / `resume` 持久保存暂停标记；`serve --interval-seconds 300 --max-minutes 60` 仅为前台有限周期唤醒，**不是后台守护进程**。一个策略族预算阻塞不会阻断其他已有离线研究，但它**不会创造新数据许可、批准新回测、生成全新策略机制或保证盈利**；历史绑定优化和均值回归授权均不自动外推到趋势/波动率36次实验。运行目录与权限、执行次数按原 Registry 核实，不将完成原型冻结宣称完成市场实验。
- `python3 -B -m marketlab.research_recovery families --max-tasks 4`：从既有冻结开发证据学习与降权→检查八个策略族独立机制/A7/A8及数据条件→实际执行固定非突破均值回归原型的合成因果/风险/接口测试，同时执行独立波动率风险特征测试。复用现有队列/Memory/Registry，完成任务幂等复用，单项阻塞不停止独立工作；失败批次降权会改变任务优先级。原型固定过去20日均值/2标准差、过去60日弱趋势、次日开盘、均值退出/3%收盘触发/5会话上限，入场含费预算30%，不是每日暴露或亏损保证。均值回归、波动率仓位与非突破趋势三个原型可运行；后两者仅有合成验证，其余方向仍是有条件研究假设，不冒称八个引擎均已实现。`family-backtest`检查协议绑定的独立授权账本、当前数据权利与18单元上限，执行三场景并保留信号/成交/退出/成本/MFE/MAE台账；准备过但不确定的单元不得重放。`director`/`families`优先恢复已登记批次，完成后仅复用可验证回执，不重新生成同一原型或反复申请相同预算。均值回归18/18已完成；基础/成本/延迟情景平均折净价收益分别0.392%/0.282%/0.569%，最坏折回撤2.134%/2.193%/2.021%，仅通过自身开发门槛。波动率风险仓位、非突破趋势持续原型与交叉因果复核已由Director实际完成并写Registry/Memory，新增市场回测0。波动率有限实验18配对/36次引擎调用（含固定对照）及趋势持续实验协议均已冻结，两项市场实验仍各缺独立36次调用授权；四项旧策略族续行因代码版本不匹配被隔离，原冻结回执保留，不重新生成或重放。不借用旧预算或运行未批准市场搜索。纯本地确定性Research Director不是模型自主认知或无人值守服务，未部署定时器；重新运行入口可续接已持久化离线工作，不要求旧聊天存在。新增Market Learning Engine在Supervisor空闲时可追加结构化知识并通过既有队列调度后继可行性检查；利率-股票机制记录为INCONCLUSIVE，仅校验4个官方FRED页面/条款元数据及本地数据授权范围，不下载行情、不作实证或因果结论。后继检查实际完成：FRED凭证缺失、ICE系列权利未验证；本地归档同意清单虽列idxSP500但无对应数据文件，现存CSI300/US10Y归档上游权属与独立性未核，BaoStock授权仅覆盖中国ETF；A0-A11/X1均未连接。未读行情或作实证，不得将确定性审查称为A6。依赖修复后，Supervisor在其既有任务空闲时会在单次有界运行内连续调度六个独立离线方向（市场参与者→市场结构/融资→资产定价→货币信用→市场状态→交易机制）；每条仅记录本地材料线索、证据缺口与INCONCLUSIVE状态，并执行确定性来源/时点/字段/逻辑检查。FRED缺凭证记录BLOCKED_CREDENTIAL，股票绩效许可不足记录BLOCKED_PERFORMANCE_PERMISSION，A6语义审查记REVIEW_PENDING；三者不阻止独立方向。网络预算与许可不变；不访问行情、不作实证或因果结论。
- ETF财富机制研究已接入同一Supervisor/Memory：`run --max-tasks 8 --max-minutes 10`在既有队列续行时读取已归档发行人公告、获准的固定BaoStock事件日与合成账本，核验分红应收/现金、除息参考价/成交价和拆分单位/NAV；不运行新策略回测，不解封2022或510500的2024–2025评价窗。Director仅追加一项有现成证据的“分红何时变为可用现金”研究，完成后停止扩散；无盘口、真实成交、点时利率或机构账表的方向只记录证据缺口。数值与来源可确定性核验，真实投资者财富/到账、供应商复权解释和因果判断仍未确证，A6保持REVIEW_PENDING。
- 价格形成四项描述研究（A–D）的公司行动/日历敏感性复核已接入现有Supervisor任务链与Research Memory：`run --max-tasks 8 --max-minutes 10`依赖四项原回执，在2019–2021开发窗重算两ETF的固定变体，逐项核对原基线及[历史数值报告](<docs/PRICE_FORMATION_SENSITIVITY_20261026.json>)，按当前代码/归档来源完整哈希追加版本化知识，不覆盖旧报告或旧知识。沿用预声明阈值（相对变化>10%或符号翻转），无样本/不可估计变体单列缺口，不当成机制脆弱证据；缺失除息日映射到首个后续行，日历筛选仅是代理。公告与510500三年年报原件/文本分别校验，年报“未分配”仅是管理人单源、事后诊断断言，不认证全历史或其他公司行动不存在。历史说明见[敏感性报告](<docs/PRICE_FORMATION_SENSITIVITY_20261026.md>)；纯计算CLI仍不自行入库。仅描述性、非因果、无交易优势；2024–2025已揭盲且禁止新选择，网络及新市场回测均为0，A6仍REVIEW_PENDING。
- 市场认知迁移复用同一入口：2026-10-27已通过同一Supervisor重核当前财富来源、现金可用规则及合成迁移，按完整来源/代码指纹追加新版父知识与验收，保留旧知识及历史回执；当前完整回归877项通过，执行证据入现有Registry/Memory。2015份额折算支持已纳入合成验收，不代表真实投资者结算通过。已验证财富知识驱动合成验收，raw价格元数据守卫拒绝复权现金混算，未复权价格加拆分事件、比例不符、重复复权或分红复权(qfq/hfq)加拆分的回测拒绝执行，仅一致的仅拆分复权序列放行，确定性A7/A8价格收益门槛检查权益恒等式与收益口径；不改冻结结果。新增固定2019–2021两ETF的开盘跳空、过去波动状态/日内区间、量价关联描述研究；Director仅在字段及观察支持时追加一次相邻日线开盘延迟代理研究，完成后不制造买卖信号。每项重查本地BaoStock授权与原始哈希，独立保存覆盖/缺口/竞争解释/反证条件；日线不证明盘口、买卖压力、动机、成交或因果。旧策略族代码版本不匹配时核验冻结来源并隔离续行，不重放或阻断独立学习。`run --max-tasks 8 --max-minutes 10`有界执行，市场回测/网络预算均为0；A6仍REVIEW_PENDING。
- GitHub研究线索入口 `python3 -B -m marketlab.github_strategy_learning`：将用户指定的五个项目与trade主题各一条带来源版本、许可提示和局限的候选知识写入Research Memory；对MiniBT均值回归思路复用现有固定原型的合成时点、T+1、费用与风险检查，**不代表复现MiniBT策略**；另以独立14日总体标准差Z分数只做多合成练习验证非空交易、次日开盘、成本与未来扰动前缀不变，不实现其做空逻辑或声称逐笔等价；借鉴poboquant多账户回报思路的纯合成检查覆盖账户隔离、部分成交、恢复去重和锁定份额，**不模拟期权、杠杆、真实行情或平台接口**；参考Qbot双均线思路的独立10/30合成原型验证非空交易、次日开盘成交、费用及未来扰动不影响前缀，使用ETF引擎且不保证与Qbot逐笔等价，尚非A股融资账户或真实市场回测；借鉴trade-learn对标签结束时点的处理，以合成日期检查跨训练/验证边界的标签剔除及缺失标签排除，仅做日级检查，不验证标签来源或建立独立测试窗。显式初始化后会由Supervisor有界调度版本化离线复核，按代码/线索指纹保存任务回执；首次任务已验证完成，重复不新建。均为HYPOTHESIS、A6 REVIEW_PENDING；不导入或执行外部代码、不读取市场数据、不新增回测；主题页只作发现索引，未穷举。Qbot许可文件与README声明不一致、poboquant无已识别许可，复制前须逐项核实。
- 持久化位置由[统一存储配置](<config/storage.json>)中的绝对路径固定，任务、Strategy Registry与合同使用[持久Registry](<.marketlab/state/autonomous_strategy_optimization_v4_20261025/queue.sqlite3>)，研究使用[持久Memory](<.marketlab/state/autonomous_strategy_optimization_v4_20261025/memory.sqlite3>)，一致性备份位于`.marketlab/backups/`；不再以可清理的`runs/`作为唯一资产。历史15库和机器证据已核对并备份迁移，旧路径映射同一持久库；缺失/损坏时拒绝写入，不隐式创建空库或重置预算。相同输入/配置/代码版本复用可验证结果，维护完成与研究预算耗尽分开记录。
- 合同声明目标、实际操作、工具、读写路径、授权、产物、断言、预算及停止条件。完成需实际调用回执及产物断言；静态审查/合成测试不能冒充真实优化。可信同步Python处理器有可中断期限；不是任意代码沙箱，也不保证杀死外部子进程。
- 授权账本按项目/来源/操作/用途/路径/时间范围复用已有声明，撤销/到期仍生效；不覆盖Harness、OS或供应商权限，也不证明上游许可。无关pending不阻断本地工作，必要授权只阻断相关操作。同根因去重，条件指纹变化后才重评；未知副作用须先核对，不盲目重放。
- `dsh-automation` v0.1.7在DSH0.2.1-rc.2存在RPC/注入兼容问题，保持隔离；本轮不重装、不修改desktop档案。`--automation-source <已审阅本地源码目录>`可执行独立源码/契约探针，涵盖RPC、注入、生命周期、工具、session/workspace、权限及日志/停止；静态观察不算真实运行通过。只有安全与真实运行验证均通过后，才考虑获授权的隔离档案测试。
- 默认不新建交接、阶段报告或重复说明。README是唯一当前入口；任务/阻塞写队列，经验写Memory，实验证据保留原注册目录。历史冻结实验、授权、原始结果与审计不清理；临时文件使用受控临时目录。产物分类器默认只列清单，清理仅限已核实无依赖/保留义务的临时文件。
- 下文及已有日期化报告是历史能力/限制与证据，不另作当前授权。项目仍是单用户原型，无新增交易授权。

## 历史学习入口：BaoStock学习与搭建

已按用户选择停止跨源核对，先用BaoStock的510300/510500、2018—2025年未复权日线搭建本地学习入口和通道策略合成例。`study-data`只检查真实数据元信息，`study-demo`只运行生成的教学数据，不运行真实行情回测或交易。BaoStock入口使用已审查的官方Python客户端0.9.4，独立限定授权不改变旧全局pending；每标的一次查询预算不能通过换目录重置。命令、限制与学习顺序见[BaoStock学习框架](<docs/BAOSTOCK_LEARNING.md>)。下文旧回测/取证记录为历史能力与限制，不是本次启动许可。

第二阶段增加纯合成、策略无关的账户事件层：创建/接受/拒绝/部分成交/成交/取消，现金与份额账本、显式合成费用及可配置交易约束；分红、折算和拆分分别处理并验证价值守恒。运行`python3 -B -m marketlab.cli study-account-demo`只使用生成的虚构事件，不读取真实ETF、不绑定20/10策略、不计算真实历史绩效。见[合成账户使用说明](<docs/SYNTHETIC_ACCOUNT.md>)。

第三阶段补入买单含费总预算与已解锁份额预留、分红登记→应收→到账，以及严格事件重放/checkpoint恢复。`python3 -B -m marketlab.cli study-settlement-demo`只演示合成生命周期；不接真实数据、无自动文件持久化或交易。随后新增`study-causal-demo`：固定20/10教学片段与不交易基准只在内置虚构路径上比较因果时序/账本，不接输入文件、不报告绩效、不搜索参数；该演示不是交易策略验证。独立只读复核、别名重放反例修复及预先声明的纯合成跳空/延迟/拒绝/取消定向测试见[夹具审查](<docs/SYNTHETIC_FIXTURE_AUDIT_20261023.md>)；不交易基准是未推进时钟的初始状态。详见[结算实施报告](<runs/synthetic_settlement_20261021/REPORT.md>)和[恢复检查点](<docs/MARKETLAB_RESEARCH_CHECKPOINT.md>)。

## Autonomous Strategy Research V1：离线、纯合成边界

运行`python3 -B -m marketlab.cli research-demo --output runs/research`会为**唯一预设问题**（未来路径扰动是否改变先前决策/合成账户事件）新建归档目录：冻结问题与可行性、严格声明式A9规格、仅供审阅的Python文本、可信固定验证及SHA-256绑定、**本地确定性而非模型A6**审查、A2式证据和下一任务建议；SQLite TaskStore记录有依赖且至多一次的本地任务。它不自动发现开放问题、不执行生成代码、不调用A0/A9/A6模型、不联网、不加载真实行情，也不自动启动后续任务。这里的“passed”仅表示一条虚构24会话路径的非空因果前缀检查，不是回测、性能或模型审查结论。`runs/`默认被Git忽略，归档留在本机。

如未来单独安排X1审查，`x1-code-blind --artifact-dir <研究目录> --consent <仅合成授权JSON>`和`x1-code-reveal --review-dir <盲审目录> --consent <同一授权JSON>`只接受上述固定归档的四份源文件和与之完全匹配的纯合成授权，先盲审原始合成来源及本地验证，再揭示规格与本地审查；默认pending授权会拒绝。模型必须另行配置独立X1密钥与身份标签，且需用户明确启动；本阶段只通过mock验证两阶段机制，未向任何模型发送资料。哈希及标签不证明内容来源、供应商或认知独立，也防不了可重写全部档案的本机所有者。更多现状见[研究检查点](<docs/MARKETLAB_RESEARCH_CHECKPOINT.md>)。

## 受权后可运行

当前市场行情数据权利尚未核验；默认数据授权为pending。既有公开端点快照不是数据授权，`fetch`和`backtest`在`config/data_access_consent.json`未明确授权provider/symbol/date、local storage、derived research、`local_historical_research`用途、未来`retention_until`及不再分发前会拒绝；X1还要求`isolated_x1_review`与`external_model_processing=true`。另一层区分“数据可进模型/可本地保存”和“价格可用于绩效”：只有`permitted_purposes`含`derived_historical_use`或`source_reconciliation`、且`--comparison`声明的来源里确实有一个“已授权且覆盖窗口”的价格源时，`backtest`才记录`performance_use_permitted=true`；否则必须用`--basis`显式写明研究性质（如“机制与复现演示”），run.json、result.json和review.md都会带`performance_use_permitted=false`与该项说明，结论不得引用为授权绩效；已获许可的价格再传`--basis`会被拒绝。到期后访问被拒绝，但不会自动删除归档。分红公告公开可读也不等同于批量抓取许可；获准后每次研究仍新建run目录，不覆盖留档。

```bash
# 查看模型配置状态（不显示密钥）
python3 -m marketlab.cli agent-status
# 仅在数据授权通过且适用范围匹配后，显式提供现金事件列表
python3 -m marketlab.cli backtest --snapshot <authorized-snapshot> --actions <authorized-actions.json> --consent <your-consent.json> --output <new-run-dir>
# 不读取/运行issuer_events.json；510500跨2022拆分日须显式提供2022-08-26拆分事件（仅拆分复权，合成测试验证，未跑真实回测）
python3 -m unittest discover -s tests -v
# 逐字节复核快照并导出覆盖矩阵
python3 -m marketlab.cli coverage --root data --output runs/COVERAGE_MATRIX.json
```

回测范围来自本次用户明确授权，见[范围记录](config/research_authorization.json)。这是本机可信操作者的配置检查，不是用户身份认证或不可篡改审批服务。学习默认仍为LEARNING_ONLY，历史回测任务单独VALIDATION；PAPER/LIVE/正式交易信号关闭；自动优化仅在`config/optimization_policy.json`经用户确认后、于其范围内启用。

## 参考实现审计

`docs/VIBE_TRADING_AUDIT.md` 记录对 HKUDS/Vibe-Trading（提交 `097b29f`，MIT）数据路由与加载器的实际源码审计、逐源登记、市场探针结果，以及"复用 / 改写 / 不引入"的结论。其中只有两条设计被采纳：适配器注册表（`marketlab/source_resolver.py`，用本地证据排序、不用回退链；上游血缘按适配器逐条记录 `adapter/endpoint/upstream_provider` 与 `independence_status`——没有证据证明独立就不通过独立性验收，但也**不据此宣称已证明同源**）与窗口守卫（`marketlab/window_guard.py`：比对返回值与请求窗口/上市日、报告工作日差集、交叉核对分段与整段结果；空列表区分"早于上市日"与"无法区分停牌/空窗/无权限"。单次响应的行数上限只是观察值，不作为判定规则——实测 485/488 根的截断都没触到上限）。

## 数据工程（2026-10-20 实测）

- `fetch --source benchmark --archive <dir> --symbol <名称>` 可把第三方归档里的指数/国债/汇率/商品序列
  导入为标准快照（原件字节 + 双哈希 + manifest）；`fetch --source archive --symbol <6位代码>` 导入单只 A 股。
- `coverage --root data --output runs/COVERAGE_MATRIX.json` 逐字节复核所有快照并输出覆盖矩阵，
  哈希不符的会显示为 `fail` 而不是被当作覆盖；每条另带数据契约类型、质量发现与生命周期状态。
- `data-v2` 不联网、只读本地字节，重建 `runs/data_v2/` 四份产物：数据契约矩阵、ETF 跨源对比、
  OHLC 异常逐行归因、公司行动账本视图。生命周期分四级：`QUALITY_CHECKED`（质量检查、描述性观察）、
  `LICENSED_RESEARCH`（授权范围内的研究）、`CROSS_VERIFIED`（经真正独立来源交叉核验）、
  `PERFORMANCE_ELIGIBLE`（再加公司行动、时间版本与阶段权限）。现有快照最高只到
  `LICENSED_RESEARCH`，没有任何一项取得真正独立的第二来源。
- 本轮数据扩展（期货逐日官方文件、成交量统一为股、FRED 采集器）见
  [数据扩展记录](docs/DATA_EXTENSION_ROUND.md)。
- 实测结果、许可证登记与缺口见[来源台账](docs/SOURCE_LEDGER.md)、
  [数据质量发现](docs/DATA_QUALITY_FINDINGS.md)、[缺口与断点](docs/DATA_GAPS_AND_BREAKPOINTS.md)。
- 腾讯与东方财富属同一免费网页转发族，**不构成独立第二源**；第三方归档上游未记录，
  同样不构成。真实第二源仍需授权文件。

## 回测设计与留档

- 本机已有两只ETF的腾讯快照（510300/510500，2018—2025年，每只1,942根日线）；当时按年下载并保存原始响应、时间、URL与SHA-256。腾讯数据的本地存储/衍生研究权利尚未核验；不得仅凭公开端点或AKShare MIT许可证重新下载、复制或出具性能结论。跨源比对入口为`python3 -m marketlab.cli reconcile --primary <dir> --secondary <dir> --output <dir>`，只报差异不合并价格；第二源许可未取得前不对真实数据执行比对。
- 新建工程基线：收盘超过此前20个收盘最高值后，次日开盘买入；收盘跌破此前10日最低low后次日开盘退出。持有上限20个交易日，默认第19日收盘排定第20日开盘退出；不能成交则允许延迟并披露。
- 本金10万元，预留5%现金，100份整数，不加杠杆、不做空，T+1。佣金每边万3、最低5元，滑点每边5bp。参数下载前冻结，不按结果优化。均为研究假设，非券商报价。
- 普通开盘成交仅依据当时open及前close的±10%保守代理；不读取本日最终高低/成交量。缺真实交易状态、深度、部分成交、完整停牌数据，不能保证实际可成交；期末收盘强平是明确标记的统计例外。
- 默认不复权价格回测仍标为`price_only`。显式`--actions`现金事件账本已实现：登记日锁定份额、除息日应收、付款日后首个输入交易日开盘到账，且策略/基准对称；10份发行人分红公告已归档复核，但发行人快照被阻止直接回测，目前没有真实发行人事件run。显式`--splits`现在先把原始价格做仅拆分复权（价格÷后续累计比例、成交量×比例；拆分前现金分红每份金额同样÷比例；账户在复权份数尺度运行，每位持有人的进位份数不计入收益，100份一手在复权尺度仅是近似），再回测，结果标`split_adjustment_applied=true`、`price_basis=split_only`、非总收益；跨拆分窗口仍只有在显式提供2022-08-26拆分事件时才放行，2015-04-15份额折算窗口同样只有显式提供匹配的`share_conversion`事件（比例0.28032483，截断规则，单一分区，2015-04-13/14停牌日无需在行情中）才放行，缺事件仍拒绝；数据授权范围守卫不变（当前授权仍不覆盖2015年）。仅合成数据测试，尚无真实数据验证，拆分日参考价/零股执行未核验，公司行动账本仍为`NOT_LEDGER_READY`。第二源数据许可与交易日/价格参考尚未验证；AKShare/Eastmoney因协议要求交易所书面同意复制行情，目前没有安装、请求或保存数据；适配器已写好但离线待命（`fetch --source akshare`，先校验钉住的1.19.1版本、上游域名和同意文件中的真实上游provider，未通过即拒绝且不建目录）。无样本外有效性证明。
- 每次run包含配置/授权/数据清单/引擎哈希、交易CSV、日净值CSV、完整JSON、SQLite成果回执、中文复盘。首轮发现持有期/成交过滤问题的旧结果保留并标记已被修正结果取代，不覆盖历史。

## 模型接入与最小流程

请在本机环境安全配置模型API，不要把密钥发到聊天中或写入仓库。示例见[模型环境变量模板](config/model.env.example)，该文件不会自动加载。

```bash
export MARKETLAB_BASE_URL=https://your-provider.example/v1
export MARKETLAB_MODEL=your-model
export MARKETLAB_API_KEY=your-local-secret
python3 -m marketlab.cli agent-status
# 也可显式加载本机 KEY=VALUE 配置文件（只解析，不执行shell；现有进程环境优先）
python3 -m marketlab.cli --env-file /secure/path/model.env agent-status
# 对已归档、冻结的真实研究记录做内部审查；此示例不含交易建议
python3 -m marketlab.cli --env-file /secure/path/model.env pipeline --kind study --input config/study_input.backtest_review.json
python3 -m marketlab.cli run-agent --role A3 --kind study --input config/study_input.backtest_review.json
# pipeline失败后从保留的成功步骤续跑
python3 -m marketlab.cli --env-file /secure/path/model.env resume-agent --run-dir runs/agents/<run-id>
```

- 角色A0—A11、X1注册见[角色目录](config/agents.json)。每次调用新上下文，无隐式旧对话。
- 普通学习仅调用A0→A1→A6→A2；新闻解释调用A0→A10→A4/A5独立处理→A6→A11→A8→A2。不是每份材料都让13个角色重复评论。
- A3不参与新闻选股流程，技术报告应从独立预注册资产池预先形成后冻结作为输入；缺失标TECH_NOT_COVERED。
- 分支标签由可信操作者分配，执行前程序过滤A3/A4/A5可见来源；A11只读冻结来源。objective仅能包含共同任务范围，不能塞入其他分支观点。**本机目录和SQLite没有OS级隔离或网络服务ACL，不宣称生产身份权限。**
- 每一步成功输出先写入独立文件并记录哈希再继续；中途失败仍保留已付费调用成果，失败不标完成。不自动重试以免重复消耗。续跑仅支持含format_version=1的新运行；预算按runtime实例重置，收到响应但落盘前崩溃时provider无幂等支持仍可能重复计费。文件锁依赖Unix fcntl（macOS/Linux）。
- 样例执行（合成材料、真实两阶段调用）见[X1样例记录](runs/x1/README.md)：只证明机制可运行，不是真实研究审核。
- 用户接受同模型X1仅作为内部、流程隔离的挑战审查，不宣称外部/认知独立。旧`--external-review`追加流水线和直接X1调用已拒绝；使用`x1-blind`冻结仅含原始共同证据的盲审，再经`x1-reveal`核验哈希后展示A1/A6。X1需独立API密钥/身份标签及授权中的`isolated_x1_review`与`external_model_processing=true`；身份标签不是服务端认证，私有门禁不是抵御本机恶意代码的沙箱。
- 仅使用输入资料、无shell/下单/浏览工具，模型不能自行声称已查证外部事实。新闻采集、宏观/产业数据接入、知识版本正式发布、后台自动调度尚未完成；当前新闻角色只处理已提供的事实材料。

## 任务队列

```bash
python3 -m marketlab.cli submit --role A1 --kind study --key study:1 --payload '{"objective":"study scope","sources":[]}'
python3 -m marketlab.cli list
```

队列支持SQLite原子领取、租约、角色/任务类型筛选、幂等冲突检测、断点和成果哈希。每次领取返回独立lease_token，checkpoint/complete必须传同一token；重领后旧worker即使同名也不能写回。旧库启动时加列，不改成果正文；旧running租约须过期后重领。新增可选任务依赖（仅已存在、同阶段ID）、单次时限与最多5次领取、有界失败和显式暂停/恢复；`submit --depends-on <task-id> --max-attempts 2 --timeout 30`可创建受限研究任务。原有未设置预算的历史任务保留旧语义；新的自主任务必须明确预算。该token只防陈旧领取写入，不等同OS/网络身份权限或外部存储fencing；仍无后台自主调度、跨进程持久模型token预算或安全执行任意模型代码，不能称长期无人值守服务。当前角色配置实测均未连接，V1真实模型验收未执行；见[研究检查点](<docs/MARKETLAB_RESEARCH_CHECKPOINT.md>)。

## 可核实状态与下一步

已完成：ETF数据下载/校验/缓存、固定工程基线回测及精确复现、持久结果和中文复盘、模型调用与逐步保存。回测输出显式标记`return_basis=price_only`；旧`total_return`键只是兼容名，不含分红或企业行动。一次A0→A1→A6→A2真实内部流程留档见[运行记录](runs/agents/20261019T083205371584Z/run.json)，一次同模型A6内部对抗复核见[复核结果](runs/internal_red_team/20261019T180116704500Z/result.json)。

仍未完成：两份原始策略规则冻结及实现、官方拆分日参考前收与真实数据核验（仅拆分复权序列已实现但仅合成验证）、第二ETF源（核对模块已实现，但无已授权真实第二源）和行情授权、交易状态校验，以及系统一/二所需的完整授权历史数据。现金账本只消费显式事件，issuer快照不会自动晋级，尚无真实分红事件回测。Fintech-Paper数据不满足系统一约40品种、20年以上要求，且无许可证明。项目是本机单用户研究CLI，不是生产部署；不启用模拟交易和实盘。详见[当前研究差距](docs/PRODUCTION_ACCEPTANCE_GAPS.md)。

逐条验收自查（已达成项的证据与仍缺的外部输入）见[本轮验收自查](runs/ACCEPTANCE_REVIEW.md)。GitHub参考和取舍见[参考记录](docs/github_references.md)。软件许可证不等于市场数据分发授权。
