"""Official exchange daily files for three venues: record bytes, parse per venue schema.

Each venue publishes a different layout. Fields are pinned; a changed header or a
missing key raises instead of being silently re-mapped. No network work happens here
beyond the single documented URL per venue and day.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from urllib.request import Request, urlopen

# All three venues publish under one operator-asserted permission reference.
PROVIDER = "Official exchange daily statistics (www.cffex.com.cn / www.shfe.com.cn / www.czce.com.cn)"

VENUES = {
    # cffex publishes under /rtj/<yyyymm>/<dd>/index.xml
    "cffex": {"url": "http://www.cffex.com.cn/sj/hqsj/rtj/{y}/{d}/index.xml",
              "provider": PROVIDER},
    "shfe": {"url": "https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{d}.dat",
             "provider": PROVIDER},
    "czce": {"url": "http://www.czce.com.cn/cn/DFSStaticFiles/Future/{y}/{d}/FutureDataDaily.txt",
             "provider": PROVIDER},
}
# Only fields that exist in every era: PRODUCTCLASS was added years later.
SHFE_FIELDS = ("PRODUCTID", "DELIVERYMONTH", "OPENPRICE", "HIGHESTPRICE", "LOWESTPRICE",
               "CLOSEPRICE", "SETTLEMENTPRICE", "PRESETTLEMENTPRICE", "VOLUME", "OPENINTEREST")
# PRODUCTCLASS 5/6 are exchange-created non-contract rows (e.g. nrefp/efp basis trades);
# products whose id is all lower-case letters + _f are not real contract codes (nrefp today).
SHFE_NON_CONTRACT_CLASSES = ("5", "6")
SHFE_TOTAL_IDS = ("总计", "小计", "合计")
CZCE_HEADER = ["合约代码", "昨结算", "今开盘", "最高价", "最低价", "今收盘", "今结算",
               "涨跌1", "涨跌2", "成交量(手)", "持仓量", "增减量", "成交额(万元)", "交割结算价"]


def _number(value, label: str) -> float:
    text = str(value).replace(",", "").strip()
    if text == "":
        raise ValueError(f"{label} is empty")
    try:
        number = float(text)
    except ValueError as exc:
        raise ValueError(f"{label} is not numeric: {text!r}") from exc
    if number != number:
        raise ValueError(f"{label} is not finite")
    return number


def parse_shfe(raw: bytes) -> list[dict]:
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("shfe file is not UTF-8 JSON") from exc
    rows = payload.get("o_curinstrument") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("shfe file lacks o_curinstrument rows")
    out = []
    for row in rows:
        missing = [key for key in SHFE_FIELDS if key not in row]
        if missing:
            raise ValueError(f"shfe row is missing fields: {','.join(missing)}")
        # Product subtotal rows carry no delivery month and repeat the product totals.
        if str(row["DELIVERYMONTH"]).strip() in ("", *SHFE_TOTAL_IDS):
            continue
        raw_product = str(row["PRODUCTID"])
        if raw_product.strip() in SHFE_TOTAL_IDS:
            continue
        # 交易所自建的非合约行（efp 基差、TAS 结算价）带成交量却没有持仓，不是合约。
        if str(row.get("PRODUCTCLASS", "")).strip() in SHFE_NON_CONTRACT_CLASSES:
            continue
        if str(row["VOLUME"]).strip() == "":
            continue
        product = raw_product.split("_")[0]
        if not (2 <= len(product) <= 3 and product.isalnum() and product.lower() == product):
            continue
        contract = f"{product}{row['DELIVERYMONTH']}"
        traded = str(row["OPENPRICE"]).strip() != ""
        settled = str(row["SETTLEMENTPRICE"]).strip() != ""
        out.append({
            "date": None, "contract": contract, "product": product, "traded": traded,
            "openprice": _number(row["OPENPRICE"], "OPENPRICE") if traded else None,
            "highestprice": _number(row["HIGHESTPRICE"], "HIGHESTPRICE") if traded else None,
            "lowestprice": _number(row["LOWESTPRICE"], "LOWESTPRICE") if traded else None,
            "closeprice": _number(row["CLOSEPRICE"], "CLOSEPRICE") if str(row["CLOSEPRICE"]).strip() else None,
            "settlementprice": _number(row["SETTLEMENTPRICE"], "SETTLEMENTPRICE") if settled else None,
            "presettlementprice": _number(row["PRESETTLEMENTPRICE"], "PRESETTLEMENTPRICE")
            if str(row["PRESETTLEMENTPRICE"]).strip() else None,
            "volume": _number(row["VOLUME"], "VOLUME"),
            "openinterest": _number(row["OPENINTEREST"], "OPENINTEREST")})
    return out


def parse_czce(raw: bytes) -> tuple[str, list[dict]]:
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError("czce file is not UTF-8") from exc
    if len(lines) < 3:
        raise ValueError("czce file is too short to hold a header and rows")
    title = lines[0].strip()
    header = [cell.strip() for cell in lines[1].split("|")]
    if header[:len(CZCE_HEADER)] != CZCE_HEADER:
        raise ValueError("czce header does not match the pinned schema")
    open_paren = title.find("(")
    if open_paren < 0 or len(title[open_paren + 1:open_paren + 11]) != 10:
        raise ValueError("czce file title carries no trading date")
    day = title[open_paren + 1:open_paren + 11]
    out = []
    for line in lines[2:]:
        cells = [cell.strip() for cell in line.split("|")]
        # 小计/总计 rows repeat per-product totals and carry no prices.
        if len(cells) < len(CZCE_HEADER) or not cells[0] or cells[0] in ("小计", "总计"):
            continue
        contract = cells[0]
        product = "".join(ch for ch in contract if ch.isalpha())
        traded = _number(cells[2], "今开盘") != 0
        out.append({
            "date": day, "contract": contract, "product": product, "traded": traded,
            "openprice": _number(cells[2], "今开盘") if traded else None,
            "highestprice": _number(cells[3], "最高价") if traded else None,
            "lowestprice": _number(cells[4], "最低价") if traded else None,
            "closeprice": _number(cells[5], "今收盘") if traded else None,
            "settlementprice": _number(cells[6], "今结算"),
            "presettlementprice": _number(cells[1], "昨结算"),
            "volume": _number(cells[9], "成交量(手)"),
            "openinterest": _number(cells[10], "持仓量")})
    if not out:
        raise ValueError("czce file has no contract rows")
    return day, out


def fetch_day(venue: str, day: str, output: str | Path, *, consent_path: str | Path,
              attempts: int = 0, allow_existing: bool = False) -> dict | None:
    """Record one venue's official file for one trading day (walking back over closed days).

    allow_existing lets a walk over many days skip a day it already holds; the archived file is
    still the one that day produced, and the URL/WAF error it hit is not persisted.
    """
    from .data_authorization import check_data_access, consent_record, read_consent
    from .sse_source import parse_daily

    if venue not in VENUES:
        raise ValueError(f"unknown venue {venue!r}")
    start = date.fromisoformat(day)
    if start >= date.today():
        raise ValueError("require a historical trading day")
    provider = VENUES[venue]["provider"]
    consent_bytes, consent = read_consent(consent_path)
    check_data_access(consent, provider, f"{venue}-daily", day, day)
    destination = Path(output)
    if (destination / "manifest.json").exists():
        if allow_existing:
            return None
        raise FileExistsError("snapshot already exists; use a new output directory")
    tried, raw, served, rows, last_error = [], None, None, None, None
    for back in range(attempts + 1):
        candidate = start - timedelta(days=back)
        # czce indexes by year, cffex by year+month, shfe by trading day.
        url = VENUES[venue]["url"].format(y=candidate.strftime("%Y") if venue == "czce"
                                             else candidate.strftime("%Y%m"),
                                             d=candidate.strftime("%Y%m%d") if venue != "cffex"
                                             else candidate.strftime("%d"))
        tried.append(url)
        try:
            with urlopen(Request(url, headers={"User-Agent": "MarketLab/0.3 research"}),
                         timeout=60) as response:
                body = response.read(16_000_000)
        except OSError as error:
            last_error = f"{url}: {error}"
            continue
        try:
            if venue == "cffex":
                if body[:5] != b"<?xml":
                    continue
                rows = parse_daily(body)
                served = candidate.isoformat()
            elif venue == "shfe":
                rows = parse_shfe(body)
                served = body and _shfe_day(body)
            else:
                served, rows = parse_czce(body)
                served = date.fromisoformat(served).isoformat()
        except ValueError as error:
            # A layout drift must be reported, never mistaken for a closed day.
            last_error = f"{url}: {error}"
            continue
        raw = body
        break
    if raw is None:
        raise ValueError(f"no official {venue} file found while walking back over closed days "
                         f"({last_error})")
    if venue == "cffex" and any(row["date"] != served for row in rows):
        raise ValueError("official file mixes trading days")
    for row in rows:
        row["date"] = served
    name = f"{served}.{'xml' if venue == 'cffex' else 'json' if venue == 'shfe' else 'txt'}"
    # Created only once a day actually produced an official file, so a gap leaves no empty dir.
    destination.mkdir(parents=True, exist_ok=True)
    with (destination / name).open("xb") as stream:
        stream.write(raw)
    body = json.dumps(sorted(rows, key=lambda row: row["contract"]), ensure_ascii=False,
                      sort_keys=True, indent=1).encode()
    with (destination / "bars.json").open("xb") as stream:
        stream.write(body)
    with (destination / "data_access_consent.json").open("xb") as stream:
        stream.write(consent_bytes)
    manifest = {
        "symbol": f"{venue}-daily", "provider": provider, "dataset_type": "FUTURES_SETTLEMENT_DAY",
        "adapter": f"{venue}.daily.v1", "venue": venue,
        "retrieved_at": datetime.now(timezone.utc).isoformat(), "adjustment": "not_applicable",
        "requested_start": day, "requested_end": day, "first_date": served, "last_date": served,
        "rows": len(rows), "traded_rows": sum(1 for row in rows if row.get("traded")),
        # Fetched and field-checked once written; tenure/independence still unproven.
        "declared_lifecycle": "LICENSED_RESEARCH",
        "bars_sha256": hashlib.sha256(body).hexdigest(),
        "data_access_consent": consent_record(consent_bytes, consent),
        "sources": [{"url": tried[-1], "file": name, "sha256": hashlib.sha256(raw).hexdigest(),
                     "rows": len(rows), "tried": tried}],
        "units": {"volume": "手/contracts", "openinterest": "手/contracts",
                  "turnover": "venue currency unit as published"},
        "limitations": ["单日快照，不是连续历史；逐日重建需按交易日逐次抓取",
                        "交易所公开页面未取得书面许可；不得再分发",
                        "未成交合约不发布开高低收，只保留结算价与持仓",
                        "持仓与成交为当日口径；未做换月或连续合约拼接"],
    }
    with (destination / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


def walk(venue: str, start: str, end: str, output: str | Path, *, consent_path: str | Path,
         max_days: int | None = None) -> dict:
    """Count the official trading days in a window without pretending a calendar was published.

    Closure is only inferred where no official file appears, and every such gap is returned so a
    human can check it against the venue calendar instead of trusting an assumption.
    """
    from .data_authorization import check_data_access, read_consent

    if venue not in VENUES:
        raise ValueError(f"unknown venue {venue!r}")
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last:
        raise ValueError("start must not be after end")
    if last >= date.today():
        raise ValueError("require the window to lie in the past")
    _, consent = read_consent(consent_path)
    check_data_access(consent, VENUES[venue]["provider"], f"{venue}-daily", start, end)
    root = Path(output)
    written, existing, closed = 0, 0, []
    day = first
    while day <= last:
        target = root / day.isoformat()
        try:
            manifest = fetch_day(venue, day.isoformat(), target, consent_path=consent_path,
                                 attempts=0, allow_existing=True)
            if manifest is None:
                existing += 1
            else:
                written += 1
        except OSError as error:
            # Every probe failed, so this is network/WAF, not a closed day. Stop and say so.
            raise ValueError(f"{venue} {day}: transport failed, no closure can be inferred "
                             f"({error})") from error
        except ValueError as error:
            closed.append({"date": day.isoformat(), "reason": str(error)[-160:]})
        day += timedelta(days=1)
        if max_days is not None and (day - first).days >= max_days:
            break
    return {"venue": venue, "window": [start, end], "written": written,
            "already_present": existing, "no_official_file": closed,
            "note": "无官方文件只能说明当日无数据，不能证明是交易日；休市推断需与交易所日历核对"}


def _shfe_day(raw: bytes) -> str:
    payload = json.loads(raw.decode("utf-8"))
    current = str(payload.get("report_date") or payload.get("update_date", "")[:8])
    if not (len(current) == 8 and current.isdigit()):
        raise ValueError("shfe file carries no trading date")
    return f"{current[:4]}-{current[4:6]}-{current[6:]}"
