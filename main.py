# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import statistics
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Literal
from zoneinfo import ZoneInfo

import akshare as ak
import requests

Source = Literal["auto", "em", "jsl"]

for _stream_name in ("stdout", "stderr"):
    _stream = getattr(sys, _stream_name, None)
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


@dataclass(frozen=True)
class EtfQuote:
    symbol: str
    name: str | None
    price: float | None
    nav: float | None  # IOPV / 估值
    premium_pct: float | None
    updated_at: str | None
    source: str
    volume: float | None = None
    amount: float | None = None
    amplitude_pct: float | None = None
    turnover_pct: float | None = None
    bid1: float | None = None
    ask1: float | None = None


def _to_float(value) -> float | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return None
        return float(value)
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none"}:
        return None
    if text.endswith("%"):
        text = text[:-1].strip()
    try:
        return float(text)
    except ValueError:
        return None


def _calc_premium_pct(price: float | None, nav: float | None) -> float | None:
    if price is None or nav is None or nav == 0:
        return None
    return (price - nav) / nav * 100.0


def _symbol_to_secid(symbol: str) -> str | None:
    sym = str(symbol).strip()
    if not sym or not sym.isdigit():
        return None
    if sym.startswith(("5", "6")):
        return f"1.{sym}"
    if sym.startswith(("0", "1", "2", "3")):
        return f"0.{sym}"
    return None


def _normalize_em_price(value: Any, nav: float | None = None) -> float | None:
    price = _to_float(value)
    if price is None:
        return None

    # Some Eastmoney endpoints expose ETF price fields as integer milliprice, e.g. 2284 -> 2.284.
    if float(price).is_integer() and abs(price) >= 100:
        if nav is not None and nav > 0 and abs(price / 1000.0 - nav) < abs(price - nav):
            return price / 1000.0
        if nav is None and abs(price) >= 1000:
            return price / 1000.0
    return price


STATE_VERSION = 1


def _clamp_nonneg_int(value: Any, default: int) -> int:
    try:
        v = int(value)
    except Exception:
        return default
    return v if v >= 0 else 0


def _clamp_nonneg_float(value: Any, default: float) -> float:
    try:
        v = float(value)
    except Exception:
        return default
    return v if v >= 0 else 0.0


def _try_call(fn, *, retries: int, backoff: float) -> tuple[Any | None, Exception | None]:
    retries = _clamp_nonneg_int(retries, 0)
    backoff = _clamp_nonneg_float(backoff, 0.0)

    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            return fn(), None
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(backoff * (2**attempt))
                continue
            return None, last_exc


