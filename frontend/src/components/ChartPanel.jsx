import { useMemo } from 'react'
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'

function fmtSigned(value, digits = 2, suffix = '') {
  const n = Number(value)
  if (!Number.isFinite(n)) {
    return 'N/A'
  }
  const sign = n >= 0 ? '+' : ''
  return `${sign}${n.toFixed(digits)}${suffix}`
}

function ChartPanel({ row, threshold }) {
  const premiumSeries = useMemo(() => {
    if (!row || !Array.isArray(row.spark)) {
      return []
    }
    return row.spark
      .map((value, index) => ({
        index: index + 1,
        premium: Number(value),
      }))
      .filter((item) => Number.isFinite(item.premium))
  }, [row])

  const quoteSeries = useMemo(() => {
    if (!row) {
      return []
    }
    const list = []
    const price = Number(row.price)
    const nav = Number(row.nav)
    if (Number.isFinite(price)) {
      list.push({ key: 'Price', value: price })
    }
    if (Number.isFinite(nav)) {
      list.push({ key: 'NAV', value: nav })
    }
    return list
  }, [row])

  if (!row) {
    return (
      <div className="neumorphic-card charts-panel">
        <div className="panel-title">Charts</div>
        <div className="empty-state">No ETF selected.</div>
      </div>
    )
  }

  return (
    <div className="neumorphic-card charts-panel">
      <div className="panel-title">Charts</div>
      <div className="chart-container">
        <div className="chart-title">
          Premium Trend ({row.symbol}) {fmtSigned(row.premium_pct, 2, '%')}
        </div>
        {premiumSeries.length < 2 ? (
          <div className="empty-state">Not enough history. Increase window and wait for more ticks.</div>
        ) : (
          <ResponsiveContainer width="100%" height={180}>
            <AreaChart data={premiumSeries} margin={{ top: 12, right: 16, left: 0, bottom: 0 }}>
              <defs>
                <linearGradient id="premiumFill" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="5%" stopColor="#00cfe8" stopOpacity={0.35} />
                  <stop offset="95%" stopColor="#00cfe8" stopOpacity={0.03} />
                </linearGradient>
              </defs>
              <CartesianGrid strokeDasharray="3 3" stroke="#d7dbe3" vertical={false} />
              <XAxis dataKey="index" tickLine={false} axisLine={false} />
              <YAxis tickLine={false} axisLine={false} />
              <Tooltip formatter={(value) => fmtSigned(value, 2, '%')} />
              <ReferenceLine y={0} stroke="#9ba4b4" strokeDasharray="3 3" />
              <ReferenceLine y={threshold} stroke="#ea5455" strokeDasharray="4 4" />
              <Area
                type="monotone"
                dataKey="premium"
                stroke="#00cfe8"
                strokeWidth={2}
                fill="url(#premiumFill)"
                dot={false}
                isAnimationActive={false}
              />
            </AreaChart>
          </ResponsiveContainer>
        )}
      </div>

      <div className="chart-container">
        <div className="chart-title">Price vs NAV</div>
        {quoteSeries.length < 2 ? (
          <div className="empty-state">Price/NAV not available.</div>
        ) : (
          <ResponsiveContainer width="100%" height={150}>
            <BarChart data={quoteSeries} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#e0e4ec" />
              <XAxis dataKey="key" tickLine={false} axisLine={false} />
              <YAxis tickLine={false} axisLine={false} />
              <Tooltip formatter={(value) => Number(value).toFixed(4)} />
              <Bar dataKey="value" fill="#28c76f" radius={[6, 6, 0, 0]} isAnimationActive={false} />
            </BarChart>
          </ResponsiveContainer>
        )}
      </div>
    </div>
  )
}

export default ChartPanel
