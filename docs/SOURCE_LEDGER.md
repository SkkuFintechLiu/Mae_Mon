# 数据来源与许可证登记（2026-10-20 实测）

**口径：** "代码许可证"与"底层数据许可"分开登记。GitHub 上的 MIT/Apache 只覆盖代码，
不覆盖其调用的行情数据。本表只记录本轮**实际访问并验证**的内容，未验证的一律留空并写明原因。

## 一、GitHub 项目核实结果（GitHub API 实测）

| 项目 | 仓库 | 代码许可证 | 最近推送 | 评级 |
|---|---|---|---|---|
| AKShare | `akfamily/akshare` | MIT | 2026-10-14 | 活跃；代码 MIT 已确认 |
| baostock | 官方仓库在 GitHub **不存在**（`baostock/baostock` 404），PyPI `baostock 0.9.4`，license 字段为 BSD | — | — | 仅 PyPI 可得，无公开源码仓库可核 |
| tushare | `waditu/tushare` | BSD-3-Clause | 2024-03-13 | 代码活跃度低（近两年半无推送）；PyPI 1.4.29 |
| OpenBB | `OpenBB-finance/OpenBB` 现重定向至 `openbq-org/OpenBB` | Apache-2.0（LICENSE 原文确认） | 2026-10-18 | 活跃 |
| fredapi | `mortada/fredapi` | Apache-2.0 | 2026-01-28 | 活跃；需 FRED API Key |
| pyfredapi | `gw-moore/pyfredapi` | MIT | 2026-02-23 | 活跃；需 FRED API Key |

**注意：** 用户任务清单里给出的 `baostock/baostock`、`tushare-org/tushare`、
`OpenBB-finance/OpenBB`(未重定向) 三个路径中，前两个返回 404，第三个重定向。以上为实测更正。

## 二、底层数据提供方（实测确认）

| 来源 | 真实上游 | 取证方式 | 授权状态 |
|---|---|---|---|
| AKShare `fund_etf_hist_em` | `https://push2his.eastmoney.com/api/qt/stock/kline/get`（带 `fqt` 复权参数） | 读 master 分支源码 `akshare/fund/fund_etf_em.py:263` | **未授权**：东方财富协议要求交易所事先书面同意 |
| AKShare `stock_zh_a_daily(sina)` | 新浪 `hq.sinajs.cn` | 归档 manifest 自述 | 未授权 |
| AKShare `stock_zh_a_hist_tx(tencent)` | 腾讯 `web.ifzq.gtimg.cn` | 归档 manifest 自述 | 未授权 |
| MarketLab ETF 快照 | 腾讯 `web.ifzq.gtimg.cn/appstock/app/fqkline/get` | 仓库内 manifest | 未授权（延续既有 pending 状态） |
| 第三方归档 benchmark | 不明（`_build_log.json` 含 `yf-fail` 记录，混用多源） | 归档自述 | 未核实 |

## 三、实际可访问性探测（HTTP 实测）

| 端点 | 结果 | 结论 |
|---|---|---|
| `api.github.com` | 200 | 可用 |
| `web.ifzq.gtimg.cn`（腾讯日线） | 200 | 可用，但未获授权不得写入 |
| `data.stats.gov.cn/easyquery.htm` | **403**（WAF `UrlACL` 拦截本机 IP 58.140.193.205） | 路径不可用；未尝试绕过 |
| `api.stlouisfed.org`（FRED） | 400 `Variable api_key is not set` | 需 API Key，登记为 `credential_required` |
| `datacenter-web.eastmoney.com`（东财宏观） | 200 | 可用，但属东财转发族，非独立源 |
| `query.sse.com.cn` ETF 列表 | 200（924 只） | 可用；仅含 代码/名称/成交额/类型，无历史 |
| `www.szse.cn/api/report` | 连接被重置 | 不可用 |
| `www.chinamoney.com.cn` | 403 | 不可用 |
| `www.shfe.com.cn` | 连接超时 | 不可用 |
| `www.pbc.gov.cn` / `www.safe.gov.cn` | 200（仅网页） | 有页面，无已核实的批量接口 |

**对 403/超时的处理：** 未尝试更换 UA 以外的任何绕过手段；统计局、交易所的访问控制按"不得绕过反爬"的约定直接放弃，只记录结论。

## 四、按用途分层的权限

`marketlab/data_authorization.py` 的 `permitted_purposes` 枚举固定为
`local_historical_research` / `derived_historical_use` / `source_reconciliation` / `isolated_x1_review`。
用户本轮定义的 `public_source_discovery`、`public_metadata_read`、`permitted_raw_download`、
`local_data_storage`、`data_normalization`、`data_quality_audit`、`data_catalog_update`
**目前没有对应的代码级枚举**。按"不得自动把 pending/deny 改为 granted"的要求，
本轮没有扩展该枚举，也没有为任何真实来源签发同意文件——只新增了一个
`config/data_access_consent.local_archive.json`，范围严格限定为第三方归档的**本地读取**，
并显式写明上游权利未核实。

## 五、结论

- 没有任何来源取得供应商或交易所的书面授权。
- 腾讯与东方财富按"免费网页转发族"归并，互为同一血缘，**不构成独立第二源**。
- 第三方 A 股归档的上游未记录，也不构成独立第二源。