def load_state(path: str, *, window: int) -> tuple[dict[str, deque[float]], dict[str, EtfQuote]]:
    """
    Load rolling premium history and last quote (for deltas) from a local state json.
    """
    p = Path(path)
    if not p.exists():
        return {}, {}
    try:
        raw = p.read_text(encoding="utf-8")
        data = json.loads(raw)
    except Exception:
        return {}, {}
    if not isinstance(data, dict):
        return {}, {}

    window = max(0, int(window))
    symbols_data = data.get("symbols")
    if not isinstance(symbols_data, dict):
        return {}, {}

    premium_hist: dict[str, deque[float]] = {}
    last_quote: dict[str, EtfQuote] = {}
    for sym, sym_data in symbols_data.items():
        if not isinstance(sym, str) or not sym:
            continue
        if not isinstance(sym_data, dict):
            continue

        premiums = sym_data.get("premiums")
        if window and isinstance(premiums, list):
            vals: list[float] = []
            for x in premiums:
                if isinstance(x, (int, float)) and not (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
                    vals.append(float(x))
            if vals:
                premium_hist[sym] = deque(vals[-window:], maxlen=window)

        last = sym_data.get("last")
        if isinstance(last, dict):
            price = _to_float(last.get("price"))
            nav = _to_float(last.get("nav"))
            premium_pct = _to_float(last.get("premium_pct"))
            updated_at = last.get("updated_at")
            updated_at_str = str(updated_at) if updated_at is not None else None
            source = str(last.get("source") or "state")
            last_quote[sym] = EtfQuote(
                symbol=sym,
                name=None,
                price=price,
                nav=nav,
                premium_pct=premium_pct,
                updated_at=updated_at_str,
                source=source,
            )

    return premium_hist, last_quote


def save_state(path: str, *, premium_hist: dict[str, deque[float]], last_quote: dict[str, EtfQuote]) -> None:
    """
    Persist rolling premium history and last quote. Best-effort; failures are ignored.
    """
    p = Path(path)
    existing: dict[str, Any] = {}
    try:
        if p.exists():
            existing = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        existing = {}

    if not isinstance(existing, dict):
        existing = {}
    symbols_data = existing.get("symbols")
    if not isinstance(symbols_data, dict):
        symbols_data = {}

    # Update/merge only; keep data for symbols not in current watchlist.
    for sym, q in last_quote.items():
        if not sym:
            continue
        entry = symbols_data.get(sym)
        if not isinstance(entry, dict):
            entry = {}
        entry["last"] = {
            "price": q.price,
            "nav": q.nav,
            "premium_pct": q.premium_pct,
            "source": q.source,
            "updated_at": q.updated_at,
        }
        symbols_data[sym] = entry

    for sym, dq in premium_hist.items():
        if not sym:
            continue
        entry = symbols_data.get(sym)
        if not isinstance(entry, dict):
            entry = {}
        entry["premiums"] = list(dq)
        symbols_data[sym] = entry

    existing["version"] = STATE_VERSION
    existing["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    existing["symbols"] = symbols_data

    try:
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(existing, ensure_ascii=True, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, p)
    except Exception:
        return


def fetch_quote_em(symbol: str) -> EtfQuote | None:
    quotes, _err = fetch_quotes_em([symbol])
    return quotes.get(symbol)


def fetch_quote_jsl(symbol: str) -> EtfQuote | None:
    quotes, _err = fetch_quotes_jsl([symbol])
    return quotes.get(symbol)


def _fetch_quotes_jsl_market(
    market: str,
    *,
    retries: int,
    backoff: float,
) -> tuple[list[dict[str, Any]], Exception | None]:
    market = str(market).strip().upper()
    if market not in {"A", "E", "C"}:
        return [], ValueError(f"Unsupported JSL market: {market}")

    url = f"https://www.jisilu.cn/data/qdii/qdii_list/{market}"
    params = {
        "___jsl": "LST___t=1728207798534",
        # Ask for a larger page size to reduce surprises if JSL expands the list again.
        "rp": "200",
    }

    def _do_request():
        r = requests.get(
            url,
            params=params,
            timeout=15,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://www.jisilu.cn/data/qdii/",
            },
        )
        r.raise_for_status()
        return r.json()

    data, err = _try_call(_do_request, retries=retries, backoff=backoff)
    if err is not None or not isinstance(data, dict):
        return [], err

    rows = data.get("rows")
    if not isinstance(rows, list):
        return [], None

    out: list[dict[str, Any]] = []
    for item in rows:
        if not isinstance(item, dict):
            continue
        cell = item.get("cell")
        if isinstance(cell, dict):
            out.append(cell)
    return out, None


def _em_update_time_to_str(value: Any) -> str | None:
    """
    Eastmoney uses epoch seconds for update time (f124). Convert to Asia/Shanghai string.
    """
    try:
        ts = int(value)
    except Exception:
        return None
    if ts <= 0:
        return None
    try:
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(ZoneInfo("Asia/Shanghai"))
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return str(ts)


def _fetch_quotes_em_akshare(
    symbols: Iterable[str],
    *,
    retries: int = 2,
    backoff: float = 0.5,
) -> tuple[dict[str, EtfQuote], Exception | None]:
    """
    Fallback backend (akshare+pandas). This path can be slower and may show tqdm progress.
    """
    syms = [str(s).strip() for s in symbols]
    syms = [s for s in syms if s]
    if not syms:
        return {}, None

    df, err = _try_call(ak.fund_etf_spot_em, retries=retries, backoff=backoff)
    if err is not None or df is None:
        return {}, err

    sym_set = set(syms)
    try:
        codes = df["代码"].astype(str)
        df2 = df.loc[codes.isin(sym_set)]
    except Exception:
        df2 = df

    out: dict[str, EtfQuote] = {}
    try:
        rows = df2.to_dict(orient="records")
    except Exception:
        rows = []

    # Fallback to iterrows if conversion fails.
    if not rows:
        try:
            rows = [r.to_dict() for _, r in df2.iterrows()]
        except Exception:
            rows = []

    for r0 in rows:
        try:
            sym = str(r0.get("代码") or "").strip()
            if not sym or sym not in sym_set:
                continue
            name = str(r0.get("名称")) if r0.get("名称") is not None else None
            price = _to_float(r0.get("最新价"))
            nav = _to_float(r0.get("IOPV实时估值"))
            premium = _calc_premium_pct(price, nav)
            updated_at = r0.get("更新时间")
            updated_at_str = str(updated_at) if updated_at is not None else None
            out[sym] = EtfQuote(
                symbol=sym,
                name=name,
                price=price,
                nav=nav,
                premium_pct=premium,
                updated_at=updated_at_str,
                source="em",
                volume=_to_float(r0.get("成交量")),
                amount=_to_float(r0.get("成交额")),
                amplitude_pct=_to_float(r0.get("振幅")),
                turnover_pct=_to_float(r0.get("换手率")),
                bid1=_to_float(r0.get("买一")),
                ask1=_to_float(r0.get("卖一")),
            )
        except Exception:
            continue

    return out, None


def fetch_quotes_em(
    symbols: Iterable[str],
    *,
    retries: int = 2,
    backoff: float = 0.5,
) -> tuple[dict[str, EtfQuote], Exception | None]:
    """
    Preferred backend: direct Eastmoney JSON (no pandas, no tqdm).
    Fallback: akshare+pandas if schema changes.
    """
    syms = [str(s).strip() for s in symbols]
    syms = [s for s in syms if s]
    if not syms:
        return {}, None

    sym_set = set(syms)
    secids = [_symbol_to_secid(sym) for sym in syms]
    secids = [s for s in secids if s]
    if not secids:
        return {}, ValueError("No valid symbols for Eastmoney secids")

    url = "https://push2.eastmoney.com/api/qt/ulist.np/get"
    params = {
        "secids": ",".join(secids),
        "ut": "bd1d9ddb04089700cf9c27f6f7426281",
        "fields": "f12,f14,f2,f441,f124,f5,f6,f7,f8,f31,f32",
    }

    def _do_request():
        r = requests.get(
            url,
            params=params,
            timeout=15,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://quote.eastmoney.com/",
            },
        )
        r.raise_for_status()
        return r.json()

    data, err = _try_call(_do_request, retries=retries, backoff=backoff)
    if err is None and isinstance(data, dict):
        diff = (data.get("data") or {}).get("diff")
        if isinstance(diff, list):
            out: dict[str, EtfQuote] = {}
            for item in diff:
                if not isinstance(item, dict):
                    continue
                sym = str(item.get("f12") or "").strip()
                if not sym or sym not in sym_set:
                    continue
                name = str(item.get("f14")) if item.get("f14") is not None else None
                nav = _to_float(item.get("f441"))
                price = _normalize_em_price(item.get("f2"), nav)
                premium = _calc_premium_pct(price, nav)
                out[sym] = EtfQuote(
                    symbol=sym,
                    name=name,
                    price=price,
                    nav=nav,
                    premium_pct=premium,
                    updated_at=_em_update_time_to_str(item.get("f124")),
                    source="em",
                    volume=_to_float(item.get("f5")),
                    amount=_to_float(item.get("f6")),
                    amplitude_pct=_to_float(item.get("f7")),
                    turnover_pct=_to_float(item.get("f8")),
                    bid1=_to_float(item.get("f31")),
                    ask1=_to_float(item.get("f32")),
                )
            return out, None

    # Fallback if direct call fails or schema changes.
    ak_out, ak_err = _fetch_quotes_em_akshare(syms, retries=retries, backoff=backoff)
    if ak_out:
        return ak_out, ak_err
    return {}, err or ak_err


