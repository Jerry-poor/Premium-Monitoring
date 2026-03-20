import { useEffect, useMemo, useState } from 'react'
import { Monitor, Pause, Play, RefreshCw, Wifi, WifiOff } from 'lucide-react'
import MetricsPanel from './components/MetricsPanel'
import ChartPanel from './components/ChartPanel'
import './App.css'

const DEFAULT_CONFIG = {
  enabled: true,
  symbols: '513500',
  threshold: 0.8,
  interval: 3600,
  window: 20,
  source: 'auto',
}

const MAX_WARNINGS = 60

function normalizeConfig(raw) {
  return {
    enabled: Boolean(raw?.enabled ?? DEFAULT_CONFIG.enabled),
    symbols: String(raw?.symbols ?? DEFAULT_CONFIG.symbols),
    threshold: Number(raw?.threshold ?? DEFAULT_CONFIG.threshold),
    interval: Number(raw?.interval ?? DEFAULT_CONFIG.interval),
    window: Number(raw?.window ?? DEFAULT_CONFIG.window),
    source: String(raw?.source ?? DEFAULT_CONFIG.source),
  }
}

function toForm(cfg) {
  return {
    symbols: String(cfg.symbols),
    threshold: String(cfg.threshold),
    interval: String(cfg.interval),
    window: String(cfg.window),
    source: String(cfg.source),
  }
}

function parseNumber(value, fallback) {
  const num = Number(value)
  return Number.isFinite(num) ? num : fallback
}

function fmtNum(value, digits = 4) {
  const n = Number(value)
  if (!Number.isFinite(n)) {
    return 'N/A'
  }
  return n.toFixed(digits)
}

function fmtSigned(value, digits = 2, suffix = '') {
  const n = Number(value)
  if (!Number.isFinite(n)) {
    return 'N/A'
  }
  const sign = n >= 0 ? '+' : ''
  return `${sign}${n.toFixed(digits)}${suffix}`
}

function tone(value) {
  const n = Number(value)
  if (!Number.isFinite(n)) {
    return 'tone-neutral'
  }
  if (n > 0) {
    return 'tone-positive'
  }
  if (n < 0) {
    return 'tone-negative'
  }
  return 'tone-neutral'
}

async function getConfig() {
  const response = await fetch('/api/config')
  if (!response.ok) {
    throw new Error('failed to fetch config')
  }
  return response.json()
}

async function setConfig(payload) {
  const response = await fetch('/api/config', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  })
  if (!response.ok) {
    throw new Error('failed to update config')
  }
  return response.json()
}

async function refreshNow() {
  const response = await fetch('/api/refresh', { method: 'POST' })
  if (!response.ok) {
    throw new Error('failed to refresh')
  }
}

