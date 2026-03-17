# -*- coding: utf-8 -*-

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

# Reuse the existing data pipeline from the CLI.
from main import (  # type: ignore
    Source,
    compute_metrics,
    get_quotes_batch,
    load_state,
    parse_symbols,
    save_state,
)

TZ = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class MonitorConfig:
    enabled: bool = True
    symbols: tuple[str, ...] = ("513500", "513100", "159655", "513520", "159632", "513300", "513110", "513870", "159941", "159659", "159612")
    threshold: float = 0.8
    interval: int = 60
    window: int = 20
    source: Source = "auto"
    retries: int = 2
    backoff: float = 0.5
    state_path: str | None = ".premium_state.json"


@dataclass
class AppState:
    cfg: MonitorConfig
    lock: asyncio.Lock
    wake_event: asyncio.Event
    # Rolling state (same semantics as CLI: hist excludes current sample).
    premium_hist: dict[str, Any]
    last_quote: dict[str, Any]
    # Live connections.
    sockets: set[WebSocket]


def _now_str() -> str:
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S")


def _sanitize_config_update(payload: dict[str, Any], current: MonitorConfig) -> MonitorConfig:
    cfg = current

    if "enabled" in payload:
        cfg = replace(cfg, enabled=bool(payload.get("enabled")))

    if "symbols" in payload:
        syms_text = str(payload.get("symbols") or "")
        syms = parse_symbols(syms_text)
        if syms:
            # Keep order, drop duplicates.
            seen: set[str] = set()
            uniq: list[str] = []
            for s in syms:
                if s in seen:
                    continue
                seen.add(s)
                uniq.append(s)
            cfg = replace(cfg, symbols=tuple(uniq))

    if "threshold" in payload:
        try:
            v = float(payload.get("threshold"))
            cfg = replace(cfg, threshold=v)
        except Exception:
            pass

    if "interval" in payload:
        try:
            v = int(payload.get("interval"))
            cfg = replace(cfg, interval=max(1, v))
        except Exception:
            pass

    if "window" in payload:
        try:
            v = int(payload.get("window"))
            cfg = replace(cfg, window=max(0, v))
        except Exception:
            pass

    if "source" in payload:
        src = str(payload.get("source") or "").strip()
        if src in {"auto", "em", "jsl"}:
            cfg = replace(cfg, source=src)  # type: ignore[arg-type]

    if "retries" in payload:
        try:
            v = int(payload.get("retries"))
            cfg = replace(cfg, retries=max(0, v))
        except Exception:
            pass

    if "backoff" in payload:
        try:
            v = float(payload.get("backoff"))
            cfg = replace(cfg, backoff=max(0.0, v))
        except Exception:
            pass

    if "state_path" in payload:
        raw = payload.get("state_path")
        if raw is None or raw is False or str(raw).strip() == "":
            cfg = replace(cfg, state_path=None)
        else:
            cfg = replace(cfg, state_path=str(raw).strip())

    return cfg


def _cfg_to_dict(cfg: MonitorConfig) -> dict[str, Any]:
    return {
        "enabled": cfg.enabled,
        "symbols": ",".join(cfg.symbols),
        "threshold": cfg.threshold,
        "interval": cfg.interval,
        "window": cfg.window,
        "source": cfg.source,
        "retries": cfg.retries,
        "backoff": cfg.backoff,
        "state_path": cfg.state_path,
    }


async def _broadcast(state: AppState, message: dict[str, Any]) -> None:
    dead: list[WebSocket] = []
    for ws in list(state.sockets):
        try:
            await ws.send_text(json.dumps(message, ensure_ascii=False, separators=(",", ":")))
        except Exception:
            dead.append(ws)
    for ws in dead:
        state.sockets.discard(ws)


def _ensure_hist_state(state: AppState, cfg: MonitorConfig) -> None:
    """
    Keep in-memory rolling state consistent with the current config.
    """
    window = max(0, int(cfg.window))
    syms = set(cfg.symbols)

    # Drop removed symbols.
    for s in list(state.premium_hist.keys()):
        if s not in syms:
            state.premium_hist.pop(s, None)
    for s in list(state.last_quote.keys()):
        if s not in syms:
            state.last_quote.pop(s, None)

    if window <= 0:
        # Rolling stats off; keep hist empty to reduce noise.
        state.premium_hist = {}
        return

    # Ensure per-symbol deque(maxlen=window).
    from collections import deque

    for s in cfg.symbols:
        dq = state.premium_hist.get(s)
        if dq is None:
            state.premium_hist[s] = deque(maxlen=window)
            continue
        # If maxlen mismatches, rebuild.
        try:
            if getattr(dq, "maxlen", None) != window:
                state.premium_hist[s] = deque(list(dq)[-window:], maxlen=window)
        except Exception:
            state.premium_hist[s] = deque(maxlen=window)