def fetch_quotes_jsl(
    symbols: Iterable[str],
    *,
    retries: int = 2,
    backoff: float = 0.5,
) -> tuple[dict[str, EtfQuote], Exception | str | None]:
    syms = [str(s).strip() for s in symbols]
    syms = [s for s in syms if s]
    if not syms:
        return {}, None

    # JSL has multiple market tabs (A/E/C); fetch them all for broader coverage.
    rows: list[dict[str, Any]] = []
    last_err: Exception | None = None
    for market in ("A", "E", "C"):
        market_rows, err = _fetch_quotes_jsl_market(market, retries=retries, backoff=backoff)
        if err is not None:
            last_err = err
            continue
        rows.extend(market_rows)

    if not rows:
        return {}, last_err

    sym_set = set(syms)

    out: dict[str, EtfQuote] = {}
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    for r0 in rows:
        try:
            sym = str(r0.get("代码") or "").strip()
            if not sym or sym not in sym_set or sym in out:
                continue
            name = str(r0.get("名称")) if r0.get("名称") is not None else None
            price = _to_float(r0.get("现价"))
            nav = _to_float(r0.get("估值"))
            if nav is None:
                nav = _to_float(r0.get("T-1估值"))
            if nav is None:
                nav = _to_float(r0.get("T-2净值"))

            premium = _to_float(r0.get("溢价率"))
            if premium is None:
                premium = _to_float(r0.get("T-1溢价率"))
            if premium is None:
                premium = _calc_premium_pct(price, nav)

            out[sym] = EtfQuote(
                symbol=sym,
                name=name,
                price=price,
                nav=nav,
                premium_pct=premium,
                updated_at=now_str,
                source="jsl",
                volume=_to_float(r0.get("成交")),
            )
        except Exception:
            continue

    if out:
        return out, None

    return {}, (
        "JSL qdii_list returned no requested symbols. "
        "Anonymous access currently exposes only a limited A/E list, and market C is empty."
    )


