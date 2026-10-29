# 纯合成账户：订单、预留、分红与重放

这是**策略无关的软件规则验证**，不是生产账户。20/10仍只是[教学片段](<marketlab/learning.py>)，没有被确定为MarketLab策略。账户不读取BaoStock/其他真实行情，不连接券商，不输出真实收益或优化结果。

## 运行

```bash
python3 -B -m marketlab.cli study-account-demo
python3 -B -m marketlab.cli study-settlement-demo
python3 -B -m unittest discover -s tests -p 'test_synthetic*.py' -v
python3 -B -m unittest discover -s tests -p 'test_settlement_learning.py' -v
```

两个演示都只在内存创建虚构`SYNTH.*`资产、整数会话和Decimal数值，不接受输入路径、snapshot、供应商或策略选择参数。`study-account-demo`保留即时现金分配及折算/拆分价值核对；`study-settlement-demo`演示预留、分阶段权益、失败原子性和checkpoint恢复。真实数据检查入口仍只输出获准元数据，不把bars送入本层。

## 订单与预留

[账户模型](<marketlab/synthetic_account.py>)只消费类型化的通用决策、成交和公司行动。订单状态包括created/accepted/rejected/partially_filled/filled/cancelled。创建不预留，接受才预留。

- 买单必须显式提供`accept_order(order_id, session, cash_limit=Decimal(...))`。**cash_limit是整个订单包含佣金、滑点等实际成交成本的现金总上限**，不是单价，也不是账户估计的未来费用。
- 可用现金=现金总额−所有未终结订单的现金预留；应收不包含在现金中。多个订单不能复用同一笔钱。
- 部分成交按实际全部现金支出消耗自身预算；不按成交数量比例猜未来费用。剩余预算不足时下一次成交拒绝，即使其他现金充足也不自动扩预算。
- 完全成交、取消或拒绝释放剩余预算；已有成交不逆转。故保守预算可能多冻结，接受不保证所有剩余份额最终能成交。
- 卖单的cash_limit必须为None；接受时只预留**当前已解锁且未被其他订单预留的精确lot份额**。不能先接受锁定份额、期待未来可售。需要额外现金支付的净负卖出费用不能侵占其他订单预算。
- 现金/费用/价格/比例均是Decimal。合成费率显式传入；滑点按每份加/减执行价，佣金按每次成交后名义金额乘比例与每次最低费用取大。没有真实税费或分币量化承诺，非精确运算失败关闭。
- lot、卖出等待会话数、零碎卖出开关必须显式配置。成交会话严格晚于决策会话，且新事件时钟不倒退；这不是交易所日历或实际T+规则。

**接口变化**：旧不带cash_limit的买单接受现在拒绝。现有合成调用和测试已迁移，没有保留静默“不预留”的兼容模式。

## 登记—应收—到账

使用`SyntheticDividend(dividend_id, registration_session, ex_session, payment_session, cash_per_unit)`；要求登记<除息<=计划付款，现金额为正Decimal。

1. `register_dividend(event)`：在显式登记事件位置捕获当前份额和固定权益金额，不增加现金或应收。它是调用者安排的合成事件位置，不自动识别真实登记日收盘，也不自动驱动日历。
2. `recognize_dividend(dividend_id, ex_session)`：必须在精确除息会话调用，增加应收、现金不变。漏掉该会话后不偷偷回填。
3. `pay_dividend(dividend_id, session)`：须先确认应收，且不早于计划付款；允许延迟到账。应收转为现金，不新增第二份资产。

登记后卖出不丢失已固定权益，登记后买入不增加该权益。应收不能用来接受买单。相同阶段同参数重放不改变账目，阶段冲突或提前付款原子拒绝；无自动定时付款。

每条经济journal有cash/units/receivables三种增量及余额，快照核对现金、lot份额、预留和应收身份。这里没有自动除息调价、权益估值、成本基础或总收益计算；不能把“确认应收”单独读作经济收益。合成交易价格也不是正式参考价。

## 三类公司行动仍不混用政策

`SyntheticAction`保留cash_distribution/share_conversion/share_split三种kind；即时cash_distribution是独立的旧合成夹具，不冒称上面的分阶段登记/到账。即时和分阶段事件不能复用同一个业务ID；不同ID代表不同显式事件，系统不能判断操作者是否用不同ID重复描述同一真实公告。

即时现金分配要求“前单位价值=后单位价值+每单位现金”。折算/拆分要求“前单位价值=比例×后单位价值”，并由每个事件显式选择exact/floor/ceil。舍入差以账户有符号现金补差平衡；不足现金拒绝。按账户总量舍入，内部lot先floor，余份归最晚解锁lot，可能保守延后可售量、不会提前解锁。

这不是2015尾份留基金或2022管理人补足的实际政策。未终结订单仍阻止`SyntheticAction`，有未付款分阶段权益时折算/拆分也直接拒绝，不默默调整权益、挂单或历史价格。

## 事件重放与恢复

[重放模块](<marketlab/synthetic_replay.py>)支持封闭的JSON友好envelope：`version/sequence/event_id/kind/payload`。新sequence必须从1连续递增；字段缺失/多余、错误类型、浮点金额、非有限金额、未知kind拒绝。Decimal用其标准字符串表示；参数仍由账户验证。

- exact旧envelope重放不推进状态；同ID不同内容/序号拒绝。下层成交ID和公司行动ID的幂等仍存在，不代表重复业务描述可自动识别。
- 每次先复制候选账户，命令成功才一起提交账户、序号和ID索引。失败后可用同一个未消费序号提交合法事件。
- checkpoint只含格式版本、初始化header、全部成功envelope、prefix SHA和snapshot SHA，不接受注入账户state。恢复先验证格式/哈希，再完整重放前缀并比较重建快照摘要；之后继续append。
- checkpoint可在测试中JSON往返，但**没有自动文件持久化、崩溃锁、并发事务或生产恢复服务**。事件及账户复制适合小型串行教学，不防巨量/递归输入。
- SHA只检测损坏或未同步改动，不是签名。能同时改内容和重算摘要的本地操作者仍可重写历史，不能宣称不可篡改审计。

## 验收与边界

第二阶段[历史报告](<runs/synthetic_account_20261021/REPORT.md>)保持原样；第三阶段的实际链、测试与保护文件见[结算实施报告](<runs/synthetic_settlement_20261021/REPORT.md>)。

新演示覆盖竞争现金预算、部分成交/取消、登记6份后卖出与后买、应收6不增加可用现金、提前付款拒绝、卖尽后延迟到账，以及逐步/整段/恢复执行一致。所有输入均生成，不消费行情预算。

尚未实现真实分红税、资金可取结算、券商费用/日历、真实基金对手方与参考价、多资产/保证金/卖空/撮合容量、持久事务或恶意本地代码沙箱。后续“策略优化”按用户选择仅形成[纯合成策略研究方案](<docs/SYNTHETIC_STRATEGY_RESEARCH_PLAN.md>)，本轮不运行参数搜索或真实行情策略。
