"""Corporate-action snapshots, cash/split event validation and split math; no JS execution.

The parsers do not change prices or holdings. Validated events feed the backtest ledger;
`split_adjust_bars` is the only price transform here and it is split-only (never dividends).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_CEILING, localcontext
from html.parser import HTMLParser
from pathlib import Path
from urllib.request import Request, urlopen


def split_units(units: int, ratio: str) -> dict:
    """Compute issuer-reported per-holder ceiling; this is not a holdings ledger."""
    if isinstance(units, bool) or not isinstance(units, int) or units < 0:
        raise ValueError("invalid split unit count")
    if not isinstance(ratio, str) or not re.fullmatch(r"(?:0|[1-9]\d*)(?:\.\d+)?", ratio):
        raise ValueError("invalid split ratio")
    multiplier = Decimal(ratio)
    if multiplier <= 0:
        raise ValueError("invalid split ratio")
    exact_units = Decimal(units) * multiplier
    whole_units = int(exact_units.to_integral_value(rounding=ROUND_CEILING))
    return {
        "before_units": units,
        "ratio": ratio,
        "exact_after_units": str(exact_units),
        "after_units": whole_units,
        "rounded_up_units": str(Decimal(whole_units) - exact_units),
    }


def validate_cash_actions(actions: list[dict] | None, symbol: str | None,
                          bars: list[dict]) -> list[dict]:
    """Validate explicit cash events, not an issuer snapshot or completeness claim."""
    if actions is None:
        return []
    if not isinstance(actions, list):
        raise ValueError("actions must be an explicit list, not an issuer snapshot")
    if not actions:
        return []
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("cash actions require an explicit symbol")
    if any(bar.get("symbol", symbol) != symbol for bar in bars):
        raise ValueError("bar symbol differs from cash-action symbol")
    days = {bar["date"] for bar in bars}
    ids, dates, result = set(), set(), []
    required = {"event_id", "symbol", "kind", "registration_date", "ex_date",
                "payment_date", "cash_per_unit_cny"}
    for event in actions:
        if not isinstance(event, dict):
            raise ValueError("cash action must be a dict")
        if event.get("kind") != "cash_distribution":
            raise ValueError("only cash_distribution is supported; share_split is blocked")
        if not required <= event.keys():
            raise ValueError("missing cash-action fields")
        if (not isinstance(event.get("status"), str)
                or event["status"] not in {"synthetic", "validated_cash_distribution"}
                or event.get("not_for_backtest_until_complete", False) is not False):
            raise ValueError("cash-action status is not ledger-ready")
        event_id = event["event_id"]
        if not isinstance(event_id, str) or not event_id.strip() or event_id in ids:
            raise ValueError("event_id must be nonempty and unique")
        if event["symbol"] != symbol:
            raise ValueError("cash-action symbol mismatch")
        for key in ("registration_date", "ex_date", "payment_date"):
            value = event[key]
            try:
                valid = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
            except ValueError:
                valid = False
            if not valid:
                raise ValueError(f"invalid cash-action {key}")
        registration, ex_day, payment = (event[k] for k in ("registration_date", "ex_date", "payment_date"))
        if not registration < ex_day <= payment:
            raise ValueError("require registration_date < ex_date <= payment_date")
        if registration not in days or (bars and ex_day <= bars[-1]["date"] and ex_day not in days):
            raise ValueError("registration and in-window ex_date require supplied sessions")
        if (symbol, ex_day) in dates:
            raise ValueError("duplicate cash distribution for symbol/ex_date")
        amount = event["cash_per_unit_cny"]
        if not isinstance(amount, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", amount):
            raise ValueError("cash_per_unit_cny must be a positive Decimal string")
        decimal = Decimal(amount)
        if decimal <= 0 or not math.isfinite(float(decimal)) or float(decimal) == 0:
            raise ValueError("cash_per_unit_cny outside supported account range")
        ids.add(event_id)
        dates.add((symbol, ex_day))
        result.append({key: event[key] for key in (
            "event_id", "symbol", "kind", "status", "registration_date", "ex_date",
            "payment_date", "cash_per_unit_cny")})
    return sorted(result, key=lambda event: (event["registration_date"], event["event_id"]))


ROUND_UP_RULE = "rounded_up_to_whole_share_per_holder"
TRUNCATE_RULE = "truncated_to_whole_unit_per_holder"
CONVERSION_PRECISION = "rounded_to_8_decimal_places"
# Worked-example ratios in earlier issuer notices are hypothetical and never the realized ratio.
_HYPOTHETICAL_CONVERSION_RATIOS = frozenset({"0.28035332"})
# Realized issuer terms pinned per (symbol, processing_date); a different ratio is not this event.
_KNOWN_CONVERSION_RATIOS = {("sh510500", "2015-04-14"): "0.28032483"}


def validate_share_splits(splits: list[dict] | None, symbol: str | None,
                          bars: list[dict]) -> list[dict]:
    """Validate explicit share_split / share_conversion events supplied by the caller.

    A share_split follows the issuer's per-holder round-up rule and carries `ratio`; a
    share_conversion (e.g. the 2015 reverse consolidation) carries `conversion_ratio`
    (new units per old unit, 8 decimals) and the per-holder truncation rule. Both are
    normalised to a `ratio`. `ex_date` is the effective session, the first supplied session
    after processing_date; the processing/registration sessions need not be supplied.
    Partitions (frozen/unfrozen/pledged) are not modelled: one simulated account holds one.
    Prices stay raw here; `split_adjust_bars` is the only price transform.
    """
    if splits is None:
        return []
    if not isinstance(splits, list):
        raise ValueError("splits must be an explicit list, not an issuer snapshot")
    if not splits:
        return []
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("share splits require an explicit symbol")
    if any(bar.get("symbol", symbol) != symbol for bar in bars):
        raise ValueError("bar symbol differs from split-event symbol")
    ids, dates, result = set(), set(), []
    for event in splits:
        if not isinstance(event, dict):
            raise ValueError("split event must be a dict")
        if event.get("kind") not in ("share_split", "share_conversion"):
            raise ValueError("only share_split and share_conversion events are accepted here")
        conversion = event["kind"] == "share_conversion"
        if (not isinstance(event.get("status"), str)
                or event["status"] not in {"synthetic", "validated_share_conversion" if conversion
                                           else "validated_share_split"}
                or event.get("not_for_backtest_until_complete", False) is not False):
            raise ValueError("split-event status is not ledger-ready")
        event_id = event.get("event_id")
        if not isinstance(event_id, str) or not event_id.strip() or event_id in ids:
            raise ValueError("split event_id must be nonempty and unique")
        if event.get("symbol") != symbol:
            raise ValueError("split-event symbol mismatch")
        for key in ("processing_date", "ex_date"):
            value = event.get(key)
            try:
                valid = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
            except ValueError:
                valid = False
            if not valid:
                raise ValueError(f"invalid split-event {key}")
        processing, ex_day = event["processing_date"], event["ex_date"]
        # The issuer converts units at the processing-date close; holdings from the
        # next session on must already be converted, so ex_date is the next supplied session.
        index = next((i for i, bar in enumerate(bars) if bar["date"] > processing), None)
        if index is None or bars[index]["date"] != ex_day:
            raise ValueError("split ex_date must be the first supplied session after processing_date")
        if conversion:
            ratio = event.get("conversion_ratio")
            if event.get("fractional_units") != TRUNCATE_RULE:
                raise ValueError("share_conversion supports only per-holder truncation, never the 2022 round-up rule")
            if event.get("conversion_ratio_precision") != CONVERSION_PRECISION:
                raise ValueError("share_conversion requires conversion_ratio_precision=rounded_to_8_decimal_places")
            if event.get("ratio", ratio) != ratio:
                raise ValueError("share_conversion ratio must equal conversion_ratio")
            split_units(0, ratio)
            if ratio in _HYPOTHETICAL_CONVERSION_RATIOS:
                raise ValueError("hypothetical worked-example conversion ratio is not an issuer-realized ratio")
            if len(ratio.partition(".")[2]) > 8:
                raise ValueError("conversion_ratio exceeds the issuer's 8-decimal precision")
            pinned = _KNOWN_CONVERSION_RATIOS.get((symbol, processing))
            if pinned is not None and ratio != pinned:
                raise ValueError("conversion_ratio does not match the issuer-reported ratio for this event")
        else:
            if event.get("fractional_units") != ROUND_UP_RULE:
                raise ValueError("only the issuer-reported per-holder rounding-up rule is supported")
            if "conversion_ratio" in event:
                raise ValueError("conversion_ratio belongs to share_conversion, not share_split")
            ratio = event.get("ratio")
            split_units(0, ratio)
        if ex_day in dates:
            raise ValueError("duplicate share split for symbol/ex_date")
        ids.add(event_id)
        dates.add(ex_day)
        result.append({**{key: event[key] for key in (
            "event_id", "symbol", "kind", "status", "processing_date", "ex_date", "fractional_units")},
            "ratio": ratio, **({"conversion_ratio": ratio,
                                "conversion_ratio_precision": CONVERSION_PRECISION} if conversion else {})})
    return sorted(result, key=lambda event: (event["ex_date"], event["event_id"]))


_RAW_ADJUSTMENTS = ("raw", "none", "none_requested_unverified")
_PRICE_FIELDS = ("open", "high", "low", "close", "preclose")


def _factor_text(value: Decimal) -> str:
    return format(value, "f")


def _scaled(value, factor: Decimal, multiply: bool):
    """Return value*factor or value/factor on repr-exact Decimals; identity when factor is 1."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("price/volume fields must be finite numbers")
    if factor == 1:
        return value
    with localcontext() as context:
        context.prec = 28
        exact = Decimal(repr(value))
        return float(exact * factor if multiply else exact / factor)