async def monitor_loop(state: AppState) -> None:
    # Fire immediately on startup.
    state.wake_event.set()

    while True:
        try:
            # Wait for either an explicit wake-up (config change, manual refresh) or the interval timeout.
            async with state.lock:
                cfg = state.cfg
            timeout = max(1, int(cfg.interval))
            try:
                await asyncio.wait_for(state.wake_event.wait(), timeout=timeout)
            except asyncio.TimeoutError:
                pass
            state.wake_event.clear()

            async with state.lock:
                cfg = state.cfg
                _ensure_hist_state(state, cfg)

            if not cfg.enabled:
                # Keep UI connected but don't hammer data sources.
                await _broadcast(
                    state,
                    {
                        "type": "status",
                        "ts": _now_str(),
                        "enabled": False,
                        "config": _cfg_to_dict(cfg),
                    },
                )
                continue

            quotes, warns = await asyncio.to_thread(
                get_quotes_batch,
                cfg.symbols,
                source=cfg.source,
                retries=cfg.retries,
                backoff=cfg.backoff,
            )

            rows: list[dict[str, Any]] = []
            alerts: list[dict[str, Any]] = []
            for sym in cfg.symbols:
                q = quotes.get(sym)
                if q is None:
                    rows.append(
                        {
                            "symbol": sym,
                            "missing": True,
                            "name": None,
                            "price": None,
                            "nav": None,
                            "premium_pct": None,
                            "updated_at": None,
                            "source": None,
                            "metrics": {},
                            "liq": {},
                            "spark": [],
                        }
                    )
                    continue

                prev = state.last_quote.get(sym)
                hist = state.premium_hist.get(sym, ())
                metrics = compute_metrics(q, prev=prev, hist_premiums=hist)

                # Sparkline points: prefer showing (window-1) history + current.
                spark: list[float] = []
                if cfg.window > 0 and q.premium_pct is not None:
                    try:
                        hist_list = list(hist)
                        spark = hist_list[-max(0, cfg.window - 1) :] + [float(q.premium_pct)]
                    except Exception:
                        spark = [float(q.premium_pct)]

                row = {
                    "symbol": q.symbol,
                    "missing": False,
                    "name": q.name,
                    "price": q.price,
                    "nav": q.nav,
                    "gap": metrics.get("gap"),
                    "premium_pct": q.premium_pct,
                    "updated_at": q.updated_at,
                    "source": q.source,
                    "metrics": metrics,
                    "liq": {
                        "volume": getattr(q, "volume", None),
                        "amount": getattr(q, "amount", None),
                        "amplitude_pct": getattr(q, "amplitude_pct", None),
                        "turnover_pct": getattr(q, "turnover_pct", None),
                        "bid1": getattr(q, "bid1", None),
                        "ask1": getattr(q, "ask1", None),
                    },
                    "spark": spark,
                }
                rows.append(row)

                if q.premium_pct is not None and float(q.premium_pct) > float(cfg.threshold):
                    alerts.append(
                        {
                            "symbol": q.symbol,
                            "name": q.name,
                            "premium_pct": q.premium_pct,
                        }
                    )

                # Update rolling state (append current after metrics calculation, same as CLI).
                state.last_quote[sym] = q
                if cfg.window > 0 and q.premium_pct is not None:
                    try:
                        from collections import deque

                        state.premium_hist.setdefault(sym, deque(maxlen=cfg.window)).append(float(q.premium_pct))
                    except Exception:
                        pass

            # Persist state (best-effort).
            if cfg.state_path:
                # Copy before handing off to a thread to avoid concurrent mutation.
                async with state.lock:
                    ph_copy: dict[str, Any] = {}
                    try:
                        from collections import deque

                        for sym, dq in state.premium_hist.items():
                            try:
                                ph_copy[sym] = deque(list(dq), maxlen=getattr(dq, "maxlen", None))
                            except Exception:
                                continue
                    except Exception:
                        ph_copy = dict(state.premium_hist)
                    lq_copy = dict(state.last_quote)
                await asyncio.to_thread(save_state, cfg.state_path, premium_hist=ph_copy, last_quote=lq_copy)

            await _broadcast(
                state,
                {
                    "type": "tick",
                    "ts": _now_str(),
                    "config": _cfg_to_dict(cfg),
                    "warnings": warns,
                    "rows": rows,
                    "alerts": alerts,
                },
            )
        except Exception as exc:
            await _broadcast(
                state,
                {
                    "type": "error",
                    "ts": _now_str(),
                    "error": str(exc),
                },
            )
            await asyncio.sleep(1)


