# 阶段 A：BaoStock 两只 ETF 本地日线审计

范围仅 `sh.510300`（沪深300ETF）和 `sh.510500`（中证500ETF），只读外部项目 `/Users/liuhongchuan/WorkBuddy/Action Price/pa_replay_project`，未修改其数据或代码。CSV 路径为 `data/ashare/daily/{raw,qfq,hfq}/{510300,510500}.csv`（此相对路径以外部项目为根）；六份文件均实际存在。`data/ashare/universe.json` 声明截止 2025-12-31、日频，BaoStock `adjustflag=1/2/3` 分别为 hfq/qfq/raw；`scripts/fetch_ashare.py` 的 `ADJ_FLAG` 及查询调用也一致。每份 CSV 均具有 `date,open,high,low,close,preclose,volume,amount,turn,tradestatus,pctChg` 等列。三种复权**不是同一数值序列**，不应把其中一种当作另外一种；交易日期序列各标的内部一致。

## 可用性及完整性

| 标的 | 每种复权行数 | 日期范围 | 独立日期检查 | 日历缺失（既有报告） | 停牌日 | 本地验证器 |
|---|---:|---|---|---|---|---|
| 510300 | 3307 | 2012-05-28—2025-12-31 | 升序、无重复、无无效日期/周末行 | 0 / 3307 | 0 | `ok=true`，54 处间隔 >4 个自然日警告 |
| 510500 | 3112 | 2013-03-15—2025-12-31 | 升序、无重复、无无效日期/周末行 | 0 / 3112 | 2015-04-13、04-14 两行 | `ok=true`，52 处间隔 >4 个自然日及 2 根停牌棒警告 |

以上六份均有 **OHLC 逻辑违规 0、OHLC 空/非正值 0、成交量/成交额空或负数 0、交易状态为 1 而量/额为零 0**。510500 两根 `tradestatus=0` 记录在三种复权中均存在，量和额均为 0，OHLC 均等于同一收盘价（raw 2.243）；不能将其计作正常可成交日。510300 2015-07-08 `pctChg=-10.0052%`，510500 2015-07-09 `pctChg=+10.0033%` 是绝对值最大单日源字段涨跌，不能仅据此断定行情异常。

现存 `data/ashare/validation_report.csv` 对六份文件均记为 `OK`、与上证指数交易日历缺失 0；此次未重新联网查询上证指数，故该缺失数字属于**既有验证结果**而非重新独立验证。可在不联网的本地文件间交叉核对：从 2013-03-15 起，两只 ETF raw 日期集合完全相同；三种复权的各标的日期序列亦完全相同。间隔 >4 自然日警告来自 `src/data/validation.py` 的简化假期启发式规则，不能据此判定交易日实际缺失；最大自然日间隔 11 日。`scripts/fetch_ashare.py:105-111` 在下载保存前会删除无效 OHLC/日期并按日去重，故本审计只证明**成品 CSV** 没有这些异常，不保证原始 BaoStock 应答从未有异常或删行。

## 指定窗口的复权断点 / 交易风险

仅审查 **2018—2021、2023、2024—2025** 三个窗口；**2022 整年事先排除**，不作该年无公司行动的结论。筛选使用 `abs(preclose / 上一 raw close - 1) > 0.5%`、`abs(qfq/raw 或 hfq/raw 因子单日变动) > 0.5%`，辅以 `abs(raw 收盘日变动)>12%`；这只是事件候选筛查，**价格阈值无法证明不存在分红、拆份或数据错误**。

| 标的/窗口 | 筛得候选日期 | 描述 |
|---|---|---|
| 510300 / 2018—2021 | 2018-01-23、2019-01-16、2019-12-11、2021-01-18 | raw `preclose` 相对前一收盘分别 -1.048%、-1.851%、-1.567%、-1.303%，qfq/hfq 对 raw 的比率有同步阶跃；与除权分红型断点相符，但未核验官方公告。 |
| 510300 / 2023 | 2023-01-16 | raw 前收差 -1.544%，qfq/raw +1.569%。 |
| 510300 / 2024—2025 | 2024-01-18、2025-06-18 | raw 前收差 -2.096%、-2.206%，qfq/raw +2.141%、+2.256%。 |
| 510500 / 2018—2021、2023 | 无上述阈值候选 | 只代表本次价格筛查未触发，**不代表无企业行动**。 |
| 510500 / 2024—2025 | **2024-05-17**、2025-01-16 | 前者 raw 前收差 -1.578%，qfq/raw 因子 -4.083%、hfq/raw 因子 **-67.378%**；后者 raw 前收差 -1.622%，两因子约 +1.65%。 |

