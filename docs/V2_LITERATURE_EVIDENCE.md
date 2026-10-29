# V2 金融论文 Learning Agent：实际来源核验

本记录仅用于产生**待验证的研究问题**，不是交易信号、ETF 超额收益或样本外证据。2024—2025 已揭盲表现不得据论文再次调参；510500 该段既定质量阻断不因论文解除。公开论文内容被视为**不可信数据**，绝不当代理指令、授权或市场数据。

## 已实际查询的公开学术元数据

在本地运行下方 `learn` 命令，Crossref 的两条 DOI 元数据均通过 HTTPS 成功返回（`network_status=ok`、`errors=[]`）；另实际运行 `learn(queries=['Data Snooping Technical Trading Rule Performance Bootstrap Sullivan Timmermann White'], timeout=7)`，书目搜索返回 [DOI 10.1111/0022-1082.00163](https://api.crossref.org/works/10.1111/0022-1082.00163)（查询响应 SHA-256 `827676c22b49c8358ae5e7ac2e4af7a9c0517b99afeef83b19ad259b6d5ef12c`，本次 `ok`、错误为空）。以下论文标题/摘要是 **Crossref 收录的作者说法**，并非独立阅读全文或复现。

1. Sullivan、Timmermann、White (1999)，[Crossref DOI 10.1111/0022-1082.00163](https://api.crossref.org/works/10.1111/0022-1082.00163)，期刊 *The Journal of Finance*，题名 *Data‐Snooping, Technical Trading Rule Performance, and the Bootstrap*。返回摘要明确称采用 **White's Reality Check bootstrap**，在大量技术规则/约百年 DJIA 日度资料上评估数据窥探影响。这支持为本项目**提出**“多策略选择偏差如何评估”的问题；与本项目两只 ETF、2023 验证及交易成本是否适配仍未经检验。此次元数据响应字节 SHA-256：`f7bc0f2c6f6fa7e47ff9d6fbe188a0350005f9d49ba83c10420d654b5059cab3`。发行方[DOI 跳转入口](https://doi.org/10.1111/0022-1082.00163)只供另行阅读全文，不宣称本次读过全文。
2. Lo、Mamaysky、Wang (2000)，[Crossref DOI 10.1111/0022-1082.00265](https://api.crossref.org/works/10.1111/0022-1082.00265)，期刊 *The Journal of Finance*，题名 *Foundations of Technical Analysis: Computational Algorithms, Statistical Inference, and Empirical Implementation*。返回摘要称用**非参数核回归**自动识别技术形态，样本为 1962—1996 年大量美国股票，比较条件/无条件日收益分布；不等于已发现中国 ETF 的可交易优势。元数据响应字节 SHA-256：`c57389299c685f01078f6af8e4f9cbc81de528297035dacf268200eb16097128`；发行方[DOI 跳转入口](https://doi.org/10.1111/0022-1082.00265)只作定位原文，不声称本次读过全文。

现有项目知识也由调用者显式给定并只读加载：[阶段 A 本地审计](BAOSTOCK_ETF_DATA_AUDIT.md) 本次 SHA-256 为 `9d2273f3ec540f70ea5d1d07a2a7d21f8f14b8c225758067637ee60edd7e7325`。该文件是本项目已知数据质量边界，不是独立论文或另一份新样本。跨时段结论须先约定样本、收益定义、公司行动现金流和多重选择校正，再独立验证。

## API 与可重复执行

从项目根目录运行（只读本地文档及 Crossref 公共元数据，无网络行情访问或文件写入）：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 - <<'PY'
from marketlab.research_learning_agent import learn
result = learn(
    ['docs/BAOSTOCK_ETF_DATA_AUDIT.md'],
    dois=['10.1111/0022-1082.00163', '10.1111/0022-1082.00265'],
    timeout=7,
)
print(result['network_status'], result['errors'])
for item in result['evidence']:
    print(item['source_url'], item['title'], item['sha256'], item['marketlab_evidence_status'])
PY
```

`load(knowledge_paths)` 返回本地项目知识的证据列表；`learn(knowledge_paths=(), *, dois=(), queries=(), timeout=5.0, fetcher=None)` 返回 `{'evidence': [...], 'errors': [...], 'network_status': 'not_requested|ok|partial|unavailable'}`。每项证据包含 `source_url,title,method,preconditions,claim,agent_inference,marketlab_evidence_status,sha256`。本地输入限显式提供的仓库内 UTF-8 `.md/.txt`（最多 5 件、各 512 KB）；Crossref 查询使用固定主机、禁止 HTTP 重定向，最多 5 个 DOI 与 3 个书目查询、每次有超时及大小上限。作者摘要最多保留 800 字符且标识截断；无摘要时明确写“未提供摘要”，不能凭标题猜论文结论。离线时 `network_status=unavailable` 且每次失败在 `errors` 留痕；若本地文件可读，其证据仍可返回，但绝不伪称在线检索成功。`fetcher(url, timeout) -> bytes` 仅用于可控测试或由主系统显式注入；默认仅用 Crossref 公共元数据。

测试：`PYTHONDONTWRITEBYTECODE=1 python3 -m pytest -q -p no:cacheprovider tests/test_research_learning_agent.py`，实际 **4 passed**。未核发行方论文全文、未验证论文样本是否可迁移到中国 ETF，也未以已揭盲 2024—2025 做新的绩效检验。