def get_quotes_batch(
    symbols: Iterable[str],
    *,
    source: Source = "auto",
    retries: int = 2,
    backoff: float = 0.5,
) -> tuple[dict[str, EtfQuote | None], list[str]]:
    """
    Fetch quotes in batch to avoid repeated full-table downloads.
    Returns: (symbol->quote/None, warnings)
    """
    syms = [str(s).strip() for s in symbols]
    syms = [s for s in syms if s]
    out: dict[str, EtfQuote | None] = {s: None for s in syms}
    warnings: list[str] = []

    if not syms:
        return out, warnings

    if source == "em":
        em, err = fetch_quotes_em(syms, retries=retries, backoff=backoff)
        if err is not None:
            warnings.append(f"em fetch failed: {err}")
        for s in syms:
            out[s] = em.get(s)
        return out, warnings

    if source == "jsl":
        jsl, err = fetch_quotes_jsl(syms, retries=retries, backoff=backoff)
        if err is not None:
            warnings.append(f"jsl fetch failed: {err}")
        for s in syms:
            out[s] = jsl.get(s)
        return out, warnings

    # auto: prefer em, fallback to jsl for missing/no premium.
    em, err_em = fetch_quotes_em(syms, retries=retries, backoff=backoff)
    if err_em is not None:
        warnings.append(f"em fetch failed: {err_em}")

    need_jsl: list[str] = []
    for s in syms:
        q = em.get(s)
        out[s] = q
        if q is None or q.premium_pct is None:
            need_jsl.append(s)

    if need_jsl:
        jsl, err_jsl = fetch_quotes_jsl(need_jsl, retries=retries, backoff=backoff)
        if err_jsl is not None:
            warnings.append(f"jsl fetch failed: {err_jsl}")
        for s in need_jsl:
            if s in jsl:
                out[s] = jsl[s]

    return out, warnings