def build_app(state: AppState) -> FastAPI:
    base_dir = Path(__file__).resolve().parent
    react_dist_dir = base_dir / "frontend" / "dist"
    legacy_static_dir = base_dir / "web" / "static"

    # Prefer React build artifacts if available; fallback to legacy static page.
    if react_dist_dir.exists():
        ui_root = react_dist_dir
        ui_mode = "react"
    else:
        ui_root = legacy_static_dir
        ui_mode = "legacy"

    index_file = ui_root / "index.html"

    app = FastAPI(title="Premium Monitoring UI", docs_url=None, redoc_url=None)

    if ui_mode == "legacy" and legacy_static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(legacy_static_dir)), name="static")

    assets_dir = ui_root / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.on_event("startup")
    async def _startup() -> None:
        asyncio.create_task(monitor_loop(state))

    @app.get("/")
    async def _index() -> Any:
        if index_file.exists():
            return FileResponse(str(index_file))
        return JSONResponse({"error": f"Missing UI index file: {index_file}"}, status_code=500)

    @app.get("/api/config")
    async def _get_config() -> Any:
        async with state.lock:
            return _cfg_to_dict(state.cfg)

    @app.post("/api/config")
    async def _set_config(payload: dict[str, Any]) -> Any:
        async with state.lock:
            new_cfg = _sanitize_config_update(payload, state.cfg)
            state.cfg = new_cfg
            _ensure_hist_state(state, new_cfg)
            # Wake the monitor so UI gets fresh data quickly.
            state.wake_event.set()
            return _cfg_to_dict(state.cfg)

    @app.post("/api/refresh")
    async def _refresh() -> Any:
        state.wake_event.set()
        return {"ok": True}

    @app.websocket("/ws")
    async def _ws(ws: WebSocket) -> None:
        await ws.accept()
        state.sockets.add(ws)
        try:
            async with state.lock:
                cfg = state.cfg
            await ws.send_text(json.dumps({"type": "hello", "ts": _now_str(), "config": _cfg_to_dict(cfg)}, ensure_ascii=False))
            # Wake on connect so first-time users don't wait a whole interval.
            state.wake_event.set()
            while True:
                # We don't currently accept client messages; just keep the socket alive.
                await ws.receive_text()
        except WebSocketDisconnect:
            state.sockets.discard(ws)
        except Exception:
            state.sockets.discard(ws)

    @app.get("/{path:path}")
    async def _ui_files(path: str) -> Any:
        """
        Serve built frontend files and support SPA client routing.
        Must be declared after API/WS routes.
        """
        if not path or path == "/":
            if index_file.exists():
                return FileResponse(str(index_file))
            return JSONResponse({"error": f"Missing UI index file: {index_file}"}, status_code=500)

        if path.startswith("api/") or path == "ws":
            return JSONResponse({"error": "Not found"}, status_code=404)

        try:
            candidate = (ui_root / path).resolve()
            candidate.relative_to(ui_root.resolve())
        except Exception:
            return JSONResponse({"error": "Not found"}, status_code=404)

        if candidate.exists() and candidate.is_file():
            return FileResponse(str(candidate))

        if index_file.exists():
            return FileResponse(str(index_file))

        return JSONResponse({"error": f"Missing UI index file: {index_file}"}, status_code=500)

    return app


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Web UI for Premium-Monitoring (方案A：交易终端风).")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=4567)
    p.add_argument("--reload", action="store_true", help="Enable auto-reload (dev)")
    p.add_argument("--symbols", default="513500,513100,159655,513520,159632,513300,513110,513870,159941,159659,159612", help="ETF codes, comma-separated.")
    p.add_argument("--threshold", type=float, default=0.8)
    p.add_argument("--interval", type=int, default=60)
    p.add_argument("--window", type=int, default=20)
    p.add_argument("--source", choices=["auto", "em", "jsl"], default="auto")
    p.add_argument("--state", default=".premium_state.json")
    p.add_argument("--no-state", action="store_true")
    p.add_argument("--retries", type=int, default=2)
    p.add_argument("--backoff", type=float, default=0.5)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    state_path = None if bool(args.no_state) else str(args.state)

    cfg = MonitorConfig(
        enabled=True,
        symbols=tuple(parse_symbols(args.symbols)) or ("513500",),
        threshold=float(args.threshold),
        interval=max(1, int(args.interval)),
        window=max(0, int(args.window)),
        source=args.source,  # type: ignore[arg-type]
        retries=max(0, int(args.retries)),
        backoff=max(0.0, float(args.backoff)),
        state_path=state_path,
    )

    premium_hist: dict[str, Any] = {}
    last_quote: dict[str, Any] = {}
    if cfg.state_path:
        try:
            hist_loaded, last_loaded = load_state(cfg.state_path, window=cfg.window)
            premium_hist.update(hist_loaded)
            last_quote.update(last_loaded)
        except Exception:
            pass

    state = AppState(
        cfg=cfg,
        lock=asyncio.Lock(),
        wake_event=asyncio.Event(),
        premium_hist=premium_hist,
        last_quote=last_quote,
        sockets=set(),
    )

    import uvicorn

    uvicorn.run(
        build_app(state),
        host=str(args.host),
        port=int(args.port),
        reload=bool(args.reload),
        log_level="info",
    )


if __name__ == "__main__":
    main()
