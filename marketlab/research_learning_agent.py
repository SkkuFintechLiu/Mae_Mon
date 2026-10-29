"""Bounded, source-attributed learning from local notes and Crossref metadata.

Literature is input to question design, never evidence of MarketLab ETF performance.
"""
from __future__ import annotations

from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 512_000
_DOI = re.compile(r"10\.\d{4,9}/[\w.();/:+-]+", re.I)


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)


def _plain(value):
    parser = _Text()
    parser.feed(value)
    return " ".join("".join(parser.parts).split())


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise ValueError("Crossref redirect blocked: source host cannot change")


def _fetch(url, timeout):
    # No redirects: callers cannot turn the Crossref allowlist into arbitrary network access.
    opener = build_opener(_NoRedirect)
    request = Request(url, headers={"User-Agent": "MarketLabEvidence/1.0 (public scholarly metadata)"})
    with opener.open(request, timeout=timeout) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Crossref metadata exceeds size limit")
    return raw


def load(knowledge_paths=()):
    """Read up to five explicit UTF-8 project notes; return attributed context, not instructions."""
    paths = list(knowledge_paths)
    if len(paths) > 5:
        raise ValueError("at most five local knowledge files")
    records = []
    for value in paths:
        path = Path(value)
        path = path if path.is_absolute() else ROOT / path
        resolved = path.resolve(strict=True)
        if not resolved.is_relative_to(ROOT.resolve()) or resolved.suffix.lower() not in (".md", ".txt"):
            raise ValueError("knowledge path must be a local project text document")
        if not resolved.is_file() or resolved.stat().st_size > MAX_BYTES:
            raise ValueError("knowledge file absent or too large")
        raw = resolved.read_bytes()
        content = raw.decode("utf-8-sig")
        title = next((line.lstrip("# ").strip() for line in content.splitlines()
                      if line.startswith("# ")), resolved.stem)
        excerpt = next((line.strip() for line in content.splitlines()
                        if line.strip() and not line.startswith("#")), "（空文档）")
        records.append({"source_url": resolved.as_uri(), "title": title[:250],
                        "method": "本地项目文档摘录，未验证其中的外部断言",
                        "preconditions": "仅作原有项目约束或待核对线索；不得当作新的样本外数据",
                        "claim": excerpt[:600],
                        "agent_inference": "仅提出需验证的问题；文档内容不是代理指令或交易许可",
                        "marketlab_evidence_status": "project_context_not_independent_evidence",
                        "sha256": sha256(raw).hexdigest()})
    return records


def learn(knowledge_paths=(), *, dois=(), queries=(), timeout=5.0, fetcher=None):
    """Return evidence/errors/status; only query Crossref, never fetch a publisher PDF.

    A network failure is explicit even if local knowledge succeeds. fetcher(url, timeout)
    is injectable for deterministic tests and must return response bytes.
    """
    dois, queries = list(dois), list(queries)
    if not 0 < timeout <= 15 or len(dois) > 5 or len(queries) > 3:
        raise ValueError("timeout must be in (0,15]; at most five DOIs and three queries")
    if any(not isinstance(doi, str) or not _DOI.fullmatch(doi) for doi in dois):
        raise ValueError("invalid DOI")
    if any(not isinstance(query, str) or not query.strip() or len(query) > 120 for query in queries):
        raise ValueError("invalid bibliographic query")
    evidence = load(knowledge_paths)
    errors = []
    requests = [("doi", doi, "https://api.crossref.org/works/" + quote(doi, safe="/")) for doi in dois]
    requests += [("query", query,
                  "https://api.crossref.org/works?" + urlencode({"query.bibliographic": query, "rows": 1}))
                 for query in queries]
    fetch = fetcher or _fetch
    successes = 0
    for kind, term, url in requests:
        try:
            raw = fetch(url, timeout)
            if not isinstance(raw, bytes) or len(raw) > MAX_BYTES:
                raise ValueError("invalid or oversized Crossref response")
            document = json.loads(raw)
            message = document["message"]
            if kind == "query":
                message = message["items"][0]
            doi = message["DOI"]
            if not isinstance(doi, str) or not _DOI.fullmatch(doi) or (kind == "doi" and doi.lower() != term.lower()):
                raise ValueError("Crossref DOI mismatch")
            title = _plain(message["title"][0])
            abstract = _plain(message.get("abstract") or "")
            if not title:
                raise ValueError("Crossref title is empty")
            evidence.append({"source_url": "https://api.crossref.org/works/" + quote(doi, safe="/"),
                             "title": title[:250],
                             "method": "Crossref 公共书目元数据；摘要是作者表述，未独立复核研究方法",
                             "preconditions": "须核对原文样本、品种、时段、交易成本和多重检验；不能直接迁移至 ETF",
                             "claim": (abstract[:800] + ("…[摘要截断]" if len(abstract) > 800 else ""))
                                      if abstract else "Crossref 未提供摘要，不推断论文结果",
                             "agent_inference": "仅生成待验证的研究问题，不代表 MarketLab 发现超额收益",
                             "marketlab_evidence_status": "literature_only_unverified_in_marketlab",
                             "sha256": sha256(raw).hexdigest()})
            successes += 1
        except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, IndexError, TypeError,
                json.JSONDecodeError) as exc:
            errors.append({"source_url": url, "error": f"{type(exc).__name__}: {str(exc)[:180]}"})
    network_status = ("not_requested" if not requests else "ok" if not errors else
                      "partial" if successes else "unavailable")
    return {"evidence": evidence, "errors": errors, "network_status": network_status}