def get_quote(symbol: str, source: Source = "auto") -> EtfQuote | None:
    symbol = str(symbol).strip()
    if not symbol:
        return None
    quotes, _warns = get_quotes_batch([symbol], source=source)
    return quotes.get(symbol)


def _pct_change(now: float | None, prev: float | None) -> float | None:
    if now is None or prev is None or prev == 0:
        return None
    return (now - prev) / prev * 100.0


def _rolling_stats(values: Iterable[float]) -> tuple[float | None, float | None]:
    vals = list(values)
    if not vals:
        return None, None
    if len(vals) == 1:
        return vals[0], 0.0
    return statistics.mean(vals), statistics.pstdev(vals)


def _cn_unit(value: float | None) -> str:
    """
    Human-friendly formatting for large numbers using 万/亿.
    """
    if value is None:
        return "N/A"
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        return "N/A"
    v = float(value)
    av = abs(v)
    if av >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if av >= 1e4:
        return f"{v / 1e4:.2f}万"
    # Default to integer-like display for small values.
    if abs(v - round(v)) < 1e-9:
        return f"{int(round(v))}"
    return f"{v:.4f}"


def compute_metrics(
    q: EtfQuote,
    *,
    prev: EtfQuote | None = None,
    hist_premiums: Iterable[float] = (),
) -> dict[str, float | None]:
    hist_list = list(hist_premiums)

    gap = None if q.price is None or q.nav is None else q.price - q.nav

    prem_delta_pp: float | None = None
    price_delta_pct: float | None = None
    nav_delta_pct: float | None = None
    if prev is not None:
        if q.premium_pct is not None and prev.premium_pct is not None:
            prem_delta_pp = q.premium_pct - prev.premium_pct
        price_delta_pct = _pct_change(q.price, prev.price)
        nav_delta_pct = _pct_change(q.nav, prev.nav)

    mu, sigma = _rolling_stats(hist_list)
    z: float | None = None
    rank: float | None = None
    if q.premium_pct is not None:
        if hist_list:
            rank = sum(1 for v in hist_list if v <= q.premium_pct) / len(hist_list) * 100.0
        if mu is not None and sigma is not None and sigma > 1e-12:
            z = (q.premium_pct - mu) / sigma

    spread: float | None = None
    spread_pct: float | None = None
    if q.bid1 is not None and q.ask1 is not None:
        spread = q.ask1 - q.bid1
        if q.price is not None and q.price != 0:
            spread_pct = spread / q.price * 100.0

    return {
        "gap": gap,
        "prem_delta_pp": prem_delta_pp,
        "price_delta_pct": price_delta_pct,
        "nav_delta_pct": nav_delta_pct,
        "mu": mu,
        "sigma": sigma,
        "z": z,
        "rank": rank,
        "spread": spread,
        "spread_pct": spread_pct,
    }


