# BaoStock日线学习框架

用户已选择：停止跨源核对，以BaoStock作为当前学习数据源。第一版仅两只ETF，不是原系统一的期货系统，也不是原系统二的宏观预期差系统。

## 已批准范围

[独立限定授权](<config/data_access_consent.baostock_system_learning_20261021.json>)覆盖`sh.510300`、`sh.510500`，2018-01-01至2025-12-31、日线、请求`adjustflag=3`未复权；每标的最多一次历史查询，不重试、不自动分页扩窗、不回退其他供应商。用途仅个人非商业本地学习和系统开发，不外发逐行行情、不再分发。旧全局pending和旧授权不变。

原始响应字段保留`date,code,open,high,low,close,preclose,volume,amount`；六字段bars是原件的派生读取视图，保留原响应和SHA。SDK返回的是已解码字段/行，不把它称为原始网络字节。成交量保留源值；ETF单位、上游血缘或服务端复权标识不明确时继续标未知，不阻止已批准的学习用途，也不冒充性能验收。

## 第二阶段：纯合成账户与执行

已新增策略无关的订单、持仓、现金、费用与三类公司行动事件。`study-account-demo`只执行虚构`SYNTH.*`资产的完整合成链，不读取本页的真实ETF快照，也不调用20/10教学策略。规则、会计恒等式、事件舍入与未实现事项见[纯合成账户说明](<docs/SYNTHETIC_ACCOUNT.md>)。

```bash
python3 -B -m marketlab.cli study-account-demo
```

下列“第一版”说明为策略教学片段的边界，不将20/10规则升级为已确定交易策略；新执行层不依赖它。

## 第一版能做什么

1. [采集适配器](<marketlab/baostock_source.py>)先检查独立授权、固定窗口和预算，预算占位后才登录/查询；输出标准manifest、原件、bars、授权副本和哈希。改变输出路径不会重置预算。
2. [学习入口](<marketlab/learning.py>)经现有`load_snapshot`权限及哈希检查，输出数据日期、行数、哈希与限制。**不会把真实bars交给策略、不会输出逐行行情。**
3. 策略教学接口`training_decision(history, *, holding=False)`只在合成例子/测试中使用：当前close严格超过此前20个close则ENTRY_EXAMPLE；已有持仓且close严格低于此前10个low则EXIT_EXAMPLE；否则等待/持有；少于21行预热。当前行不进入历史通道。未来成交应从下一交易时点建模，本轮没有模拟成交。

它只是既有ETF工程基线中的通道片段，不包含完整持仓天数退出、资金账户、费用、止损/加仓、订单或券商接口；不宣称已经实现完整交易系统。

## 现在可直接运行

以下两个本地检查不新增行情请求，可重复执行；只打印元数据。

```bash
python3 -B -m marketlab.cli study-data \
  --snapshot data/baostock/sh510300/system-learning-2018-2025 \
  --consent config/data_access_consent.baostock_system_learning_20261021.json
python3 -B -m marketlab.cli study-data \
  --snapshot data/baostock/sh510500/system-learning-2018-2025 \
  --consent config/data_access_consent.baostock_system_learning_20261021.json
python3 -B -m marketlab.cli study-demo
python3 -B -m unittest discover -s tests -v
```

采集入口为`fetch --source baostock --symbol sh.510300 --start 2018-01-01 --end 2025-12-31 --output <新目录>`（510500同理）。首次实际采集后预算已用，**不要为重复下载换目录、删预算或运行采集命令**；失败也不会自动恢复额度。未来扩大标的/窗口或重试必须获得新的明确授权。

## 学习顺序与边界

- 先读manifest和合成例，理解“历史数据→当前收盘教学判断→下一交易时点”的时间顺序；通过`tests/test_learning.py`修改合成数据观察边界，不运行真实行情策略。
- 订单/持仓/现金/费用和公司行动已建为[纯合成账户](<docs/SYNTHETIC_ACCOUNT.md>)；新增`study-settlement-demo`只用虚构事件演示现金/份额预留、登记→应收→到账及checkpoint恢复，不读取上述真实行情。学习搭建不等于授权回测，更不等于可下单。
- 真正历史回测需另行启用阶段并明确公司行动、成本和成交规则，不能把该数据直接接旧回测命令绕过研究授权。510500在2022年拆分的原始价存在价格尺度跳变，现金分配也未自动复权；本轮不计算真实收益、策略信号或绩效。
- 不再要求先做跨源核对才可学习；没有核验的独立性/正式参考价等限制保留，不伪装已解决。
- 保留截止登记为2027-12-31（现有契约按UTC、不含截止当天）；到期门禁拒绝访问，**没有自动删除机制，需人工或另行批准清理**。

本轮实际采集元数据、测试与修改清单见[实施报告](<runs/baostock_system_learning_20261021/REPORT.md>)。