def _split_factors(events: list[dict], bars: list[dict]) -> list[Decimal]:
    """Cumulative ratio of splits strictly after each bar's session (exact Decimal product)."""
    with localcontext() as context:
        context.prec = 100
        factors, factor, index = [], Decimal(1), len(events) - 1
        for bar in reversed(bars):
            while index >= 0 and events[index]["ex_date"] > bar["date"]:
                factor *= Decimal(events[index]["ratio"])
                index -= 1
            factors.append(factor)
    return factors[::-1]


def _checked_split_events(splits, symbol, bars) -> list[dict]:
    events = validate_share_splits(splits, symbol, bars)
    if events and [e["event_id"] for e in events] != [e["event_id"] for e in splits]:
        raise ValueError("split events must be supplied sorted by ex_date")
    return events


def _check_bar_dates(bars) -> None:
    if not isinstance(bars, list):
        raise ValueError("bars must be a list")
    previous = ""
    for bar in bars:
        day = bar.get("date") if isinstance(bar, dict) else None
        try:
            valid = isinstance(day, str) and date.fromisoformat(day).isoformat() == day
        except ValueError:
            valid = False
        if not valid or day <= previous:
            raise ValueError("bar dates must be unique, ascending ISO dates")
        previous = day


def split_adjust_bars(bars: list[dict], splits: list[dict] | None, symbol: str | None) -> list[dict]:
    """Return SplitAdjustedBars: a split-only (NOT dividend-adjusted) copy of raw bars.

    Handles share_split and share_conversion events alike (price / ratio, volume * ratio).

    For every bar strictly before a split's ex_date, open/high/low/close/preclose are divided
    by the cumulative ratio of all later splits and volume is multiplied by it, so one held
    unit keeps one economic meaning across the series. Each row is marked
    adjustment="split_only" with its exact split_adjustment_factor and the raw_close it came
    from. Inputs are never mutated; unsupported or inconsistent events and already-adjusted
    bars (double adjustment, qfq/hfq) are rejected. Prices are repr-exact Decimals divided at
    28 digits and returned as floats. Turnover amounts are not rescaled (value is unchanged).
    """
    _check_bar_dates(bars)
    for bar in bars:
        if (bar.get("adjustment", "none") not in _RAW_ADJUSTMENTS
                or str(bar.get("adjustflag", "3")) != "3"):
            raise ValueError("bars are already adjusted or not raw; refusing double adjustment")
    events = _checked_split_events(splits, symbol, bars)
    result = []
    for bar, factor in zip(bars, _split_factors(events, bars)):
        row = dict(bar)
        for key in _PRICE_FIELDS:
            if key in row:
                row[key] = _scaled(row[key], factor, multiply=False)
        if "volume" in row:
            row["volume"] = _scaled(row["volume"], factor, multiply=True)
        row.update({"adjustment": "split_only", "split_adjustment_factor": _factor_text(factor),
                    "raw_close": bar["close"]})
        result.append(row)
    return result