def format_quote(
    q: EtfQuote,
    threshold: float,
    *,
    metrics: dict[str, float | None] | None = None,
    show_liq: bool = False,
) -> str:
    now = datetime.now().strftime("%H:%M:%S")
    name = q.name or ""
    price = "N/A" if q.price is None else f"{q.price:.4f}"
    nav = "N/A" if q.nav is None else f"{q.nav:.4f}"
    premium = "N/A" if q.premium_pct is None else f"{q.premium_pct:+.2f}%"

    if metrics is None:
        metrics = compute_metrics(q)

    gap = metrics.get("gap")
    gap_str = "N/A" if gap is None else f"{gap:+.4f}"

    alert = ""
    if q.premium_pct is not None and q.premium_pct > threshold:
        alert = "  [ALERT]"

    extras: list[str] = []
    prem_delta_pp = metrics.get("prem_delta_pp")
    if prem_delta_pp is not None:
        extras.append(f"dPrem={prem_delta_pp:+.2f}pp")
    price_delta_pct = metrics.get("price_delta_pct")
    if price_delta_pct is not None:
        extras.append(f"dP={price_delta_pct:+.2f}%")
    nav_delta_pct = metrics.get("nav_delta_pct")
    if nav_delta_pct is not None:
        extras.append(f"dNAV={nav_delta_pct:+.2f}%")

    mu = metrics.get("mu")
    sigma = metrics.get("sigma")
    z = metrics.get("z")
    rank = metrics.get("rank")
    if mu is not None:
        extras.append(f"mu={mu:+.2f}%")
    if sigma is not None and mu is not None:
        extras.append(f"sigma={sigma:.2f}")
    if z is not None:
        extras.append(f"z={z:+.2f}")
    if rank is not None:
        extras.append(f"rank={rank:.0f}%")

    if show_liq:
        if q.volume is not None:
            extras.append(f"vol={_cn_unit(q.volume)}")
        if q.amount is not None:
            extras.append(f"amt={_cn_unit(q.amount)}")
        if q.turnover_pct is not None:
            extras.append(f"turn={q.turnover_pct:.2f}%")
        if q.amplitude_pct is not None:
            extras.append(f"amp={q.amplitude_pct:.2f}%")
        spread = metrics.get("spread")
        spread_pct = metrics.get("spread_pct")
        if spread is not None:
            if spread_pct is not None:
                extras.append(f"spr={spread:+.4f}({spread_pct:.2f}%)")
            else:
                extras.append(f"spr={spread:+.4f}")

    extras_str = "" if not extras else "  " + "  ".join(extras)

    # Keep core fields stable, append derived metrics to help judgment.
    return (
        f"[{now}] {q.symbol} {name}  price={price}  iopv/nav={nav}  gap={gap_str}  premium={premium}  src={q.source}"
        f"{extras_str}{alert}"
    )


def parse_symbols(text: str) -> list[str]:
    parts = [p.strip() for p in text.replace(";", ",").replace(" ", ",").split(",")]
    return [p for p in parts if p]


