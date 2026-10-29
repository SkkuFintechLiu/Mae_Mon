# MarketLab 数据扩展：本轮（2026-10-20 起）实际取得与未取得

上一轮代码已冻结为 **DATA_V2_BASELINE**（`contracts.py` 五态生命周期、`coverage.py`、
`data_v2.py` 生成器）。本轮只做数据源真实性、授权与历史覆盖扩展，**没有产生任何绩效结论**。

## 一、新增原始文件与覆盖

| 数据 | 位置 | 新增量 | 状态 |
|---|---|---|---|
| 上期所逐合约日行情（试点） | 见下"期货"一节 | 见验收数字 | 逐日校验通过 |
| ETF 成交量派生（统一为股） | `data/tencent/*/volume_shares.json`、`data/sina/*/volume_shares.json` | 4 个派生文件 | 不改原件，可回溯 |

本轮没有重新下载任何已有快照；腾讯 ETF、新浪 ETF、世行 GDP、交易所单日快照、
归档基准序列的原件与哈希均保持不变。

## 二、四个状态模型（用户 m04493 第一点）

`contracts.py` 已按证据强度分级，`RESEARCH_ELIGIBLE` 保留为 `PERFORMANCE_ELIGIBLE` 的兼容别名：

| 状态 | 需要什么 | 允许的用途 |
|---|---|---|
| `QUALITY_CHECKED` | 抓到 + 结构/数值校验通过 | 质量检查、描述性观察 |
| `LICENSED_RESEARCH` | 再加本地用途授权 granted | 授权与阶段范围内的研究 |
| `CROSS_VERIFIED` | 再加真正独立第二来源交叉核验 | 需要独立核验的研究 |
| `PERFORMANCE_ELIGIBLE` | 再加公司行动、时间版本、阶段权限 | 绩效验证 |

现有 12 个快照停在 `LICENSED_RESEARCH` 或更低：有表述为操作者断言的本地存储与研究用途，
**没有**任何一项拿到"真正独立第二来源"，因此没有任何一项进入 `CROSS_VERIFIED` 及以上。

## 三、ETF 成交量口径（用户 m04493 第二点）

- 腾讯与新浪在 510300/510500 的 831 个共同交易日上 open/high/low/close **逐日完全一致**。
- 成交量：腾讯以"手"计、新浪以"股"计（比值 100）。已在 manifest 中登记**原始单位**，
  并写出派生文件 `volume_shares.json`（原始 `bars.json` 与 `bars_sha256` 不动）。
- 统一为股后仍**不是逐日完全一致**：

| ETF | 共同交易日 | 完全一致 | 最大相对差 |
|---|---|---|---|
| 510300 | 831 | 43 | 2.73e-07 |
| 510500 | 831 | 14 | 6.81e-07 |

差异极小但存在，因此**不能**由"价格完全一致"推断两家底层数据处理完全相同；
独立性继续标记为未确认，两个来源仍属同一报价转发族。

## 四、期货逐合约历史

- 新增 `fetch --source index-official --venue {cffex,shfe,czce} --start --end` 的逐日遍历
  （`exchange_days.walk`）：逐日取官方文件、逐日落盘原件 + `bars.json` + manifest，
  已存在且已校验的日期跳过；**当日无官方文件只说明无数据，不推断休市**，缺口按日列出待与交易所日历核对。
- 解析层新增两个真实修复：SHFE 2018 年文件没有 `PRODUCTCLASS` 字段（该字段是后来才加的，
  原解析器把所有 2018 年交易日判为"缺字段"而丢失）；`nrefp/efp` 等交易所自建非合约行
  （`PRODUCTCLASS` 5/6）带成交量但无持仓，已排除。SHFE 品种代码校验收紧为"2-3 位小写字母数字"。
- 逐日遍历只在有官方文件时才创建目录，缺口日不留下空目录。
- `marketlab/futures_history.py` 对已归档的逐日文件重新校验（bars 哈希、原始文件哈希、
  行数、日期一致性）后按合约统计交易日数；**不拼接连续合约、不填补缺失日、不推断换月规则**。

验收数字见 `runs/DATA_EXTENSION_ACCEPTANCE.md`。

## 五、宏观历史版本（FRED/ALFRED）

- 新增 `marketlab/fred_source.py`：钉死 `output_type=1`（观测级 realtime 起止），
  支持 `realtime_start/realtime_end` 取单个 vintage；原始 payload 逐字节归档，
  `"."` 缺失值保留为 `null` 不填补；**API Key 不写入任何快照或 manifest**
  （已由测试断言），URL 记录为不含 key 的可复核形式。
- `config/data_access_consent.fred.json`：符号白名单 8 个系列，本地存储+派生研究用途，
  明确写明"操作者断言、系列级权利未核实、禁止再分发"。
- **阻塞**：`api.stlouisfed.org` 对本机返回
  `{"error_code":400,"error_message":"Bad Request.  Variable api_key is not set..."}`，
  说明 API 本身可用、只缺 key；而 `fred.stlouisfed.org` / `fredaccount.stlouisfed.org`
  在采集侧 TLS 握手成功但**永不返回内容**（15 秒超时，多次复测一致）。
  因此"网页登录→创建 key→Duo 验证"这一步无法由采集程序完成，必须由操作者在浏览器中完成。
- 未使用用户提供的学校账号密码：任何凭据都不写入文件或日志；该密码已出现在对话记录中，
  建议更换。

## 六、仍未解决

- 510300/510500 2018–2025 的**独立官方或可授权**价格源：仍无。SSEINFO 历史行情需签约
  （Level-1 约 3 万元/年，2021-12-23 口径），且条款禁止转发与转存。
- 510500 2022-08-26 拆分的**官方参考价**：仍无；现有 6.3035298 只是按公告比例算出的理论除权价。
- 逐供应商"允许哪些本地研究用途"的书面依据：目前全部是操作者断言。
- 交易所公开页面的再分发权：无书面许可。
- 新闻/产业可追溯事件库：本轮未开始。
- 中国宏观：统计局对本机 IP 返回 403，未绕过。