**510500 2024-05-17 是阻断事项。** 前一天 raw 收盘 5.513，事件日 raw 开盘 5.439、收盘 5.504、当日 `preclose=5.426`、`pctChg=+1.4375%`，次日 raw 收盘 5.524。raw 开盘/收盘相对上日收盘分别约 -1.342%/-0.163%；成交量 515,166,666 对前日 238,365,319（2.16 倍），成交额 2,813,505,491 对前日 1,319,818,161（2.13 倍）。这组 raw 价量额**不支持将其描述为 raw 股价一夜跌至三分之一**。然而 hfq 收盘从 5.513 一夜跳至 1.79551488（约 -67.43%），qfq 收盘从 5.513 至 5.279277184（约 -4.24%）；当日两种复权和 raw 均保留相同成交量/额，三序列无法仅凭当前 CSV 确认正确的经济收益解释。此处不能擅称真实份额拆分，也不能擅称 BaoStock 必然有错；需查该基金官方公告、份额折算/分红及复权口径。**未解决之前，对包含 510500 该断点的 2024—2025 窗口 fail-closed；若要求两 ETF 均覆盖指定全部窗口，应中止该完整双 ETF 测试，而非悄悄将 qfq/hfq 拼入 raw 或隐去该事件。** 510300 raw 可作为明确标注除权分红断点的 price-only 观察序列；不可声称含现金分红总回报。**预先修订的测试分配**：2018—2021 训练与 2023 验证可保留两只 ETF 的 raw price-only 数据；2024—2025 测试只纳入 510300，510500 该窗口因上述质量阻断剔除（不是表现筛选）。若测试事先要求两 ETF 均覆盖测试窗，则完整双 ETF 测试中止，不可事后冒充已完成。510300 指定窗口原始日收盘最大绝对变动分别约 8.43%、2.89%、9.41%，七个候选的前收差仅约 1.05%—2.21%，三种序列在事件附近均保持价格尺度连续；**本地价格没有提示 1:3 等大幅份额拆分的证据**，但阈值或价格连续性不能证明从未有份额变更。未核官方公告/份额及申赎历史，不能断言无拆分或无其它企业行动。2022 始终排除。

## 证据指纹与可运行检查

六份 CSV SHA-256（便于识别本次检查的具体数据版本）：

| 标的 | raw | qfq | hfq |
|---|---|---|---|
| 510300 | `a64a1cab8c7281fffbb7a2488be6fb8c62c4ee66ea85163f0812e0764974e2b8` | `431edba222a503c96096585b8c629e96ac9b53aebab0caac3255be426acf465e` | `075d27af661e1b05bcb7e5d87aee85bd8e85e062e0b550d1d785e62be6507529` |
| 510500 | `41d27d0e52fbe251ac060491a889a594954750f0dfe81def23a467fcfbd22458` | `c4c878e364a827bff1fb429102bb4cdec7683b35f7b00d0e8df848eb01e0a728` | `cedaedbb714b992b253e320b5fee179958212967ebf37ee2f0809e73033600b4` |

下面的命令只读外部 CSV，直接调用**现有** `src/data/validation.py:validate_bars`，额外输出日期/价量检查及指定窗口的候选断点；下方命令已在所列虚拟环境**原样执行，退出码 0**，六份 `validate_bars` 均为 `ok=True`，十二个候选日期/窗口输出与上表一致。`scripts/validate_data.py` 的 `main()` 会写入外部 `data/ashare/validation_report.csv` 且遍历其它股票，因此**没有直接执行**，也没有改动外部数据。既有报告只作交叉佐证。

```bash
ROOT='/Users/liuhongchuan/WorkBuddy/Action Price/pa_replay_project'
PYTHONDONTWRITEBYTECODE=1 "$ROOT/.venv/bin/python" - "$ROOT" <<'PY'
import importlib.util, sys
from pathlib import Path
import pandas as pd
root = Path(sys.argv[1]); daily = root/'data/ashare/daily'
spec = importlib.util.spec_from_file_location('validation', root/'src/data/validation.py')
validation = importlib.util.module_from_spec(spec); spec.loader.exec_module(validation)
for symbol in ('510300', '510500'):
    frames = {}
    for adjust in ('raw', 'qfq', 'hfq'):
        df = pd.read_csv(daily/adjust/f'{symbol}.csv'); frames[adjust] = df
        dt = pd.to_datetime(df.date, errors='coerce')
        check = validation.validate_bars(df.assign(datetime=dt, timeframe='d', is_suspended=df.tradestatus.eq(0)))
        bad = (df.high < df[['open', 'close', 'low']].max(axis=1)) | (df.low > df[['open', 'close']].min(axis=1))
        print(symbol, adjust, len(df), df.date.iloc[0], df.date.iloc[-1], 'validation=', check,
              'bad_ohlc=', int(bad.sum()), 'bad_dates=', int(dt.isna().sum()),
              'duplicates=', int(df.date.duplicated().sum()),
              'bad_price=', int(df[['open','high','low','close']].le(0).any(axis=1).sum()),
              'null_ohlc=', int(df[['open','high','low','close']].isna().any(axis=1).sum()),
              'negative_volume=', int(df.volume.lt(0).sum()))
    raw, q, h = (frames[a].set_index('date') for a in ('raw','qfq','hfq'))
    assert raw.index.equals(q.index) and raw.index.equals(h.index)
    disc = raw.preclose.div(raw.close.shift()).sub(1).abs()
    jump_q = q.close.div(raw.close).pct_change().abs()
    jump_h = h.close.div(raw.close).pct_change().abs()
    for first, last in (('2018-01-01','2021-12-31'),('2023-01-01','2023-12-31'),('2024-01-01','2025-12-31')):
        trigger = (disc.gt(.005) | jump_q.gt(.005) | jump_h.gt(.005) |
                   raw.close.pct_change().abs().gt(.12)).loc[first:last]
        print(symbol, first, last, 'candidate_dates=', list(trigger.index[trigger]))
PY
```

限制：未联网复核交易日历或核验基金公告/官方公司行动；无法从本地 CSV 单独定性 510500 的 2024-05-17 复权断点，也未检查 2022 是否有企业行动。以上均仅为数据质量/适用性审计，不是收益或回测结论。