def monitor(
    symbols: Iterable[str],
    threshold: float,
    interval: int,
    source: Source,
    once: bool,
    *,
    window: int = 20,
    state_path: str | None = ".premium_state.json",
    csv_path: str | None = None,
    show_liq: bool = False,
    retries: int = 2,
    backoff: float = 0.5,
) -> None:
    symbols_list = list(symbols)
    if not symbols_list:
        raise SystemExit("No symbols provided. Example: --symbols 513500,513100")

    window = max(0, int(window))
    interval = max(1, int(interval))

    state_path = str(state_path).strip() if state_path else None
    csv_path = str(csv_path).strip() if csv_path else None

    print(
        "Monitoring ETF premium: "
        f"symbols={','.join(symbols_list)} threshold={threshold:.2f}% interval={interval}s "
        f"source={source} window={window} state={'on' if state_path else 'off'} csv={'on' if csv_path else 'off'}"
    )
    print("-" * 110)

    last_quote: dict[str, EtfQuote] = {}
    premium_hist: dict[str, deque[float]] = {}

    if state_path:
        hist_loaded, last_loaded = load_state(state_path, window=window)
        premium_hist.update(hist_loaded)
        last_quote.update(last_loaded)

    # Ensure current watchlist has initialized deques when window enabled.
    if window:
        for sym in symbols_list:
            premium_hist.setdefault(sym, deque(maxlen=window))

    csv_file = None
    csv_writer: csv.DictWriter | None = None
    csv_fields = [
        "ts",
        "symbol",
        "name",
        "price",
        "nav",
        "gap",
        "premium_pct",
        "source",
        "updated_at",
        "volume",
        "amount",
        "amplitude_pct",
        "turnover_pct",
        "bid1",
        "ask1",
        "prem_delta_pp",
        "price_delta_pct",
        "nav_delta_pct",
        "mu",
        "sigma",
        "z",
        "rank",
        "spread",
        "spread_pct",
    ]
    if csv_path:
        # Append mode; create header only if file is empty/new.
        csv_file = open(csv_path, "a", newline="", encoding="utf-8")
        csv_writer = csv.DictWriter(csv_file, fieldnames=csv_fields)
        if csv_file.tell() == 0:
            csv_writer.writeheader()

    while True:
        quotes, warns = get_quotes_batch(
            symbols_list,
            source=source,
            retries=retries,
            backoff=backoff,
        )
        if warns:
            t = datetime.now().strftime("%H:%M:%S")
            for w in warns:
                print(f"[{t}] [WARN] {w}")

        for sym in symbols_list:
            try:
                q = quotes.get(sym)
                if q is None:
                    print(f"[{datetime.now().strftime('%H:%M:%S')}] {sym} not found or no data")
                    continue
                prev = last_quote.get(sym)
                hist = premium_hist.get(sym, ())
                metrics = compute_metrics(q, prev=prev, hist_premiums=hist)
                print(format_quote(q, threshold=threshold, metrics=metrics, show_liq=show_liq))

                if csv_writer is not None:
                    row = {
                        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "symbol": q.symbol,
                        "name": q.name,
                        "price": q.price,
                        "nav": q.nav,
                        "gap": metrics.get("gap"),
                        "premium_pct": q.premium_pct,
                        "source": q.source,
                        "updated_at": q.updated_at,
                        "volume": q.volume,
                        "amount": q.amount,
                        "amplitude_pct": q.amplitude_pct,
                        "turnover_pct": q.turnover_pct,
                        "bid1": q.bid1,
                        "ask1": q.ask1,
                        "prem_delta_pp": metrics.get("prem_delta_pp"),
                        "price_delta_pct": metrics.get("price_delta_pct"),
                        "nav_delta_pct": metrics.get("nav_delta_pct"),
                        "mu": metrics.get("mu"),
                        "sigma": metrics.get("sigma"),
                        "z": metrics.get("z"),
                        "rank": metrics.get("rank"),
                        "spread": metrics.get("spread"),
                        "spread_pct": metrics.get("spread_pct"),
                    }
                    csv_writer.writerow(row)
                last_quote[sym] = q
                if window and q.premium_pct is not None:
                    premium_hist.setdefault(sym, deque(maxlen=window)).append(q.premium_pct)
            except Exception as exc:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] {sym} fetch failed: {exc}")

        if csv_file is not None:
            try:
                csv_file.flush()
            except Exception:
                pass

        if state_path:
            save_state(state_path, premium_hist=premium_hist, last_quote=last_quote)
        if once:
            if csv_file is not None:
                csv_file.close()
            return
        time.sleep(interval)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="Monitor premium (溢价) of mainland-listed ETFs that track US markets (QDII/ETF)."
    )
    p.add_argument("--symbols", default="513500", help="ETF codes, comma-separated. Example: 513500,513100")
    p.add_argument("--threshold", type=float, default=0.8, help="Alert threshold in percent. Example: 0.8 means >0.8%%")
    p.add_argument("--interval", type=int, default=60, help="Refresh interval in seconds")
    p.add_argument("--window", type=int, default=20, help="Rolling window size (samples) for premium stats (mu/sigma/z/rank). 0 disables.")
    p.add_argument("--source", choices=["auto", "em", "jsl"], default="auto", help="Data source: em=Eastmoney, jsl=Jisilu")
    p.add_argument("--show-liq", action="store_true", help="Show liquidity/quote book metrics when available (vol/amt/turn/amp/spread)")
    p.add_argument("--csv", default=None, help="Append samples to a CSV file for later analysis")
    p.add_argument("--state", default=".premium_state.json", help="Persist rolling window and last quote to a local json state file")
    p.add_argument("--no-state", action="store_true", help="Disable state persistence")
    p.add_argument("--retries", type=int, default=2, help="Retry count when fetching data sources")
    p.add_argument("--backoff", type=float, default=0.5, help="Backoff seconds for retries (exponential)")
    p.add_argument("--once", action="store_true", help="Fetch once and exit")
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    state_path = None if bool(args.no_state) else str(args.state)
    monitor(
        symbols=parse_symbols(args.symbols),
        threshold=float(args.threshold),
        interval=int(args.interval),
        source=args.source,
        once=bool(args.once),
        window=int(args.window),
        state_path=state_path,
        csv_path=args.csv,
        show_liq=bool(args.show_liq),
        retries=int(args.retries),
        backoff=float(args.backoff),
    )


if __name__ == "__main__":
    main()