function App() {
  const [clock, setClock] = useState(new Date())
  const [connection, setConnection] = useState({ ok: false, text: 'Connecting' })
  const [config, setConfigState] = useState(DEFAULT_CONFIG)
  const [form, setForm] = useState(toForm(DEFAULT_CONFIG))
  const [rows, setRows] = useState([])
  const [alerts, setAlerts] = useState([])
  const [warnings, setWarnings] = useState([])
  const [lastTick, setLastTick] = useState('--')
  const [selectedSymbol, setSelectedSymbol] = useState('')

  const threshold = parseNumber(config.threshold, DEFAULT_CONFIG.threshold)

  const selectedRow = useMemo(() => {
    if (!rows.length) {
      return null
    }
    const picked = rows.find((item) => item.symbol === selectedSymbol)
    return picked || rows[0]
  }, [rows, selectedSymbol])

  useEffect(() => {
    const timer = setInterval(() => setClock(new Date()), 1000)
    return () => clearInterval(timer)
  }, [])

  useEffect(() => {
    let active = true
    getConfig()
      .then((payload) => {
        if (!active) {
          return
        }
        const normalized = normalizeConfig(payload)
        setConfigState(normalized)
        setForm(toForm(normalized))
      })
      .catch(() => {})
    return () => {
      active = false
    }
  }, [])

  useEffect(() => {
    const protocol = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const configuredWs = import.meta.env.VITE_WS_URL
    const wsUrl = (() => {
      if (!configuredWs) {
        return `${protocol}://${window.location.host}/ws`
      }
      if (configuredWs.startsWith('ws://') || configuredWs.startsWith('wss://')) {
        return configuredWs
      }
      if (configuredWs.startsWith('/')) {
        return `${protocol}://${window.location.host}${configuredWs}`
      }
      return configuredWs
    })()
    let ws = null
    let pingTimer = null
    let reconnectTimer = null
    let closedByUser = false

    const connect = () => {
      if (closedByUser) {
        return
      }
      setConnection({ ok: false, text: 'Connecting' })
      ws = new WebSocket(wsUrl)

      ws.onopen = () => {
        setConnection({ ok: true, text: 'Live' })
        pingTimer = window.setInterval(() => {
          if (ws && ws.readyState === WebSocket.OPEN) {
            ws.send('ping')
          }
        }, 15000)
      }

      ws.onclose = () => {
        setConnection({ ok: false, text: 'Disconnected' })
        if (pingTimer) {
          window.clearInterval(pingTimer)
          pingTimer = null
        }
        if (!closedByUser) {
          reconnectTimer = window.setTimeout(connect, 2000)
        }
      }

      ws.onerror = () => {
        setConnection({ ok: false, text: 'Error' })
      }

      ws.onmessage = (event) => {
        let message = null
        try {
          message = JSON.parse(event.data)
        } catch {
          return
        }
        if (!message || !message.type) {
          return
        }

        if (message.type === 'hello' || message.type === 'status') {
          if (message.config) {
            const normalized = normalizeConfig(message.config)
            setConfigState(normalized)
            setForm(toForm(normalized))
          }
          return
        }

        if (message.type === 'error') {
          const errorText = message.error ? String(message.error) : 'unknown error'
          const stamp = message.ts ? String(message.ts) : '--'
          setWarnings((prev) => [`[${stamp}] ${errorText}`, ...prev].slice(0, MAX_WARNINGS))
          return
        }

        if (message.type !== 'tick') {
          return
        }

        if (message.ts) {
          setLastTick(String(message.ts))
        }
        if (message.config) {
          setConfigState(normalizeConfig(message.config))
        }
        if (Array.isArray(message.rows)) {
          setRows(message.rows)
        }
        if (Array.isArray(message.alerts)) {
          setAlerts(message.alerts)
        } else {
          setAlerts([])
        }
        if (Array.isArray(message.warnings) && message.warnings.length > 0) {
          setWarnings((prev) => {
            const incoming = message.warnings.map((item) => {
              const text = String(item)
              return `[${message.ts || '--'}] ${text}`
            })
            return [...incoming, ...prev].slice(0, MAX_WARNINGS)
          })
        }
      }
    }

    connect()

    return () => {
      closedByUser = true
      if (reconnectTimer) {
        window.clearTimeout(reconnectTimer)
      }
      if (pingTimer) {
        window.clearInterval(pingTimer)
      }
      if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) {
        ws.close()
      }
    }
  }, [])

  async function handleApply() {
    const payload = {
      symbols: form.symbols,
      threshold: parseNumber(form.threshold, DEFAULT_CONFIG.threshold),
      interval: Math.max(1, Math.round(parseNumber(form.interval, DEFAULT_CONFIG.interval))),
      window: Math.max(0, Math.round(parseNumber(form.window, DEFAULT_CONFIG.window))),
      source: form.source,
    }
    try {
      const updated = await setConfig(payload)
      const normalized = normalizeConfig(updated)
      setConfigState(normalized)
      setForm(toForm(normalized))
      await refreshNow()
    } catch {
      setWarnings((prev) => ['[local] apply config failed', ...prev].slice(0, MAX_WARNINGS))
    }
  }

  async function handleRefresh() {
    try {
      await refreshNow()
    } catch {
      setWarnings((prev) => ['[local] refresh failed', ...prev].slice(0, MAX_WARNINGS))
    }
  }

  async function handleToggleMonitor() {
    try {
      const updated = await setConfig({ enabled: !config.enabled })
      const normalized = normalizeConfig(updated)
      setConfigState(normalized)
      setForm(toForm(normalized))
      await refreshNow()
    } catch {
      setWarnings((prev) => ['[local] toggle monitor failed', ...prev].slice(0, MAX_WARNINGS))
    }
  }

  return (
    <div className="app-container">
      <div className="main-dashboard">
        <header className="dashboard-header">
          <div className="brand">
            <span className="icon-btn">
              <Monitor size={18} />
            </span>
            <div>
              <div className="brand-title">Premium Monitoring</div>
              <div className="brand-sub">ETF Real-time Dashboard</div>
            </div>
          </div>
          <div className={`connection-pill ${connection.ok ? 'is-live' : 'is-offline'}`}>
            {connection.ok ? <Wifi size={14} /> : <WifiOff size={14} />}
            <span>{connection.text}</span>
          </div>
          <h1 className="clock-display">{clock.toLocaleTimeString('zh-CN', { hour12: false })}</h1>
        </header>

        <section className="controls-panel">
          <label className="control-field control-field-wide">
            <span>Symbols</span>
            <input
              value={form.symbols}
              onChange={(event) => setForm((prev) => ({ ...prev, symbols: event.target.value }))}
              placeholder="513500,513100,159655"
            />
          </label>
          <label className="control-field">
            <span>Threshold %</span>
            <input
              type="number"
              step="0.01"
              value={form.threshold}
              onChange={(event) => setForm((prev) => ({ ...prev, threshold: event.target.value }))}
            />
          </label>
          <label className="control-field">
            <span>Interval s</span>
            <input
              type="number"
              min="1"
              step="1"
              value={form.interval}
              onChange={(event) => setForm((prev) => ({ ...prev, interval: event.target.value }))}
            />
          </label>
          <label className="control-field">
            <span>Window</span>
            <input
              type="number"
              min="0"
              step="1"
              value={form.window}
              onChange={(event) => setForm((prev) => ({ ...prev, window: event.target.value }))}
            />
          </label>
          <label className="control-field">
            <span>Source</span>
            <select
              value={form.source}
              onChange={(event) => setForm((prev) => ({ ...prev, source: event.target.value }))}
            >
              <option value="auto">auto</option>
              <option value="em">em</option>
              <option value="jsl">jsl</option>
            </select>
          </label>
          <div className="control-actions">
            <button type="button" onClick={handleApply}>
              Apply
            </button>
            <button type="button" onClick={handleRefresh}>
              <RefreshCw size={14} />
              Refresh
            </button>
            <button type="button" onClick={handleToggleMonitor}>
              {config.enabled ? <Pause size={14} /> : <Play size={14} />}
              {config.enabled ? 'Pause' : 'Resume'}
            </button>
          </div>
        </section>

        <div className="meta-row">
          <span>Last Tick: {lastTick}</span>
          <span>Watchlist: {rows.length}</span>
          <span>Alerts: {alerts.length}</span>
          <span>Warnings: {warnings.length}</span>
        </div>

        <div className="dashboard-content">
          <aside className="left-column">
            <div className="neumorphic-card panel-card">
              <div className="panel-title">Watchlist</div>
              <div className="watchlist">
                {!rows.length && <div className="empty-state">No symbols returned yet.</div>}
                {rows.map((row) => {
                  const isActive = selectedRow?.symbol === row.symbol
                  const isAlert = Number.isFinite(Number(row.premium_pct)) && Number(row.premium_pct) > threshold
                  return (
                    <button
                      key={row.symbol}
                      type="button"
                      className={`watch-item ${isActive ? 'active' : ''} ${isAlert ? 'alert' : ''}`}
                      onClick={() => setSelectedSymbol(row.symbol)}
                    >
                      <div>
                        <div className="watch-symbol">{row.symbol}</div>
                        <div className="watch-name">{row.name || 'N/A'}</div>
                      </div>
                      <div className={`watch-premium ${tone(row.premium_pct)}`}>{fmtSigned(row.premium_pct, 2, '%')}</div>
                    </button>
                  )
                })}
              </div>
            </div>

            <div className="neumorphic-card panel-card">
              <div className="panel-title">Alerts</div>
              <div className="alerts">
                {!alerts.length && <div className="empty-state">No active alerts.</div>}
                {alerts.map((item) => (
                  <button
                    key={item.symbol}
                    type="button"
                    className="alert-item"
                    onClick={() => setSelectedSymbol(item.symbol)}
                  >
                    <span>{item.symbol}</span>
                    <span className="tone-positive">{fmtSigned(item.premium_pct, 2, '%')}</span>
                  </button>
                ))}
              </div>
            </div>
          </aside>

          <section className="right-column">
            <MetricsPanel row={selectedRow} threshold={threshold} />
            <ChartPanel row={selectedRow} threshold={threshold} />
          </section>
        </div>

        <section className="neumorphic-card table-panel">
          <div className="panel-title">All ETFs</div>
          <div className="table-wrap">
            <table className="etf-table">
              <thead>
                <tr>
                  <th>Symbol</th>
                  <th>Name</th>
                  <th>Price</th>
                  <th>NAV</th>
                  <th>Gap</th>
                  <th>Premium</th>
                  <th>dPrem</th>
                  <th>z</th>
                  <th>rank</th>
                  <th>src</th>
                  <th>updated</th>
                </tr>
              </thead>
              <tbody>
                {!rows.length && (
                  <tr>
                    <td colSpan="11" className="empty-row">
                      Waiting for backend tick...
                    </td>
                  </tr>
                )}
                {rows.map((row) => {
                  const m = row.metrics || {}
                  const isAlert = Number.isFinite(Number(row.premium_pct)) && Number(row.premium_pct) > threshold
                  return (
                    <tr
                      key={row.symbol}
                      className={`${selectedRow?.symbol === row.symbol ? 'is-selected' : ''} ${isAlert ? 'is-alert' : ''}`}
                      onClick={() => setSelectedSymbol(row.symbol)}
                    >
                      <td>{row.symbol}</td>
                      <td>{row.name || 'N/A'}</td>
                      <td>{fmtNum(row.price, 4)}</td>
                      <td>{fmtNum(row.nav, 4)}</td>
                      <td className={tone(row.gap)}>{fmtSigned(row.gap, 4)}</td>
                      <td className={tone(row.premium_pct)}>{fmtSigned(row.premium_pct, 2, '%')}</td>
                      <td className={tone(m.prem_delta_pp)}>{fmtSigned(m.prem_delta_pp, 2, 'pp')}</td>
                      <td className={tone(m.z)}>{fmtSigned(m.z, 2)}</td>
                      <td>{Number.isFinite(Number(m.rank)) ? `${Math.round(Number(m.rank))}%` : 'N/A'}</td>
                      <td>{row.source || 'N/A'}</td>
                      <td>{row.updated_at || 'N/A'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </section>

        <section className="neumorphic-card warnings-panel">
          <div className="panel-title">Warnings</div>
          {!warnings.length && <div className="empty-state">No warning logs.</div>}
          {warnings.length > 0 && (
            <pre className="warning-log">{warnings.join('\n')}</pre>
          )}
        </section>
      </div>
    </div>
  )
}

export default App