def verify_split_adjusted_bars(bars: list[dict], splits: list[dict] | None, symbol: str | None) -> list[dict]:
    """Check split_only markers against the supplied events; return the validated events.

    Recomputes every row's factor and close from raw_close, so a wrong ratio, a missing or
    repeated adjustment, or edited prices fail. It cannot prove raw_close itself was honest.
    """
    _check_bar_dates(bars)
    events = _checked_split_events(splits, symbol, bars)
    for bar, factor in zip(bars, _split_factors(events, bars)):
        if bar.get("adjustment") != "split_only":
            raise ValueError("bars must carry adjustment=split_only to match split events")
        try:
            marked = Decimal(bar["split_adjustment_factor"])
        except (KeyError, TypeError, ArithmeticError, ValueError):
            raise ValueError("bar split_adjustment_factor missing or invalid") from None
        if marked != factor:
            raise ValueError("bar split_adjustment_factor does not match the supplied split events")
        if "raw_close" not in bar or bar["close"] != _scaled(bar["raw_close"], factor, multiply=False):
            raise ValueError("bar close is not raw_close divided by the split factor (raw_close check)")
    return events


def scale_cash_actions_to_split_scale(cash_actions: list[dict], split_events: list[dict]) -> list[dict]:
    """Express per-unit cash on the split-adjusted unit scale (account held in adjusted units).

    A holder with N adjusted units at registration owns N/F original units, F being the
    ratio product of splits whose ex_date is after the registration date, so the entitlement
    N/F x amount becomes N x (amount/F). Registration on a split's processing date is
    ambiguous (the issuer converts at that close) and is rejected. Inputs are not mutated.
    """
    if not split_events:
        return cash_actions
    result = []
    for event in cash_actions:
        registration = event["registration_date"]
        if any(split["processing_date"] == registration for split in split_events):
            raise ValueError("cash registration on a split processing date is ambiguous")
        with localcontext() as context:
            context.prec = 100
            factor = Decimal(1)
            for split in split_events:
                if split["ex_date"] > registration:
                    factor *= Decimal(split["ratio"])
            context.prec = 40
            amount = Decimal(event["cash_per_unit_cny"]) / factor if factor != 1 else None
        result.append({**event, "raw_cash_per_unit_cny": event["cash_per_unit_cny"],
                       "split_scale_factor": _factor_text(factor),
                       **({"cash_per_unit_cny": _factor_text(amount)} if amount is not None else {})})
    return result


