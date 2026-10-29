# MarketLab 自主研究闭环 V1：实际执行与验收记录（2026-10-24）

## 官方事件核查与继续阻断

南方基金 [2024-05-10 原始 PDF（第 2 页）](https://www.nffund.com/main/files/2024/05/09/446881768060.pdf)确认 510500 每 10 份分红 0.8700 元、05-16 登记、05-17 除息、05-22 发放；[上交所公告](https://www.sse.com.cn/assortment/options/disclo/update/c/c_20240510_10754204.shtml)佐证除息。BaoStock raw 上日 close 5.513 减每份 0.087 恰等于当日 preclose 5.426，故 raw 参考价断点是**已确认的现金除息**，不是证实一夜 1:3 拆份；但 qfq/hfq 当日 close 5.279277184/1.79551488 的断点**不能仅由这笔分红解释**。未获取 BaoStock 复权计算规则及份额变更明细，不能声称排除了其它同日行动。原预注册 510500 的 2024—2025 绩效测试阻断不解除，不能事后静默纳回；证据及三序列邻近日行详见 [510500_CORPORATE_ACTION_REVIEW.md](510500_CORPORATE_ACTION_REVIEW.md)。没有修改外部 CSV。

## 可运行实现与权限边界

- `marketlab/research_orchestrator.py`：SQLite 持久任务、ID 幂等提交、依赖检查、优先级、租约令牌防抢占、任务级阻断而非全队停机、有限重试（上限 5）、暂停/检查点/恢复、状态变更事件。复用旧 `marketlab/core.py:TaskStore` 的 SQLite 事务/租约约束思想；未直接复用其旧任务类型和旧授权硬编码，以免错误授权新任务。SQLite 队列是本地可信操作者环境，不是远程认证/分布式执行服务。
- `marketlab/research_permissions.py` + `config/research_authorization.autonomous_v1.json`：每任务核对既有 BaoStock 同意记录与新的本地任务授予；验证 provider、标的、日期、目的及两份授权指纹。2022/已揭盲 2024—2025 不作为新绩效研究窗口；`510500_test_quality_release` 独立因复权不明被阻断。网络行情采集、再分发、模拟/真实下单均不授权。官方公开文档检索不等于扩大 BaoStock 行情的许可。既有老授权文件未修改；授权记录仍是操作人声明，不等于供应商许可审查。
- `marketlab/research_memory.py`：SQLite 不可变、按研究 ID 幂等存储，持久保存数据版本与来源、假设、方法/参数、完整结果、单独的确定性检查及限制、失败原因、后续建议、代码/数据 SHA-256 和权限快照。`marketlab/research_tasks.py` 只分析旧验证期；`marketlab/autonomous_research.py:ResearchDirector` 先读取已有官方与研究记录，按首项结果中的推荐再创建依赖首项的下一任务。不靠模型自行编造数据或调用未知工具，独立评价是**程序断言**，不是外部盲审。
- CLI `python3 -m marketlab.autonomous_research`：`run` 自动初始化、决定任务并连续执行至无可执行项；同一 `--state` 再运行即从持久队列和研究记忆恢复。`status`、`enqueue`、`pause --task-id`、`resume --task-id`、`unblock --task-id` 提供管理入口。`unblock` 不会跳过再次执行时的权限检查。更高级权限、系统定时唤醒或外部联网抓取器不在 V1 中。

## 一次命令、两个真实研究任务

从仓库根目录实际运行（退出 0）：

```bash
python3 -m marketlab.autonomous_research run \
  --state runs/autonomous_research_v1_verified_20261024 \
  --data-root '/Users/liuhongchuan/WorkBuddy/Action Price/pa_replay_project/data/ashare'
```

状态：官方复核从本地审计文档入 Research Memory；最高优先级的 `510500_test_quality_release` 首先返回 `adjustment_method_unresolved_test_remains_frozen` 并被独立阻断；系统继续执行下面两项**真正读取冻结原始 ETF CSV/历史研究结果的**任务。第一项完成后，程序检查两标的各 >200 个交易日及 ≥3 次观察、向后 10 日平均收盘回报均负且正收益占比均小于 50%；**只有检查通过时**把成本敏感性写入 `recommendations`，Research Director 才自主创建第二项，数据库依赖字段保存第一个任务 ID。检查未通过时不会自动运行成本任务。没有用户逐步发送“继续”。输入完整原始 CSV 仍会为 SHA-256 完整性校验读取全部字节，历史 `result.json` 也包含已揭盲测试指标；**本轮新指标只从 2023 行/验证子树计算**，不能声称程序从未读取 2024—2025 字节。

1. `validation_regime_diagnosis`（2023 验证期，只做失效诊断）：固定过去 20 日收盘突破、向后观察 10 个收盘，不据此前瞻值生成交易。510300 共 **9 次**突破观察，后 10 日平均价格变动 **-2.255%**、正收益比例 **22.22%**；510500 共 **13 次**，分别 **-1.761%**、**15.38%**。其中连续日观察相互重叠，**不是 9/13 笔独立成交或因果检验**。与存档原始基准 2023 的 -4.42%/-13.56% 仅作弱势市场诊断，不视为新样本外结果。
2. `validation_cost_sensitivity`（由上一步记录推荐后自动启动）：固定原始 20/10/20 策略，仅对 **2023 验证期**改变单边滑点 0/5/10 bps，不搜索策略参数；佣金率 0.03%、最低 5 元。按 510300 / 510500 顺序，净价格回报在 0 bps 为 **-4.15% / -13.16%**，5 bps 为 **-4.42% / -13.56%**，10 bps 为 **-4.69% / -13.96%**。单边滑点增加对应净回报单调下降的独立程序检查通过。旧基准的 5 bps 值精确复现，但本任务研究的是交易假设的敏感性，不重选旧测试期或比较新样本外表现。

队列与完整事件、检查点和执行结果在 `runs/autonomous_research_v1_verified_20261024/queue.sqlite3` 及 `last_run.json`；三项研究（含官方复核）的历史在 `memory.sqlite3` 和 `last_run.json`，两份逐项假设/设计/指纹/数据结果在 `artifacts/validation-regime-v1.json`、`artifacts/validation-cost-v1.json`。每项记录的 `tool_calls` 列出关键本地函数调用及描述性计算/读取步骤（不是完整操作系统调用追踪）；SQLite `research_events` 保存 `created → permission_decision → blocked/claimed → completed` 的时间和任务 ID。首次命令的输出 `completed_this_call` 含连续两项；用同一命令重复运行结果为空列表，原两任务保持完成、阻断任务仍阻断，证明可从既有状态恢复且不重复执行。这不是声明后台计划任务会自动定时重启。开发期间的首轮状态保留在 `runs/autonomous_research_v1_20261024/`；在独立审阅指出“推荐未受结果约束”后修正代码并以新的 `..._verified_20261024/` 独立重跑，**以本报告所指向的 verified 状态和指纹为最终验收依据，不混用两轮产物**。

## 失败、恢复与测试

`python3 -m unittest discover -s tests`：**420 tests，OK**；`python3 -m pytest -q tests/test_research_orchestrator.py tests/test_research_permissions.py tests/test_research_memory.py tests/test_autonomous_research.py`：聚焦测试覆盖权限隔离、任务依赖和优先级、重复提交、有限重试、暂停/恢复/检查点、进程中断后租约过期恢复与陈旧 token 隔离、SQLite 重启后一次暂态 `OSError` 的第二次成功且无双重完成。真实两项研究本次无处理器失败；**故障恢复测试是受控注入，不伪称为真实数据故障**。普通处理器异常记录并在预算内重试；`KeyboardInterrupt` 留下 running 租约，过期后可重新 claim，不能由旧 token 覆盖新结果。

## 下一轮自动入口与尚需解决的问题

再次运行上面 `run --state` 命令先加载历史队列/记忆；此轮既定两项已完成，不会虚构第三项或在已揭盲 2024—2025 优化。后续须获取 BaoStock 对此数据版本 qfq/hfq 因子的正式说明和基金份额明细，单独预注册 **raw price-only** 或含真实现金分红的核算口径及**新独立窗口**，核验全时间窗交易日历、除息成交可行性和单边成本。此前不得解除 510500 测试阻断，不能将这次 2023 二次分析包装为新的样本外证据。V1 是手动调用即可无人干预跑完队列的本地离线闭环，**不是常驻守护进程或自主交易平台**。
