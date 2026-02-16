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

function toneClass(value) {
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

function MetricRow({ label, value, className = '' }) {
  return (
    <div className="metric-row">
      <span className="metric-label">{label}</span>
      <span className={`metric-value ${className}`}>{value}</span>
    </div>
  )
}

function MetricsPanel({ row, threshold }) {
  if (!row) {
    return (
      <div className="neumorphic-card metrics-panel">
        <div className="panel-title">Selected ETF</div>
        <div className="empty-state">Select one ETF from watchlist.</div>
      </div>
    )
  }

  const metrics = row.metrics || {}
  const isAlert = Number.isFinite(Number(row.premium_pct)) && Number(row.premium_pct) > Number(threshold)

  return (
    <div className="neumorphic-card metrics-panel">
      <div className="panel-title">Selected ETF</div>
      <h2 className="ticker-title">
        {row.symbol} {row.name || ''}
      </h2>
      <h1 className="ticker-price">{fmtNum(row.price, 4)}</h1>

      <div className="alert-card">
        <div className="alert-header">
          <span className={`alert-label ${isAlert ? 'tone-positive' : 'tone-neutral'}`}>
            {isAlert ? 'ALERT' : 'NORMAL'}
          </span>
          <div className="alert-stats">
            <div>mu {fmtSigned(metrics.mu, 2, '%')}</div>
            <div>sigma {fmtNum(metrics.sigma, 2)}</div>
            <div>z {fmtSigned(metrics.z, 2)}</div>
            <div>rank {Number.isFinite(Number(metrics.rank)) ? `${Math.round(Number(metrics.rank))}%` : 'N/A'}</div>
          </div>
        </div>

        <MetricRow label="GAP" value={fmtSigned(row.gap, 4)} className={toneClass(row.gap)} />
        <MetricRow label="NAV" value={fmtNum(row.nav, 4)} />
        <MetricRow
          label="PREMIUM"
          value={`${fmtSigned(row.premium_pct, 2, '%')} (src=${row.source || 'N/A'})`}
          className={toneClass(row.premium_pct)}
        />
        <MetricRow label="dPREM" value={fmtSigned(metrics.prem_delta_pp, 2, 'pp')} className={toneClass(metrics.prem_delta_pp)} />
        <MetricRow label="dP" value={fmtSigned(metrics.price_delta_pct, 2, '%')} className={toneClass(metrics.price_delta_pct)} />
        <MetricRow label="dNAV" value={fmtSigned(metrics.nav_delta_pct, 2, '%')} className={toneClass(metrics.nav_delta_pct)} />
        <MetricRow label="Spread%" value={fmtSigned(metrics.spread_pct, 2, '%')} className={toneClass(metrics.spread_pct)} />
        <MetricRow label="Updated" value={row.updated_at || 'N/A'} />
      </div>
    </div>
  )
}

export default MetricsPanel