class _Tables(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tables = []
        self.table = None
        self.row = None
        self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            if self.table is not None:
                raise ValueError("nested corporate-action table")
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.row = []
        elif tag in {"th", "td"} and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in {"th", "td"} and self.cell is not None:
            self.row.append("".join("".join(self.cell).split()))
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.table.append(self.row)
            self.row = None
        elif tag == "table" and self.table is not None:
            self.tables.append(self.table)
            self.table = None


def _table(tables, header):
    matches = [rows[1:] for rows in tables if rows and rows[0] == header]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous corporate-action table header")
    return matches[0]


def parse_eastmoney(html: str) -> tuple[list[dict], list[dict]]:
    parser = _Tables()
    parser.feed(html)
    dividends = []
    for row in _table(parser.tables, ["年份", "权益登记日", "除息日", "每10份分红", "分红发放日"]):
        if len(row) == 1 and row[0] in {"暂无分红信息!", "暂无分红信息"}:
            continue
        if len(row) != 5:
            raise ValueError("unexpected dividend row")
        _, registration, ex_date, amount, payment = row
        match = re.fullmatch(r"每10份派现金(\d+(?:\.\d+)?)元", amount)
        if not match or not date.fromisoformat(registration) <= date.fromisoformat(ex_date) <= date.fromisoformat(payment):
            raise ValueError("invalid dividend amount or dates")
        cash = Decimal(match[1]) / 10
        if cash <= 0:
            raise ValueError("nonpositive dividend")
        dividends.append({"registration_date": registration, "ex_date": ex_date,
                          "cash_per_unit": str(cash), "payment_date": payment})
    splits = []
    for row in _table(parser.tables, ["年份", "拆分折算日", "拆分类型", "拆分折算比例"]):
        if len(row) == 1 and row[0] in {"暂无拆分信息!", "暂无拆分信息"}:
            continue
        if len(row) != 4 or not re.fullmatch(r"\d+(?:\.\d+)?:\d+(?:\.\d+)?", row[3]):
            raise ValueError("unexpected split row")
        date.fromisoformat(row[1])
        before, after = map(Decimal, row[3].split(":"))
        if before <= 0 or after <= 0:
            raise ValueError("invalid split ratio")
        splits.append({"reported_date": row[1], "reported_type": row[2], "reported_ratio": row[3],
                       "status": "REQUIRES_ISSUER_AND_PRICE_VALIDATION"})
    if len({d["ex_date"] for d in dividends}) != len(dividends):
        raise ValueError("duplicate dividend date")
    return sorted(dividends, key=lambda d: d["ex_date"]), sorted(splits, key=lambda d: d["reported_date"])


def parse_sina_cash(text: str, symbol: str) -> list[dict]:
    prefix = f"var {symbol}hfq="
    if not text.startswith(prefix):
        raise ValueError("unexpected Sina JSON assignment")
    payload, end = json.JSONDecoder().raw_decode(text[len(prefix):])
    suffix = text[len(prefix) + end:].strip()
    # Only the known optional comment envelope is allowed, never evaluated.
    if suffix and not re.fullmatch(r"/\*.*?\*/", suffix, re.DOTALL):
        raise ValueError("unexpected Sina JSON suffix")
    entries = sorted(payload["data"], key=lambda d: d["d"])
    if not entries or entries[0]["d"] != "1900-01-01":
        raise ValueError("missing cumulative-dividend baseline")
    result, previous, previous_day = [], Decimal(0), ""
    for row in entries:
        day = date.fromisoformat(row["d"]).isoformat()
        cumulative = Decimal(row["u"])
        if day <= previous_day or not cumulative.is_finite() or cumulative < previous:
            raise ValueError("invalid cumulative dividend series")
        delta = cumulative - previous
        if delta:
            result.append({"ex_date": day, "cash_per_unit": str(delta)})
        previous, previous_day = cumulative, day
    return result


def snapshot(symbol: str, start: str, end: str, output: str | Path) -> dict:
    if symbol not in {"sh510300", "sh510500"}:
        raise ValueError("adapter currently validated only for sh510300/sh510500")
    if not date.fromisoformat(start) <= date.fromisoformat(end) < date.today():
        raise ValueError("require ordered historical dates ending before today")
    root = Path(output)
    # Refuse any existing directory, including interrupted research snapshots.
    if root.exists():
        raise FileExistsError("use a new corporate-action snapshot directory")
    urls = {"eastmoney.html": f"https://fundf10.eastmoney.com/fhsp_{symbol[2:]}.html",
            "sina-hfq.js": f"https://finance.sina.com.cn/realstock/company/{symbol}/hfq.js"}
    raw_sources = {}
    for name, url in urls.items():
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 MarketLab research"}), timeout=30) as response:
            raw = response.read(2_000_001)
        if len(raw) > 2_000_000:
            raise ValueError("corporate-action response too large")
        raw_sources[name] = raw
    dividends, splits = parse_eastmoney(raw_sources["eastmoney.html"].decode("utf-8-sig"))
    cash = parse_sina_cash(raw_sources["sina-hfq.js"].decode("utf-8-sig"), symbol)
    selected = [row for row in dividends if start <= row["ex_date"] <= end]
    expected = {row["ex_date"]: Decimal(row["cash_per_unit"]) for row in selected}
    observed = {row["ex_date"]: Decimal(row["cash_per_unit"]) for row in cash if start <= row["ex_date"] <= end}
    if expected != observed:
        raise ValueError("cash dividend sources disagree")
    actions = {"dividends": selected, "reported_splits": [row for row in splits if start <= row["reported_date"] <= end]}
    raw_sources["actions.json"] = json.dumps(actions, ensure_ascii=False, indent=2).encode()
    manifest = {"symbol": symbol, "start": start, "end": end,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
                "cash_crosscheck": "Eastmoney table equals Sina cumulative-cash deltas; not exchange-certified",
                "execution_ledger_status": "NOT_INTEGRATED", "files": [],
                "limitations": ["二手源不等于发行人验证；公共端点无稳定性保证", "现金在付款日才可用，不是除息日到账", "分拆表可能存在错误，须与发行人公告和交易价格核对", "未接入回测账本，不能将现有收益称为总收益", "未执行远程JS、eval或仓库脚本"]}
    root.mkdir(parents=True, exist_ok=False)
    for name, raw in raw_sources.items():
        with (root / name).open("xb") as stream:
            stream.write(raw)
        manifest["files"].append({"file": name, "sha256": hashlib.sha256(raw).hexdigest(), "url": urls.get(name)})
    with (root / "manifest.json").open("x", encoding="utf-8") as stream:
        json.dump(manifest, stream, ensure_ascii=False, indent=2)
    return manifest


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--symbol", required=True)
    cli.add_argument("--start", required=True)
    cli.add_argument("--end", required=True)
    cli.add_argument("--output", required=True)
    args = cli.parse_args()
    print(json.dumps(snapshot(args.symbol, args.start, args.end, args.output), ensure_ascii=False, indent=2))
