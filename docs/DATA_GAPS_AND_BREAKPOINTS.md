# 数据缺口清单与下一轮断点（2026-10-20）

本轮实际执行的数据工程结果。**没有生成任何策略历史绩效。**

## 一、本轮实际取得的数据

| 目录 | 序列 | 起止 | 行数 | 状态 |
|---|---|---|---|---|
| `data/archive_benchmark/CSI300沪深300/` | 沪深300 指数 | 2005-01-04..2025-12-31 | 5,101 | 逐字节复核通过 |
| `data/archive_benchmark/CSI500中证500/` | 中证500 指数 | 2005-01-04..2025-12-31 | 5,101 | 逐字节复核通过 |
| `data/archive_benchmark/CN10Y中国国债10年/` | 中国 10Y 国债收益率 | 2005-01-04..2025-12-31 | 5,252 | 逐字节复核通过 |
| `data/archive_benchmark/US10Y美国国债10年/` | 美国 10Y 国债收益率 | 2005-01-03..2025-12-31 | 5,253 | 逐字节复核通过 |

合计新增 **4 个快照 / 20,707 行**。每个目录含 `bars.json`、`data_access_consent.json`、
`archive-<名称>.csv`（原件字节）与 `manifest.json`（原始与标准化双 SHA-256）。

已有的 2 个腾讯 ETF 快照（`data/tencent/sh510300|sh510500`，各 1,942 行）未重复下载，
本轮只做了复核。全部 6 个快照的矩阵见 `runs/COVERAGE_MATRIX.json`。

## 二、未能取得的数据与原因

| 缺口 | 阻断原因 | 下次可试 |
|---|---|---|
| 510300/510500 成交额字段 | 腾讯 `fqkline` 只返回 日期/开/收/高/低/量，**无成交额**；东财有但未获授权 | 需授权后改用东财或交易所 |
| 510300/510500 官方前收盘/除权参考价 | 交易所历史行情产品需签约（SSEINFO Level-1 约 3 万元/年，2021-12-23 口径） | 需采购决策 |
| USDCNY、WTI 序列 | 源数据 OHLC 不自洽（328 / 26 行 `Close` 越界） | 换源重取，或接受仅用 `Close` 并登记 |
| 中国宏观（GDP/CPI/PPI/PMI/社融/M2） | 统计局 `data.stats.gov.cn` 对本机 IP 返回 403 WAF 拦截 | 需换网络环境或取得接口授权 |
| 全球宏观 vintage（FRED/ALFRED） | `api.stlouisfed.org` 可用但缺 key；`fred.stlouisfed.org`/`fredaccount.stlouisfed.org` 在本机 TLS 后永不返回，网页登录取 key 无法由程序完成（详见 `docs/DATA_EXTENSION_ROUND.md`） | 操作者浏览器内自助创建 key 后交给本机 |
| 期货逐合约长历史 | 上期所/郑商所/中金所官方日文件可逐日取（见 `docs/DATA_EXTENSION_ROUND.md`），大商所 `dayQuotesCh` 返回 HTTP 412 | 交易所需按日抓取；大商所需换路径或授权 |
| A 股 5,767 只的完整质量审计 | 归档内部源混乱（sina/sina-bj/tencent 混用），全部 qfq；逐只导入成本高且不解决 ETF 缺口 | 按需单只导入（`fetch --source archive --symbol 000027`） |
| 分钟数据 | 无任何已授权的分钟源 | 需授权 |

## 三、下一轮断点

1. 若用户提供统计局或 FRED 的可用凭据，直接接 `marketlab` 采集并登记 vintage 字段
   （观察期 / 首发日 / 获取时间 / 修订版本必须分列）。
2. 若用户提供 ETF 第二源（文件或授权），用 `reconcile --primary ... --secondary ...`
   做首次真实交叉核对；在此之前不产生任何绩效结论。
3. 企业行动账本已具备现金通道与“仅拆分复权”价格序列（`split_adjust_bars`，仅合成测试，非总收益），2015年份额折算（`share_conversion`，截断、单一分区）已纳入同一序列，同样仅合成测试；仍缺官方参考价、真实数据验证、冻结/解冻/质押分区建模与券商成本基础；
   真实发行人事件未经单独 VALIDATION 授权，仍不导入。

## 四、明确没有做的事

- 未安装 AKShare（钉住版本 1.19.1 未验证安装行为）。
- 未调用任何需要授权的行情写入。
- 未绕过任何 403/验证码/登录。
- 未运行回测、参数优化、模拟交易、实盘。
- 未调度任何后台采集进程；本轮所有采集都是一次性前台执行。

- 510500 2019-2021 现金分红核查（2026-10-26）：南方基金 FY2020/FY2021 年报明确 2018-2021 未进行利润分配（证据哈希与引文见 docs/PRICE_FORMATION_SENSITIVITY_20261026.md 附录）；候选文件 `data/actions/issuer_events_510500_2019_2021_candidate.json` 仅记录负结果，未并入 `issuer_events.json`。FY2021 为东方财富镜像，FY2019 年报与上交所原件未取得。

- 2026-10-26 并入（负证据，经所有者批准 [pt10u]）：`data/actions/issuer_events.json` 仅新增非事件元数据块 `negative_evidence`（sh510500，窗口 2019-01-02..2021-12-31，`no_cash_distribution`，来源等级 `manager_annual_report_single_source`，四份已归档年报及引文）并更新 `coverage_gaps` 中关于 2015 份额折算的一行；`events`、`status`（`ISSUER_NOTICES_ARCHIVED_NOT_LEDGER_READY`）、`not_for_backtest_until_complete=true` 未变。`issuer_event_gaps.json` 仅在 `limitations` 追加一条，未增加 resolved/gap 条目。
  - `issuer_events.json` sha256：旧 `ee51a32021f7e93dc15463dec5d0e81b688c9911334da34d31c03fe2510c17fd` → 新 `95f947e3b43a9bf21d795b9656e71ece07122b205c048636e5bc3224e4d03410`；备份 `data/actions/backups/issuer_events.pre-merge-20261026.json`（与旧文件逐字节一致）。
  - `issuer_event_gaps.json` sha256：旧 `2b800097e2f279bcbcd8a130712432632e5277ad32ab6898fdf7549d34766b8f` → 新 `459c64a0e6cc6b041885b9527bf9aacfdf91760b704de7c36f0364ebcbb7dd42`；备份 `data/actions/backups/issuer_event_gaps.pre-merge-20261026.json`。
  - 历史记录中固定了旧哈希（未改动、也不应改动）：`runs/` 与 `.marketlab/state/history/artifacts/` 下的各 BASELINE/CORPORATE_ACTIONS/COMPANY_ACTION 等快照（如 `runs/data_v2/CORPORATE_ACTIONS.json` 的 `source_sha256`），以及 `docs/PRICE_FORMATION_SENSITIVITY_20261026.json`（基线运行输入哈希）。`config/` 同意哈希与 `marketlab/`、`tests/` 均未引用这两个文件的哈希。
