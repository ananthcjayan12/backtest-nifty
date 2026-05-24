import { useEffect, useMemo, useState } from "react";

const defaults = {
  strategy: "credit_spread",
  signal_scope: "spot",
  data_dir: "data/processed/nifty_options_parquet",
  spot_file: "data/processed/nifty_spot_1min.parquet",
  start_date: "2024-10-01",
  end_date: "2026-03-24",
  expiry_day_mode: "all",
  entry_start: "09:45",
  entry_end: "10:30",
  exit_time: "15:15",
  short_otm: 3,
  long_otm: 8,
  profit_target_pct_credit: 0.5,
  stop_loss_pct_credit: 0.75,
  breakeven_trigger_pct_credit: 0.25,
  enable_roll: false,
  roll_trigger_pct_credit: 0.75,
  roll_distance_strikes: 1,
  brokerage_per_order: 20,
  slippage_per_unit: 0.5,
  num_lots: 1,
  trade_side: "Both",
  max_trades_per_day: 2,
  cooldown_bars: 6,
  morning_start: "09:25",
  morning_end: "11:45",
  afternoon_start: "13:00",
  afternoon_end: "14:45",
  squareoff_start: "15:00",
  squareoff_end: "15:15",
  zlema_length: 23,
  zlema_slope_bars: 5,
  min_body_pct: 0.45,
  use_pullback: true,
  pullback_bars: 6,
  use_htf_trend: true,
  rsi_length: 12,
  rsi_bull_min: 55,
  rsi_bull_max: 73,
  rsi_bear_min: 26,
  rsi_bear_max: 43,
  strike_selection: "ITM",
  strike_offset_points: 150,
  itm_offset: 150,
  stop_loss_pct: 15,
  partial_exit_pct: 25,
  full_target_pct: 55,
  sl_change_pct: 27,
  adverse_exit_minutes: 150,
  preview_limit: 600,
  option_selling_name: "Iron Fly Defined Risk 09:45 Wing4",
  option_selling_kind: "iron_fly",
  option_selling_entry_time: "09:45",
  option_selling_exit_time: "15:15",
  option_selling_wing: 4,
  option_selling_short_otm: 3,
  option_selling_long_otm: 8,
  option_selling_target_pct: 0.2,
  option_selling_stop_pct: 0.5,
  option_selling_min_dte: 1,
  option_selling_max_dte: 6,
  option_selling_min_credit: 0,
  option_selling_max_credit: 0,
  option_selling_benchmark_only: false,
  short_target: 25,
  wing_distance_strikes: 10,
  vix_floor: 11.5,
  bull_strategy: "put_spread",
  bear_strategy: "none",
  consolidation_strategy: "iron_condor",
  profit_target_pct: 0.7,
  vix_file: "data/Indiavix/INDIA VIX_5minute.csv",
  unbiased_ic_range_details_file: "data/research/option_decay_range_details.csv",
  unbiased_ic_margin_per_lot: 50000,
  unbiased_ic_lot_size: 25,
  unbiased_ic_pricing_mode: "synthetic",
  unbiased_ic_short_call_distance_pct: 0.6605694246883554,
  unbiased_ic_short_put_distance_pct: 0.7134241900854658,
  unbiased_ic_long_call_distance_pct: 1.3950761651423615,
  unbiased_ic_long_put_distance_pct: 1.5133209178126474,
  unbiased_ic_spot_stop_upside_pct: 0.773,
  unbiased_ic_spot_stop_downside_pct: 0.909,
  unbiased_ic_gross_credit_pct: 0.5,
  unbiased_ic_wing_debit_pct: 0.08,
  unbiased_ic_spot_stop_loss_multiple: 2,
  unbiased_ic_vix_loss_multiple: 0.75,
  unbiased_ic_vix_spike_pct: 3,
  unbiased_ic_friction_pct_per_side: 0.02,
  vix_publication_lag_minutes: 1,
};

const defaultR2Form = { command: "list-missing", dry_run: true, date_from: "", date_to: "" };

const money = (v) =>
  v === undefined || v === null || Number.isNaN(Number(v))
    ? "-"
    : new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 0 }).format(Number(v));
const pct = (v) => (v === undefined || v === null || Number.isNaN(Number(v)) ? "-" : `${(Number(v) * 100).toFixed(2)}%`);
const num = (v) => (v === undefined || v === null || Number.isNaN(Number(v)) ? "-" : new Intl.NumberFormat("en-IN").format(Number(v)));
const tone = (v) => (Number(v) > 0 ? "positive" : Number(v) < 0 ? "negative" : "");
const setKey = (setForm, key, value) => setForm((prev) => ({ ...prev, [key]: value }));
const formatDateTime = (value) => (value ? new Date(value).toLocaleString("en-IN") : "-");
const formatTime = (value) =>
  value ? new Date(value).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }) : "-";

async function api(path, options) {
  const response = await fetch(path, options);
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(payload.error || payload.message || `Request failed: ${response.status}`);
  }
  return payload;
}

function Field({ label, value, onChange, type = "text", disabled = false }) {
  return (
    <label className="field">
      <span>{label}</span>
      <input type={type} value={value} disabled={disabled} onChange={(e) => onChange(e.target.value)} />
    </label>
  );
}

function SelectField({ label, value, onChange, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {children}
      </select>
    </label>
  );
}

function Metric({ label, value, accent }) {
  return (
    <div className="metric">
      <span>{label}</span>
      <strong className={accent}>{value}</strong>
    </div>
  );
}

function MiniLineChart({ data, yKey, kind = "equity" }) {
  const path = useMemo(() => {
    if (!data?.length) return "";
    const values = data.map((row) => Number(row[yKey])).filter((value) => Number.isFinite(value));
    if (!values.length) return "";
    const min = Math.min(...values);
    const max = Math.max(...values);
    const spread = max - min || 1;
    const width = 720;
    const height = 180;
    return data
      .map((row, index) => {
        const value = Number(row[yKey]);
        const x = (index / Math.max(data.length - 1, 1)) * width;
        const y = height - ((value - min) / spread) * height;
        return `${index === 0 ? "M" : "L"} ${x.toFixed(2)} ${y.toFixed(2)}`;
      })
      .join(" ");
  }, [data, yKey]);

  return (
    <svg className={`chart chart-${kind}`} viewBox="0 0 720 190" role="img" aria-label={`${kind} chart`}>
      <path d={path} />
      <line x1="0" x2="720" y1="184" y2="184" />
    </svg>
  );
}

function MonthlyBars({ data }) {
  const rows = data || [];
  const maxAbs = Math.max(...rows.map((row) => Math.abs(Number(row.pnl_lot || 0))), 1);
  return (
    <div className="monthly-bars">
      {rows.map((row) => {
        const value = Number(row.pnl_lot || 0);
        const height = Math.max(6, (Math.abs(value) / maxAbs) * 100);
        return (
          <div className="bar-column" key={row.month}>
            <div className="bar-track">
              <div className={`bar ${value >= 0 ? "bar-profit" : "bar-loss"}`} style={{ height: `${height}%` }} />
            </div>
            <span>{String(row.month).slice(2)}</span>
          </div>
        );
      })}
    </div>
  );
}

function MonthlyProfitTable({ data }) {
  const rows = data || [];
  const total = rows.reduce((sum, row) => sum + Number(row.pnl_lot || 0), 0);
  return (
    <table className="compact-table monthly-table">
      <thead>
        <tr>
          <th>Month</th>
          <th>Net PnL</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.month}>
            <td>{row.month}</td>
            <td className={tone(row.pnl_lot)}>{money(row.pnl_lot)}</td>
          </tr>
        ))}
        <tr className="total-row">
          <td>Total</td>
          <td className={tone(total)}>{money(total)}</td>
        </tr>
      </tbody>
    </table>
  );
}

function ExitReasonTable({ rows }) {
  const entries = Object.entries(rows || {});
  return (
    <section className="panel">
      <div className="panel-title">
        <h3>Exit Reasons</h3>
        <span>distribution</span>
      </div>
      {entries.length ? (
        <table className="compact-table">
          <tbody>
            {entries.map(([reason, count]) => (
              <tr key={reason}>
                <td>{reason}</td>
                <td>{num(count)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="empty-board compact-empty">
          <h2>No exits yet.</h2>
          <p>Run a backtest with trades to see the reason split.</p>
        </div>
      )}
    </section>
  );
}

function TradeDetailChart({ payload, loading, error }) {
  const candles = payload?.candles || [];
  const markers = payload?.markers || {};
  const chart = useMemo(() => {
    if (!candles.length) return null;
    const width = 920;
    const priceHeight = 280;
    const rsiHeight = 92;
    const left = 54;
    const top = 20;
    const gap = 28;
    const innerWidth = width - left - 24;
    const rsiTop = top + priceHeight + gap;
    const priceValues = candles
      .flatMap((row) => [row.high, row.low, row.zlema, markers.entry_price])
      .map(Number)
      .filter(Number.isFinite);
    const minPrice = Math.min(...priceValues);
    const maxPrice = Math.max(...priceValues);
    const priceSpread = maxPrice - minPrice || 1;
    const xFor = (index) => left + (index / Math.max(candles.length - 1, 1)) * innerWidth;
    const yPrice = (value) => top + priceHeight - ((Number(value) - minPrice) / priceSpread) * priceHeight;
    const yRsi = (value) => rsiTop + rsiHeight - (Number(value) / 100) * rsiHeight;
    const linePath = (key, yFn) =>
      candles
        .map((row, index) => ({ value: Number(row[key]), x: xFor(index) }))
        .filter((point) => Number.isFinite(point.value))
        .map((point, index) => `${index === 0 ? "M" : "L"} ${point.x.toFixed(2)} ${yFn(point.value).toFixed(2)}`)
        .join(" ");
    const closestIndex = (time) => {
      const target = time ? new Date(time).getTime() : Number.NaN;
      if (!Number.isFinite(target)) return -1;
      return candles.reduce(
        (best, row, index) => {
          const distance = Math.abs(new Date(row.time).getTime() - target);
          return distance < best.distance ? { index, distance } : best;
        },
        { index: -1, distance: Number.POSITIVE_INFINITY },
      ).index;
    };
    return {
      width,
      height: rsiTop + rsiHeight + 28,
      left,
      top,
      priceHeight,
      rsiTop,
      rsiHeight,
      xFor,
      yPrice,
      yRsi,
      zlemaPath: linePath("zlema", yPrice),
      rsiPath: linePath("rsi", yRsi),
      entryIndex: closestIndex(markers.entry_time),
      exitIndex: closestIndex(markers.exit_time),
      minPrice,
      maxPrice,
    };
  }, [candles, markers.entry_price, markers.entry_time, markers.exit_time]);

  if (loading) {
    return (
      <section className="panel trade-detail-panel">
        <div className="empty-board compact-empty">
          <h2>Loading trade chart...</h2>
          <p>Building the 15-minute candle view for this trade day.</p>
        </div>
      </section>
    );
  }

  if (error) {
    return (
      <section className="panel trade-detail-panel">
        <div className="error">{error}</div>
      </section>
    );
  }

  if (!payload || !chart) {
    return (
      <section className="panel trade-detail-panel">
        <div className="empty-board compact-empty">
          <h2>Select a trade from the ledger.</h2>
          <p>We will show that day&apos;s 15-minute candles with ZLEMA, RSI, and entry/exit markers.</p>
        </div>
      </section>
    );
  }

  const entryX = chart.entryIndex >= 0 ? chart.xFor(chart.entryIndex) : null;
  const exitX = chart.exitIndex >= 0 ? chart.xFor(chart.exitIndex) : null;

  return (
    <section className="panel trade-detail-panel">
      <div className="panel-title">
        <div>
          <h3>Trade Day Chart</h3>
          <span>
            {payload.trade_date} · {payload.timeframe} · ZLEMA {payload.params?.zlema_length} / RSI {payload.params?.rsi_length}
          </span>
        </div>
        <span>{markers.exit_reason || "selected trade"}</span>
      </div>
      <div className="trade-chart-wrap">
        <svg className="trade-chart" viewBox={`0 0 ${chart.width} ${chart.height}`} role="img" aria-label="Trade detail chart">
          <rect x={chart.left} y={chart.top} width={chart.width - chart.left - 24} height={chart.priceHeight} className="chart-zone" />
          <rect x={chart.left} y={chart.rsiTop} width={chart.width - chart.left - 24} height={chart.rsiHeight} className="chart-zone muted" />
          {[0, 0.5, 1].map((step) => {
            const y = chart.top + step * chart.priceHeight;
            const price = chart.maxPrice - step * (chart.maxPrice - chart.minPrice);
            return (
              <g key={`price-grid-${step}`}>
                <line x1={chart.left} x2={chart.width - 24} y1={y} y2={y} className="chart-grid-line" />
                <text x="8" y={y + 4} className="axis-label">
                  {price.toFixed(0)}
                </text>
              </g>
            );
          })}
          {[30, 50, 70].map((level) => (
            <g key={`rsi-grid-${level}`}>
              <line x1={chart.left} x2={chart.width - 24} y1={chart.yRsi(level)} y2={chart.yRsi(level)} className="chart-grid-line" />
              <text x="18" y={chart.yRsi(level) + 4} className="axis-label">
                {level}
              </text>
            </g>
          ))}
          {candles.map((row, index) => {
            const x = chart.xFor(index);
            const openY = chart.yPrice(row.open);
            const closeY = chart.yPrice(row.close);
            const bodyTop = Math.min(openY, closeY);
            const bodyHeight = Math.max(2, Math.abs(openY - closeY));
            const positive = Number(row.close) >= Number(row.open);
            return (
              <g key={row.time} className={row.body_ok ? "body-ok" : ""}>
                <line x1={x} x2={x} y1={chart.yPrice(row.high)} y2={chart.yPrice(row.low)} className={positive ? "wick up" : "wick down"} />
                <rect x={x - 4} y={bodyTop} width="8" height={bodyHeight} rx="2" className={positive ? "candle up" : "candle down"} />
              </g>
            );
          })}
          {chart.zlemaPath ? <path d={chart.zlemaPath} className="indicator-line zlema-line" /> : null}
          {chart.rsiPath ? <path d={chart.rsiPath} className="indicator-line rsi-line" /> : null}
          {entryX !== null ? (
            <g className="trade-marker entry-marker">
              <line x1={entryX} x2={entryX} y1={chart.top} y2={chart.rsiTop + chart.rsiHeight} />
              <text x={entryX + 6} y={chart.top + 16}>Entry {formatTime(markers.entry_time)}</text>
            </g>
          ) : null}
          {exitX !== null ? (
            <g className="trade-marker exit-marker">
              <line x1={exitX} x2={exitX} y1={chart.top} y2={chart.rsiTop + chart.rsiHeight} />
              <text x={exitX + 6} y={chart.top + 34}>Exit {formatTime(markers.exit_time)}</text>
            </g>
          ) : null}
          <text x={chart.left} y={chart.rsiTop - 8} className="axis-title">Spot candles + ZLEMA</text>
          <text x={chart.left} y={chart.height - 8} className="axis-title">RSI</text>
        </svg>
      </div>
      <div className="trade-detail-meta">
        <span>Entry: {formatDateTime(markers.entry_time)}</span>
        <span>Exit: {formatDateTime(markers.exit_time)}</span>
        <span>Spot entry: {markers.entry_price ? Number(markers.entry_price).toFixed(2) : "-"}</span>
      </div>
    </section>
  );
}

function StatusList({ items }) {
  return (
    <div className="status-list">
      {items.map((item) => (
        <div className="status-row" key={item.label}>
          <span>{item.label}</span>
          <strong className={item.accent}>{item.value}</strong>
        </div>
      ))}
    </div>
  );
}

function DataTable({ title, caption, columns, rows, onRowClick, selectedRow }) {
  return (
    <section className="panel">
      <div className="panel-title">
        <h3>{title}</h3>
        <span>{caption}</span>
      </div>
      {rows.length ? (
        <div className="table-wrap">
          <table className="ledger">
            <thead>
              <tr>
                {columns.map((column) => (
                  <th key={column.key}>{column.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, index) => (
                <tr
                  key={`${title}-${index}`}
                  className={`${onRowClick ? "clickable-row" : ""} ${selectedRow === row ? "selected-row" : ""}`}
                  onClick={() => onRowClick?.(row, index)}
                >
                  {columns.map((column) => {
                    const value = column.render ? column.render(row[column.key], row) : row[column.key];
                    return (
                      <td key={column.key} className={column.className ? column.className(row[column.key], row) : ""}>
                        {value ?? "-"}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <div className="empty-board compact-empty">
          <h2>No records yet.</h2>
          <p>{caption}</p>
        </div>
      )}
    </section>
  );
}

export default function App() {
  const [activeTab, setActiveTab] = useState("backtest");
  const [health, setHealth] = useState("Checking API");
  const [form, setForm] = useState(defaults);
  const [result, setResult] = useState(null);
  const [runAllResult, setRunAllResult] = useState(null);
  const [loading, setLoading] = useState(false);
  const [runAllLoading, setRunAllLoading] = useState(false);
  const [error, setError] = useState("");
  const [settingsName, setSettingsName] = useState("");
  const [savedSettings, setSavedSettings] = useState([]);
  const [selectedSetting, setSelectedSetting] = useState("");
  const [botStatus, setBotStatus] = useState(null);
  const [botMode, setBotMode] = useState("paper");
  const [botMessage, setBotMessage] = useState("");
  const [fyersLogin, setFyersLogin] = useState({ client_id: "", secret_key: "", redirect_uri: "", auth_code: "" });
  const [authUrl, setAuthUrl] = useState("");
  const [downloadForm, setDownloadForm] = useState({
    start_date: "",
    end_date: "",
    lookback_days: 30,
    strike_count: 20,
    max_symbols: 4,
    request_delay_seconds: 0.35,
    symbols: "",
  });
  const [downloadJob, setDownloadJob] = useState(null);
  const [downloadMessage, setDownloadMessage] = useState("");
  const [marketStatus, setMarketStatus] = useState(null);
  const [r2Status, setR2Status] = useState(null);
  const [r2Form, setR2Form] = useState(defaultR2Form);
  const [r2Job, setR2Job] = useState(null);
  const [runtimeBundle, setRuntimeBundle] = useState(null);
  const [tradingReadiness, setTradingReadiness] = useState(null);
  const [runtimeMessage, setRuntimeMessage] = useState("");

  const isZlemaBuy = form.strategy === "zlema_buy";
  const isOptionSellingPlaybook = form.strategy === "option_selling_playbook";
  const isWeeklyMultiRegime = form.strategy === "weekly_multi_regime";
  const isRealOptionsIronCondor = form.strategy === "real_options_iron_condor";
  const summary = result?.summary || {};
  const runtime = runtimeBundle?.runtime || {};
  const runtimeSnapshot = runtimeBundle?.snapshot || {};
  const fyersSession = botStatus?.fyers_session || {};

  async function refreshSettings() {
    try {
      const payload = await api("/api/strategy-settings");
      setSavedSettings(payload.items || []);
    } catch {
      setSavedSettings([]);
    }
  }

  async function refreshBotStatus() {
    try {
      const payload = await api("/api/buy-bot/status");
      setBotStatus(payload);
      if (payload?.fyers_session) {
        setFyersLogin((prev) => ({
          ...prev,
          client_id: prev.client_id || payload.fyers_session.client_id || "",
          redirect_uri: prev.redirect_uri || payload.fyers_session.redirect_uri || "",
        }));
      }
    } catch {
      setBotStatus(null);
    }
  }

  async function refreshMarketStatus() {
    try {
      setMarketStatus(await api("/api/market-data/status"));
    } catch (err) {
      setMarketStatus({ ok: false, warnings: [String(err.message || err)] });
    }
  }

  async function refreshR2Status() {
    try {
      setR2Status(await api("/api/r2/status"));
    } catch (err) {
      setR2Status({ ok: false, error: String(err.message || err) });
    }
  }

  async function refreshRuntimeStatus() {
    try {
      setRuntimeBundle(await api("/api/trading/runtime/status"));
    } catch {
      setRuntimeBundle(null);
    }
  }

  async function refreshTradingReadiness() {
    try {
      setTradingReadiness(await api("/api/trading/readiness"));
    } catch {
      setTradingReadiness(null);
    }
  }

  useEffect(() => {
    fetch("/api/health")
      .then((r) => r.json())
      .then(() => setHealth("API connected"))
      .catch(() => setHealth("API offline"));
    refreshSettings();
    refreshBotStatus();
    refreshMarketStatus();
    refreshR2Status();
    refreshRuntimeStatus();
    refreshTradingReadiness();
  }, []);

  useEffect(() => {
    const timer = setInterval(() => {
      refreshBotStatus();
      refreshRuntimeStatus();
      refreshTradingReadiness();
    }, 8000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!downloadJob?.job_id || !["queued", "running"].includes(downloadJob.status)) return undefined;
    const timer = setInterval(refreshDownloadJob, 3000);
    return () => clearInterval(timer);
  }, [downloadJob?.job_id, downloadJob?.status]);

  useEffect(() => {
    if (!r2Job?.job_id || !["queued", "running"].includes(r2Job.status)) return undefined;
    const timer = setInterval(() => refreshR2Job(r2Job.job_id), 3000);
    return () => clearInterval(timer);
  }, [r2Job?.job_id, r2Job?.status]);

  useEffect(() => {
    if (!["starting", "running", "stopping"].includes(runtime?.status)) return undefined;
    const timer = setInterval(() => {
      refreshRuntimeStatus();
      refreshTradingReadiness();
    }, 3000);
    return () => clearInterval(timer);
  }, [runtime?.status]);

  async function runBacktest() {
    setLoading(true);
    setError("");
    try {
      setResult(await api("/api/backtest", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(form) }));
    } catch (err) {
      setError(String(err.message || err));
    } finally {
      setLoading(false);
    }
  }

  async function runAllBacktests() {
    setRunAllLoading(true);
    setError("");
    try {
      setRunAllResult(await api("/api/backtest/run-all", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(form) }));
    } catch (err) {
      setError(String(err.message || err));
    } finally {
      setRunAllLoading(false);
    }
  }

  async function saveCurrentSettings() {
    if (!settingsName.trim()) {
      setError("Enter a strategy setting name before saving.");
      return;
    }
    try {
      const payload = await api("/api/strategy-settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: settingsName.trim(), settings: form }),
      });
      setSelectedSetting(payload.slug);
      refreshSettings();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function loadSelectedSettings(slug) {
    setSelectedSetting(slug);
    if (!slug) return;
    try {
      const payload = await api(`/api/strategy-settings/${encodeURIComponent(slug)}`);
      setForm({ ...defaults, ...payload.settings });
      setSettingsName(payload.name || slug);
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function generateFyersAuthUrl() {
    setError("");
    setBotMessage("");
    setAuthUrl("");
    try {
      const payload = await api("/api/fyers/auth-url", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fyersLogin),
      });
      setAuthUrl(payload.login_url);
      setBotMessage("Login URL ready. Complete the daily 2FA flow and the callback should save the token.");
      refreshBotStatus();
      refreshTradingReadiness();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function exchangeFyersToken() {
    try {
      const payload = await api("/api/fyers/token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(fyersLogin),
      });
      setBotMessage(`Access token saved: ${payload.access_token_masked}`);
      setFyersLogin((prev) => ({ ...prev, auth_code: "" }));
      refreshBotStatus();
      refreshTradingReadiness();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function saveBotConfig() {
    try {
      await api("/api/buy-bot/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ config: { ...form, strategy: "zlema_buy" } }),
      });
      setBotMessage("Trading parameters saved.");
      refreshBotStatus();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function checkBotReadiness() {
    try {
      const payload = await api("/api/buy-bot/readiness", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ config: { ...form, strategy: "zlema_buy" } }),
      });
      setBotStatus((prev) => ({ ...(prev || {}), readiness: payload }));
      setBotMessage(payload.ready ? "Backtest data gates pass." : "Some data gates still need attention.");
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function startBuyingBot() {
    try {
      const payload = await api("/api/trading/runtime/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: botMode, strategy: "zlema_buy", config: { ...form, strategy: "zlema_buy" } }),
      });
      setRuntimeBundle((prev) => ({ ...(prev || {}), runtime: payload, snapshot: prev?.snapshot || runtimeSnapshot }));
      setRuntimeMessage(`Trading runtime started in ${payload.mode || botMode} mode.`);
      refreshRuntimeStatus();
      refreshTradingReadiness();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function stopBuyingBot() {
    try {
      const payload = await api("/api/trading/runtime/stop", { method: "POST" });
      setRuntimeBundle((prev) => ({ ...(prev || {}), runtime: payload, snapshot: prev?.snapshot || runtimeSnapshot }));
      setRuntimeMessage("Trading runtime stopped.");
      refreshRuntimeStatus();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function startNiftyOptionsDownload() {
    try {
      const body = { ...downloadForm };
      if (!body.start_date || !body.end_date) {
        delete body.start_date;
        delete body.end_date;
      }
      const payload = await api("/api/utils/fyers/nifty-options-download", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      setDownloadJob(payload);
      setDownloadMessage("Download started.");
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function refreshDownloadJob() {
    if (!downloadJob?.job_id) return;
    try {
      setDownloadJob(await api(`/api/utils/fyers/nifty-options-download/${downloadJob.job_id}`));
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function cancelDownloadJob() {
    if (!downloadJob?.job_id) return;
    try {
      setDownloadJob(await api(`/api/utils/fyers/nifty-options-download/${downloadJob.job_id}/cancel`, { method: "POST" }));
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function startR2Job() {
    try {
      const payload = await api("/api/r2/sync", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(r2Form),
      });
      setR2Job(payload);
      setRuntimeMessage(`${payload.command} job queued.`);
      refreshR2Status();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  async function refreshR2Job(jobId = r2Job?.job_id) {
    if (!jobId) return;
    try {
      const payload = await api(`/api/r2/jobs/${jobId}`);
      setR2Job(payload);
      refreshR2Status();
    } catch (err) {
      setError(String(err.message || err));
    }
  }

  const sidebarTokenState = fyersSession?.has_access_token ? "Ready" : "Missing";

  return (
    <main className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <p>NIFTY Options Lab</p>
          <h1>Trading Workbench</h1>
          <span className="api-pill">{health}</span>
        </div>

        <nav className="sidebar-nav">
          {[
            ["backtest", "Backtest", "Run one strategy or compare both together"],
            ["trading", "Trading", "Monitor runtime, fills, positions, and readiness"],
            ["settings", "Settings", "Presets and FYERS daily authentication"],
            ["utils", "Utils", "Market cache, R2 sync, and data download tools"],
          ].map(([key, label, help]) => (
            <button key={key} className={activeTab === key ? "active" : ""} onClick={() => setActiveTab(key)}>
              <strong>{label}</strong>
              <span>{help}</span>
            </button>
          ))}
        </nav>

        <div className="sidebar-card">
          <span>FYERS Token</span>
          <strong className={fyersSession?.has_access_token ? "positive" : "negative"}>{sidebarTokenState}</strong>
        </div>
      </aside>

      <section className="workspace">
        {error ? <div className="error">{error}</div> : null}

        {activeTab === "backtest" && (
          <BacktestPage
            form={form}
            setForm={setForm}
            isZlemaBuy={isZlemaBuy}
            loading={loading}
            runBacktest={runBacktest}
            runAllBacktests={runAllBacktests}
            result={result}
            runAllResult={runAllResult}
            runAllLoading={runAllLoading}
            summary={summary}
          />
        )}

        {activeTab === "trading" && (
          <TradingPage
            botMode={botMode}
            setBotMode={setBotMode}
            botMessage={botMessage}
            runtimeMessage={runtimeMessage}
            runtime={runtime}
            runtimeSnapshot={runtimeSnapshot}
            tradingReadiness={tradingReadiness}
            fyersSession={fyersSession}
            saveBotConfig={saveBotConfig}
            checkBotReadiness={checkBotReadiness}
            startBuyingBot={startBuyingBot}
            stopBuyingBot={stopBuyingBot}
            refreshRuntimeStatus={refreshRuntimeStatus}
            refreshTradingReadiness={refreshTradingReadiness}
          />
        )}

        {activeTab === "settings" && (
          <SettingsPage
            settingsName={settingsName}
            setSettingsName={setSettingsName}
            savedSettings={savedSettings}
            selectedSetting={selectedSetting}
            loadSelectedSettings={loadSelectedSettings}
            saveCurrentSettings={saveCurrentSettings}
            fyersLogin={fyersLogin}
            setFyersLogin={setFyersLogin}
            authUrl={authUrl}
            botMessage={botMessage}
            fyersSession={fyersSession}
            tradingReadiness={tradingReadiness}
            generateFyersAuthUrl={generateFyersAuthUrl}
            exchangeFyersToken={exchangeFyersToken}
          />
        )}

        {activeTab === "utils" && (
          <UtilsPage
            marketStatus={marketStatus}
            refreshMarketStatus={refreshMarketStatus}
            r2Status={r2Status}
            r2Form={r2Form}
            setR2Form={setR2Form}
            r2Job={r2Job}
            startR2Job={startR2Job}
            refreshR2Status={refreshR2Status}
            refreshR2Job={refreshR2Job}
            downloadForm={downloadForm}
            setDownloadForm={setDownloadForm}
            downloadJob={downloadJob}
            downloadMessage={downloadMessage}
            startNiftyOptionsDownload={startNiftyOptionsDownload}
            refreshDownloadJob={refreshDownloadJob}
            cancelDownloadJob={cancelDownloadJob}
          />
        )}
      </section>
    </main>
  );
}

function BacktestPage({
  form,
  setForm,
  isZlemaBuy,
  loading,
  runBacktest,
  runAllBacktests,
  result,
  runAllResult,
  runAllLoading,
  summary,
}) {
  const isOptionSellingPlaybook = form.strategy === "option_selling_playbook";
  const isWeeklyMultiRegime = form.strategy === "weekly_multi_regime";
  const isRealOptionsIronCondor = form.strategy === "real_options_iron_condor";
  const isUnbiasedIronCondor = form.strategy === "unbiased_iron_condor" || isRealOptionsIronCondor;
  const combined = runAllResult?.combined || {};
  const strategies = runAllResult?.strategies || {};
  const [selectedTrade, setSelectedTrade] = useState(null);
  const [tradeChart, setTradeChart] = useState(null);
  const [tradeChartLoading, setTradeChartLoading] = useState(false);
  const [tradeChartError, setTradeChartError] = useState("");

  useEffect(() => {
    setSelectedTrade(null);
    setTradeChart(null);
    setTradeChartError("");
  }, [result]);

  async function openTrade(row) {
    setSelectedTrade(row);
    setTradeChart(null);
    setTradeChartError("");
    setTradeChartLoading(true);
    try {
      const payload = await api("/api/backtest/trade-chart", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ params: result?.params || form, trade: row }),
      });
      setTradeChart(payload);
    } catch (err) {
      setTradeChartError(err.message || "Could not load the trade chart.");
    } finally {
      setTradeChartLoading(false);
    }
  }

  return (
    <div className="page-stack">
      <header className="workspace-hero">
        <div>
          <p>Backtest</p>
          <h2>Research the setup, then compare how both strategies behave over the same period.</h2>
        </div>
        <div className="hero-actions">
          <button className="secondary-button hero-action" onClick={runAllBacktests} disabled={runAllLoading}>
            {runAllLoading ? "Running Both..." : "Run All Strategies"}
          </button>
          <button className="run-button hero-action" onClick={runBacktest} disabled={loading}>
            {loading ? "Running..." : "Run Selected Strategy"}
          </button>
        </div>
      </header>

      <div className="workspace-grid">
        <section className="panel">
          <div className="panel-title">
            <h3>Market Setup</h3>
            <span>strategy universe</span>
          </div>
          <div className="field-grid three-cols">
            <SelectField
              label="Strategy"
              value={form.strategy}
              onChange={(v) =>
                setForm((prev) => ({
                  ...prev,
                  strategy: v,
                  ...(v === "real_options_iron_condor"
                    ? { data_dir: "data/market_cache/options_full", unbiased_ic_pricing_mode: "options" }
                    : {}),
                }))
              }
            >
              <option value="credit_spread">Credit Spread Seller</option>
              <option value="zlema_buy">ZLEMA Option Buyer</option>
              <option value="option_selling_playbook">Option Selling Playbook</option>
              <option value="weekly_multi_regime">Weekly Multi-Regime Seller</option>
              <option value="unbiased_iron_condor">Unbiased Iron Condor</option>
              <option value="real_options_iron_condor">Real Options Iron Condor</option>
            </SelectField>
            <Field label="Start Date" type="date" value={form.start_date} onChange={(v) => setKey(setForm, "start_date", v)} />
            <Field label="End Date" type="date" value={form.end_date} onChange={(v) => setKey(setForm, "end_date", v)} />
            <Field label="Lots" value={form.num_lots} onChange={(v) => setKey(setForm, "num_lots", v)} />
            <SelectField label="Expiry Days" value={form.expiry_day_mode} onChange={(v) => setKey(setForm, "expiry_day_mode", v)}>
              <option value="all">All trading days</option>
              <option value="exclude">Exclude expiry days</option>
              <option value="only">Only expiry days</option>
            </SelectField>
            <SelectField label="Signal Source" value={form.signal_scope} onChange={(v) => setKey(setForm, "signal_scope", v)}>
              <option value="spot">Spot</option>
              <option value="nearest-expiry">Nearest expiry</option>
              <option value="all-expiries">All expiries</option>
            </SelectField>
          </div>
        </section>

        <section className="panel">
          <div className="panel-title">
            <h3>{isZlemaBuy ? "ZLEMA Rules" : isOptionSellingPlaybook ? "Playbook Rules" : isWeeklyMultiRegime ? "Weekly Multi-Regime Rules" : isUnbiasedIronCondor ? "Unbiased IC Rules" : "Spread Rules"}</h3>
            <span>entry design</span>
          </div>
          <div className="field-grid three-cols">
            {isZlemaBuy ? (
              <>
                <SelectField label="Direction" value={form.trade_side} onChange={(v) => setKey(setForm, "trade_side", v)}>
                  <option value="Both">Both</option>
                  <option value="CE only">CE only</option>
                  <option value="PE only">PE only</option>
                </SelectField>
                <SelectField label="Strike Selection" value={form.strike_selection} onChange={(v) => setKey(setForm, "strike_selection", v)}>
                  <option value="ITM">ITM</option>
                  <option value="ATM">ATM</option>
                  <option value="OTM">OTM</option>
                </SelectField>
                <Field label="Strike Offset" value={form.strike_offset_points} onChange={(v) => setKey(setForm, "strike_offset_points", v)} />
                <Field label="Max Trades/Day" value={form.max_trades_per_day} onChange={(v) => setKey(setForm, "max_trades_per_day", v)} />
                <Field label="Cooldown Bars" value={form.cooldown_bars} onChange={(v) => setKey(setForm, "cooldown_bars", v)} />
                <Field label="ZLEMA Length" value={form.zlema_length} onChange={(v) => setKey(setForm, "zlema_length", v)} />
                <Field label="Slope Bars" value={form.zlema_slope_bars} onChange={(v) => setKey(setForm, "zlema_slope_bars", v)} />
                <Field label="Min Body %" value={form.min_body_pct} onChange={(v) => setKey(setForm, "min_body_pct", v)} />
                <Field label="RSI Bull Min" value={form.rsi_bull_min} onChange={(v) => setKey(setForm, "rsi_bull_min", v)} />
                <Field label="RSI Bull Max" value={form.rsi_bull_max} onChange={(v) => setKey(setForm, "rsi_bull_max", v)} />
                <Field label="RSI Bear Min" value={form.rsi_bear_min} onChange={(v) => setKey(setForm, "rsi_bear_min", v)} />
                <Field label="RSI Bear Max" value={form.rsi_bear_max} onChange={(v) => setKey(setForm, "rsi_bear_max", v)} />
                <SelectField label="Pullback Filter" value={String(form.use_pullback)} onChange={(v) => setKey(setForm, "use_pullback", v === "true")}>
                  <option value="true">Enabled</option>
                  <option value="false">Disabled</option>
                </SelectField>
                <Field label="Pullback Bars" value={form.pullback_bars} onChange={(v) => setKey(setForm, "pullback_bars", v)} />
                <SelectField label="HTF Filter" value={String(form.use_htf_trend)} onChange={(v) => setKey(setForm, "use_htf_trend", v === "true")}>
                  <option value="true">Enabled</option>
                  <option value="false">Disabled</option>
                </SelectField>
              </>
            ) : isOptionSellingPlaybook ? (
              <>
                <SelectField label="Structure" value={form.option_selling_kind} onChange={(v) => setKey(setForm, "option_selling_kind", v)}>
                  <option value="iron_fly">Iron Fly (Defined Risk)</option>
                  <option value="iron_condor">Iron Condor (Defined Risk)</option>
                  <option value="short_straddle">Short Straddle (Benchmark)</option>
                  <option value="short_strangle">Short Strangle (Benchmark)</option>
                </SelectField>
                <Field label="Entry Time" value={form.option_selling_entry_time} onChange={(v) => setKey(setForm, "option_selling_entry_time", v)} />
                <Field label="Exit Time" value={form.option_selling_exit_time} onChange={(v) => setKey(setForm, "option_selling_exit_time", v)} />
                <Field label="Wing (strikes)" value={form.option_selling_wing} onChange={(v) => setKey(setForm, "option_selling_wing", v)} />
                <Field label="Short OTM" value={form.option_selling_short_otm} onChange={(v) => setKey(setForm, "option_selling_short_otm", v)} />
                <Field label="Long OTM" value={form.option_selling_long_otm} onChange={(v) => setKey(setForm, "option_selling_long_otm", v)} />
                <Field label="Min DTE" value={form.option_selling_min_dte} onChange={(v) => setKey(setForm, "option_selling_min_dte", v)} />
                <Field label="Max DTE" value={form.option_selling_max_dte} onChange={(v) => setKey(setForm, "option_selling_max_dte", v)} />
                <Field label="Min Credit" value={form.option_selling_min_credit} onChange={(v) => setKey(setForm, "option_selling_min_credit", v)} />
                <Field label="Max Credit (0=off)" value={form.option_selling_max_credit} onChange={(v) => setKey(setForm, "option_selling_max_credit", v)} />
              </>
            ) : isWeeklyMultiRegime ? (
              <>
                <Field label="Short target premium" value={form.short_target} onChange={(v) => setKey(setForm, "short_target", v)} />
                <Field label="Wing distance (strikes)" value={form.wing_distance_strikes} onChange={(v) => setKey(setForm, "wing_distance_strikes", v)} />
                <Field label="VIX threshold floor" value={form.vix_floor} onChange={(v) => setKey(setForm, "vix_floor", v)} />
                <SelectField label="Bull Strategy" value={form.bull_strategy} onChange={(v) => setKey(setForm, "bull_strategy", v)}>
                  <option value="put_spread">Put Credit Spread</option>
                  <option value="iron_condor">Iron Condor</option>
                  <option value="none">None (Cash)</option>
                </SelectField>
                <SelectField label="Bear Strategy" value={form.bear_strategy} onChange={(v) => setKey(setForm, "bear_strategy", v)}>
                  <option value="call_spread">Call Credit Spread</option>
                  <option value="iron_condor">Iron Condor</option>
                  <option value="none">None (Cash)</option>
                </SelectField>
                <SelectField label="Consolidation Strategy" value={form.consolidation_strategy} onChange={(v) => setKey(setForm, "consolidation_strategy", v)}>
                  <option value="iron_condor">Iron Condor</option>
                  <option value="put_spread">Put Credit Spread</option>
                  <option value="call_spread">Call Credit Spread</option>
                  <option value="none">None (Cash)</option>
                </SelectField>
              </>
            ) : isUnbiasedIronCondor ? (
              <>
                {isRealOptionsIronCondor ? (
                  <Field label="Options Dir" value={form.data_dir} onChange={(v) => setKey(setForm, "data_dir", v)} />
                ) : (
                  <SelectField label="Pricing Mode" value={form.unbiased_ic_pricing_mode} onChange={(v) => setKey(setForm, "unbiased_ic_pricing_mode", v)}>
                    <option value="synthetic">Synthetic Proxy</option>
                    <option value="options">Existing Options Data</option>
                  </SelectField>
                )}
                <Field label="Range Details CSV" value={form.unbiased_ic_range_details_file} onChange={(v) => setKey(setForm, "unbiased_ic_range_details_file", v)} />
                <Field label="VIX File" value={form.vix_file} onChange={(v) => setKey(setForm, "vix_file", v)} />
                <Field label="VIX Lag Min" value={form.vix_publication_lag_minutes} onChange={(v) => setKey(setForm, "vix_publication_lag_minutes", v)} />
                <Field label="Short Call Dist %" value={form.unbiased_ic_short_call_distance_pct} onChange={(v) => setKey(setForm, "unbiased_ic_short_call_distance_pct", v)} />
                <Field label="Short Put Dist %" value={form.unbiased_ic_short_put_distance_pct} onChange={(v) => setKey(setForm, "unbiased_ic_short_put_distance_pct", v)} />
                <Field label="Long Call Dist %" value={form.unbiased_ic_long_call_distance_pct} onChange={(v) => setKey(setForm, "unbiased_ic_long_call_distance_pct", v)} />
                <Field label="Long Put Dist %" value={form.unbiased_ic_long_put_distance_pct} onChange={(v) => setKey(setForm, "unbiased_ic_long_put_distance_pct", v)} />
                <Field label="Spot Stop Up %" value={form.unbiased_ic_spot_stop_upside_pct} onChange={(v) => setKey(setForm, "unbiased_ic_spot_stop_upside_pct", v)} />
                <Field label="Spot Stop Down %" value={form.unbiased_ic_spot_stop_downside_pct} onChange={(v) => setKey(setForm, "unbiased_ic_spot_stop_downside_pct", v)} />
                <Field label="VIX Spike Stop %" value={form.unbiased_ic_vix_spike_pct} onChange={(v) => setKey(setForm, "unbiased_ic_vix_spike_pct", v)} />
              </>
            ) : (
              <>
                <Field label="Entry From" value={form.entry_start} onChange={(v) => setKey(setForm, "entry_start", v)} />
                <Field label="Entry Until" value={form.entry_end} onChange={(v) => setKey(setForm, "entry_end", v)} />
                <Field label="Exit Time" value={form.exit_time} onChange={(v) => setKey(setForm, "exit_time", v)} />
                <Field label="Short OTM" value={form.short_otm} onChange={(v) => setKey(setForm, "short_otm", v)} />
                <Field label="Long OTM" value={form.long_otm} onChange={(v) => setKey(setForm, "long_otm", v)} />
                <Field
                  label="BE Trigger"
                  value={form.breakeven_trigger_pct_credit}
                  onChange={(v) => setKey(setForm, "breakeven_trigger_pct_credit", v)}
                />
              </>
            )}
          </div>
        </section>

        <section className="panel">
          <div className="panel-title">
            <h3>Risk & Costs</h3>
            <span>execution assumptions</span>
          </div>
          <div className="field-grid three-cols">
            <Field
              label="Target"
              value={isZlemaBuy ? form.full_target_pct : isOptionSellingPlaybook ? form.option_selling_target_pct : isWeeklyMultiRegime ? form.profit_target_pct : isUnbiasedIronCondor ? form.unbiased_ic_gross_credit_pct : form.profit_target_pct_credit}
              onChange={(v) =>
                setKey(setForm, isZlemaBuy ? "full_target_pct" : isOptionSellingPlaybook ? "option_selling_target_pct" : isWeeklyMultiRegime ? "profit_target_pct" : isUnbiasedIronCondor ? "unbiased_ic_gross_credit_pct" : "profit_target_pct_credit", v)
              }
            />
            <Field
              label="Stop"
              value={isZlemaBuy ? form.stop_loss_pct : isOptionSellingPlaybook ? form.option_selling_stop_pct : isUnbiasedIronCondor ? form.unbiased_ic_spot_stop_loss_multiple : form.stop_loss_pct_credit}
              onChange={(v) =>
                setKey(setForm, isZlemaBuy ? "stop_loss_pct" : isOptionSellingPlaybook ? "option_selling_stop_pct" : isUnbiasedIronCondor ? "unbiased_ic_spot_stop_loss_multiple" : "stop_loss_pct_credit", v)
              }
            />
            {isZlemaBuy ? (
              <>
                <Field label="Partial Exit %" value={form.partial_exit_pct} onChange={(v) => setKey(setForm, "partial_exit_pct", v)} />
                <Field label="Move SL After %" value={form.sl_change_pct} onChange={(v) => setKey(setForm, "sl_change_pct", v)} />
                <Field label="Adverse Exit Min" value={form.adverse_exit_minutes} onChange={(v) => setKey(setForm, "adverse_exit_minutes", v)} />
              </>
            ) : null}
            {isUnbiasedIronCondor ? (
              <>
                <Field label="Wing Debit %" value={form.unbiased_ic_wing_debit_pct} onChange={(v) => setKey(setForm, "unbiased_ic_wing_debit_pct", v)} />
                <Field label="VIX Loss Mult" value={form.unbiased_ic_vix_loss_multiple} onChange={(v) => setKey(setForm, "unbiased_ic_vix_loss_multiple", v)} />
                <Field label="Friction/Side %" value={form.unbiased_ic_friction_pct_per_side} onChange={(v) => setKey(setForm, "unbiased_ic_friction_pct_per_side", v)} />
                <Field label="Margin/Lot" value={form.unbiased_ic_margin_per_lot} onChange={(v) => setKey(setForm, "unbiased_ic_margin_per_lot", v)} />
                <Field label="Nifty Lot Size" value={form.unbiased_ic_lot_size} onChange={(v) => setKey(setForm, "unbiased_ic_lot_size", v)} />
              </>
            ) : null}
            <Field label="Slippage" value={form.slippage_per_unit} onChange={(v) => setKey(setForm, "slippage_per_unit", v)} />
            <Field label="Brokerage" value={form.brokerage_per_order} onChange={(v) => setKey(setForm, "brokerage_per_order", v)} />
          </div>
        </section>

        {isZlemaBuy ? (
          <section className="panel">
            <div className="panel-title">
              <h3>Session Windows</h3>
              <span>timing and exits</span>
            </div>
            <div className="field-grid three-cols">
              <Field label="Morning Start" value={form.morning_start} onChange={(v) => setKey(setForm, "morning_start", v)} />
              <Field label="Morning End" value={form.morning_end} onChange={(v) => setKey(setForm, "morning_end", v)} />
              <Field label="Afternoon Start" value={form.afternoon_start} onChange={(v) => setKey(setForm, "afternoon_start", v)} />
              <Field label="Afternoon End" value={form.afternoon_end} onChange={(v) => setKey(setForm, "afternoon_end", v)} />
              <Field label="Squareoff Start" value={form.squareoff_start} onChange={(v) => setKey(setForm, "squareoff_start", v)} />
              <Field label="Squareoff End" value={form.squareoff_end} onChange={(v) => setKey(setForm, "squareoff_end", v)} />
            </div>
          </section>
        ) : null}
      </div>

      <section className="results-stack">
        <div className="analysis-header">
          <div>
            <p>Strategy Analytics</p>
            <h2>
              {result?.params?.strategy === "zlema_buy"
                ? "ZLEMA option buying report"
                : result?.params?.strategy === "option_selling_playbook"
                ? "Option selling playbook report"
                : result?.params?.strategy === "weekly_multi_regime"
                ? "Weekly Multi-Regime seller report"
                : result?.params?.strategy === "unbiased_iron_condor"
                ? "Unbiased Iron Condor report"
                : result?.params?.strategy === "real_options_iron_condor"
                ? "Real Options Iron Condor report"
                : "Credit spread report"}
            </h2>
          </div>
          <span>{result ? `${result.trades_total} trades` : "Ready"}</span>
        </div>

        {result ? (
          <>
            <div className="metric-grid">
              <Metric label="Net PnL" value={money(summary.total_pnl_lot)} accent={tone(summary.total_pnl_lot)} />
              <Metric label="Win Rate" value={pct(summary.win_rate)} />
              <Metric label="Avg Monthly" value={money(summary.avg_monthly_pnl_lot)} />
              <Metric label="Charges" value={money(result.charges_total)} accent="negative" />
              <Metric label="Best Trade" value={money(result.best_trade)} accent="positive" />
              <Metric label="Worst Trade" value={money(result.worst_trade)} accent="negative" />
              <Metric label="Rec. Capital" value={money(result.capital_required?.recommended_with_buffer)} />
              <Metric label="Rows" value={result.trades_preview_count} />
            </div>

            <div className="chart-grid">
              <section className="panel">
                <div className="panel-title">
                  <h3>Equity Curve</h3>
                  <span>{result.equity_curve?.length || 0} points</span>
                </div>
                {result.equity_curve?.length ? (
                  <MiniLineChart data={result.equity_curve} yKey="equity" kind="equity" />
                ) : (
                  <div className="empty-board compact-empty">
                    <h2>No equity curve yet.</h2>
                    <p>Trades are needed to build the curve.</p>
                  </div>
                )}
              </section>

              <section className="panel">
                <div className="panel-title">
                  <h3>Drawdown</h3>
                  <span>{result.drawdown_curve?.length || 0} points</span>
                </div>
                {result.drawdown_curve?.length ? (
                  <MiniLineChart data={result.drawdown_curve} yKey="drawdown" kind="drawdown" />
                ) : (
                  <div className="empty-board compact-empty">
                    <h2>No drawdown yet.</h2>
                    <p>Drawdown appears once trades are available.</p>
                  </div>
                )}
              </section>
            </div>

            <div className="lower-grid">
              <section className="panel">
                <div className="panel-title">
                  <h3>Monthly PnL</h3>
                  <span>{result.monthly_pnl?.length || 0} months</span>
                </div>
                {result.monthly_pnl?.length ? (
                  <div className="monthly-profit-layout">
                    <MonthlyBars data={result.monthly_pnl} />
                    <MonthlyProfitTable data={result.monthly_pnl} />
                  </div>
                ) : (
                  <div className="empty-board compact-empty">
                    <h2>No monthly bars yet.</h2>
                    <p>Monthly aggregation appears after a run with trades.</p>
                  </div>
                )}
              </section>

              <ExitReasonTable rows={result.exit_reason_counts} />
            </div>

            <TradeDetailChart payload={tradeChart} loading={tradeChartLoading} error={tradeChartError} />

            <DataTable
              title="Trade Ledger"
              caption="click any row to inspect the trade day"
              columns={[
                { key: "trade_date", label: "Date" },
                { key: "entry_time", label: "Entry", render: (value) => formatTime(value) },
                { key: "exit_time", label: "Exit", render: (value) => formatTime(value) },
                { key: "side", label: "Side" },
                { key: "expiry", label: "Expiry" },
                { key: "pnl_lot", label: "Net", render: (value) => money(value), className: (value) => tone(value) },
                { key: "exit_reason", label: "Reason" },
              ]}
              rows={result.trades_preview || []}
              selectedRow={selectedTrade}
              onRowClick={openTrade}
            />
          </>
        ) : (
          <div className="empty-board compact-empty">
            <h2>Choose parameters, then run a backtest.</h2>
            <p>The single-strategy report appears here, with the combined run just below it.</p>
          </div>
        )}
      </section>

      <section className="panel">
        <div className="panel-title">
          <h3>Run-All Comparison</h3>
          <span>{runAllResult ? runAllResult.parent_run_id : "not run yet"}</span>
        </div>
        {runAllResult ? (
          <>
            <div className="metric-grid">
              <Metric label="Combined PnL" value={money(combined.total_pnl_lot)} accent={tone(combined.total_pnl_lot)} />
              <Metric label="Combined Trades" value={num(combined.total_trades)} />
              <Metric label="Combined Charges" value={money(combined.total_charges)} accent="negative" />
              <Metric label="Rec. Capital" value={money(combined.recommended_capital)} />
            </div>
            <div className="workspace-grid two-cols">
              {Object.entries(strategies).map(([key, item]) => (
                <div className="subpanel" key={key}>
                  <div className="subpanel-head">
                    <strong>{key === "credit_spread" ? "Credit Spread" : "ZLEMA Buy"}</strong>
                    <span>{item.run?.run_id || "-"}</span>
                  </div>
                  <StatusList
                    items={[
                      { label: "PnL", value: money(item.summary?.total_pnl_lot), accent: tone(item.summary?.total_pnl_lot) },
                      { label: "Trades", value: num(item.trades_total) },
                      { label: "Win Rate", value: pct(item.summary?.win_rate) },
                      { label: "Capital", value: money(item.capital_required?.recommended_with_buffer) },
                    ]}
                  />
                </div>
              ))}
            </div>
          </>
        ) : (
          <div className="empty-board compact-empty">
            <h2>Run both strategies together.</h2>
            <p>This view compares the same date range with a shared loader so the numbers stay aligned.</p>
          </div>
        )}
      </section>
    </div>
  );
}

function TradingPage({
  botMode,
  setBotMode,
  botMessage,
  runtimeMessage,
  runtime,
  runtimeSnapshot,
  tradingReadiness,
  fyersSession,
  saveBotConfig,
  checkBotReadiness,
  startBuyingBot,
  stopBuyingBot,
  refreshRuntimeStatus,
  refreshTradingReadiness,
}) {
  const paperFills = runtimeSnapshot?.paper_fills || [];
  const paperPositions = runtimeSnapshot?.paper_positions || [];
  const riskEvents = runtimeSnapshot?.risk_events || [];
  const auditLogs = runtimeSnapshot?.audit_logs || [];
  const readinessChecks = tradingReadiness?.checks || [];

  return (
    <div className="page-stack">
      <header className="workspace-hero trading-hero">
        <div>
          <p>Trading</p>
          <h2>Operate the runtime with a clear view of readiness, socket state, fills, and positions.</h2>
        </div>
        <span className={runtime?.status === "running" ? "live-pill" : "idle-pill"}>{runtime?.status || "not started"}</span>
      </header>

      <div className="workspace-grid two-cols">
        <section className="panel">
          <div className="panel-title">
            <h3>Runtime Controls</h3>
            <span>ZLEMA paper/live shell</span>
          </div>
          <div className="field-grid">
            <SelectField label="Runtime Mode" value={botMode} onChange={setBotMode}>
              <option value="paper">Paper</option>
              <option value="live">Live readiness only</option>
            </SelectField>
            <Field label="Strategy" value="zlema_buy" disabled onChange={() => {}} />
          </div>
          <div className="bot-actions">
            <button className="secondary-button" onClick={saveBotConfig}>
              Save Params
            </button>
            <button className="secondary-button" onClick={checkBotReadiness}>
              Check Data Gates
            </button>
            <button className="secondary-button" onClick={refreshTradingReadiness}>
              Refresh Readiness
            </button>
            <button className="secondary-button" onClick={refreshRuntimeStatus}>
              Refresh Runtime
            </button>
            <button className="run-button" onClick={startBuyingBot}>
              Start Runtime
            </button>
            <button className="danger-button" onClick={stopBuyingBot}>
              Stop Runtime
            </button>
          </div>
          {runtimeMessage ? <div className="bot-message">{runtimeMessage}</div> : null}
          {botMessage ? <div className="bot-message">{botMessage}</div> : null}
        </section>

        <section className="panel">
          <div className="panel-title">
            <h3>Runtime Status</h3>
            <span>{runtime?.session_id || "no session yet"}</span>
          </div>
          <div className="bot-status-grid">
            <Metric label="Mode" value={runtime?.mode || "paper"} />
            <Metric label="Heartbeat" value={runtime?.last_heartbeat ? formatDateTime(runtime.last_heartbeat) : "-"} />
            <Metric label="Data WS" value={runtime?.data_ws?.connected ? "Connected" : "Waiting"} accent={runtime?.data_ws?.connected ? "positive" : "negative"} />
            <Metric label="Order WS" value={runtime?.order_ws?.connected ? "Connected" : "Waiting"} accent={runtime?.order_ws?.connected ? "positive" : "negative"} />
          </div>
          <div className="workspace-grid two-cols">
            <div className="subpanel">
              <div className="subpanel-head">
                <strong>Broker Session</strong>
                <span>{fyersSession?.saved_at ? formatDateTime(fyersSession.saved_at) : "not saved"}</span>
              </div>
              <StatusList
                items={[
                  { label: "Token", value: fyersSession?.has_access_token ? "Saved" : "Missing", accent: fyersSession?.has_access_token ? "positive" : "negative" },
                  { label: "Client ID", value: fyersSession?.client_id || "-" },
                  { label: "Redirect URI", value: fyersSession?.redirect_uri || "-" },
                  { label: "Token Mask", value: fyersSession?.access_token_masked || "-" },
                ]}
              />
            </div>
            <div className="subpanel">
              <div className="subpanel-head">
                <strong>Socket Diagnostics</strong>
                <span>actual connection state</span>
              </div>
              <StatusList
                items={[
                  { label: "Data last connect", value: runtime?.data_ws?.last_connect_at ? formatDateTime(runtime.data_ws.last_connect_at) : "-" },
                  { label: "Data last error", value: runtime?.data_ws?.last_error || "-" },
                  { label: "Order last connect", value: runtime?.order_ws?.last_connect_at ? formatDateTime(runtime.order_ws.last_connect_at) : "-" },
                  { label: "Order last error", value: runtime?.order_ws?.last_error || "-" },
                ]}
              />
            </div>
          </div>
        </section>
      </div>

      <section className="panel">
        <div className="panel-title">
          <h3>Live Readiness</h3>
          <span>{tradingReadiness?.ready ? "all clear" : "gates pending"}</span>
        </div>
        <div className="readiness-grid">
          {readinessChecks.map((check) => (
            <div className={`readiness-chip ${check.ok ? "ok" : "bad"}`} key={check.label}>
              <strong>{check.ok ? "PASS" : "WAIT"}</strong>
              <span>{check.label}</span>
              <small>{check.detail}</small>
            </div>
          ))}
        </div>
      </section>

      <div className="workspace-grid two-cols">
        <DataTable
          title="Paper Fills"
          caption="latest fills from the runtime"
          columns={[
            { key: "created_at", label: "Time", render: (value) => formatDateTime(value) },
            { key: "symbol", label: "Symbol" },
            { key: "side", label: "Side" },
            { key: "quantity", label: "Qty", render: (value) => num(value) },
            { key: "price", label: "Price", render: (value) => money(value) },
          ]}
          rows={paperFills}
        />

        <DataTable
          title="Paper Positions"
          caption="current stored paper positions"
          columns={[
            { key: "symbol", label: "Symbol" },
            { key: "side", label: "Side" },
            { key: "quantity", label: "Qty", render: (value) => num(value) },
            { key: "avg_price", label: "Avg", render: (value) => money(value) },
            { key: "status", label: "Status" },
          ]}
          rows={paperPositions}
        />
      </div>

      <div className="workspace-grid two-cols">
        <DataTable
          title="Risk Events"
          caption="approvals and rejections"
          columns={[
            { key: "created_at", label: "Time", render: (value) => formatDateTime(value) },
            { key: "symbol", label: "Symbol" },
            { key: "decision", label: "Decision", className: (value) => (value === "approved" ? "positive" : "negative") },
            { key: "reason", label: "Reason" },
          ]}
          rows={riskEvents}
        />

        <section className="panel">
          <div className="panel-title">
            <h3>Audit Log</h3>
            <span>latest runtime messages</span>
          </div>
          <div className="event-log">
            {auditLogs.length ? (
              auditLogs.slice(0, 15).map((event, index) => (
                <div className={`event event-${event.level}`} key={`${event.created_at}-${index}`}>
                  <span>{formatDateTime(event.created_at)}</span>
                  <strong>{event.level}</strong>
                  <p>{event.message}</p>
                </div>
              ))
            ) : (
              <div className="empty-board compact-empty">
                <h2>No runtime events yet.</h2>
                <p>Once the runtime starts, this log will show risk, fill, and lifecycle events.</p>
              </div>
            )}
          </div>
        </section>
      </div>
    </div>
  );
}

function SettingsPage({
  settingsName,
  setSettingsName,
  savedSettings,
  selectedSetting,
  loadSelectedSettings,
  saveCurrentSettings,
  fyersLogin,
  setFyersLogin,
  authUrl,
  botMessage,
  fyersSession,
  tradingReadiness,
  generateFyersAuthUrl,
  exchangeFyersToken,
}) {
  const authStatus = useMemo(() => {
    const checks = tradingReadiness?.checks || [];
    return checks.find((item) => item.label === "FYERS access token saved");
  }, [tradingReadiness]);

  return (
    <div className="page-stack">
      <header className="workspace-hero">
        <div>
          <p>Settings</p>
          <h2>Keep presets here, and manage the daily FYERS authentication cycle safely.</h2>
        </div>
      </header>

      <div className="workspace-grid two-cols">
        <section className="panel">
          <div className="panel-title">
            <h3>Saved Strategy Presets</h3>
            <span>reuse known setups</span>
          </div>
          <div className="field-grid">
            <Field label="Setting Name" value={settingsName} onChange={setSettingsName} />
            <SelectField label="Load Setting" value={selectedSetting} onChange={loadSelectedSettings}>
              <option value="">Select saved setting</option>
              {savedSettings.map((item) => (
                <option key={item.slug} value={item.slug}>
                  {item.name}
                </option>
              ))}
            </SelectField>
          </div>
          <button className="secondary-button" onClick={saveCurrentSettings}>
            Save Current Settings
          </button>
        </section>

        <section className="panel">
          <div className="panel-title">
            <h3>FYERS Login</h3>
            <span>daily 2FA flow</span>
          </div>
          <div className="strategy-note">
            Generate the login URL, complete the FYERS 2FA flow, and let the callback save the token. Manual auth-code paste is only the fallback.
          </div>
          <div className="field-grid">
            <Field label="Client ID" value={fyersLogin.client_id} onChange={(v) => setFyersLogin((p) => ({ ...p, client_id: v }))} />
            <Field label="App Secret" value={fyersLogin.secret_key} onChange={(v) => setFyersLogin((p) => ({ ...p, secret_key: v }))} />
            <Field label="Redirect URI" value={fyersLogin.redirect_uri} onChange={(v) => setFyersLogin((p) => ({ ...p, redirect_uri: v }))} />
            <Field label="Auth Code Fallback" value={fyersLogin.auth_code} onChange={(v) => setFyersLogin((p) => ({ ...p, auth_code: v }))} />
          </div>
          <div className="bot-actions">
            <button className="secondary-button" onClick={generateFyersAuthUrl}>
              Generate Login URL
            </button>
            <button className="secondary-button" onClick={exchangeFyersToken}>
              Save Access Token
            </button>
          </div>
          {authUrl ? (
            <a className="auth-link" href={authUrl} target="_blank" rel="noreferrer">
              Open FYERS Login
            </a>
          ) : null}
          {botMessage ? <div className="bot-message">{botMessage}</div> : null}
        </section>
      </div>

      <section className="panel">
        <div className="panel-title">
          <h3>Saved Broker Session</h3>
          <span>{authStatus?.ok ? "ready" : "waiting"}</span>
        </div>
        <div className="workspace-grid two-cols">
          <div className="subpanel">
            <div className="subpanel-head">
              <strong>Session Snapshot</strong>
              <span>{fyersSession?.saved_at ? formatDateTime(fyersSession.saved_at) : "not saved"}</span>
            </div>
            <StatusList
              items={[
                { label: "Access Token", value: fyersSession?.has_access_token ? "Saved" : "Missing", accent: fyersSession?.has_access_token ? "positive" : "negative" },
                { label: "Client ID", value: fyersSession?.client_id || "-" },
                { label: "Redirect URI", value: fyersSession?.redirect_uri || "-" },
                { label: "Masked Token", value: fyersSession?.access_token_masked || "-" },
              ]}
            />
          </div>
          <div className="subpanel">
            <div className="subpanel-head">
              <strong>What To Expect</strong>
              <span>practical flow</span>
            </div>
            <div className="note-list">
              <p>1. Generate the auth URL from this page.</p>
              <p>2. Complete login and 2FA on FYERS.</p>
              <p>3. Let the callback store the token automatically.</p>
              <p>4. Return to Trading and confirm readiness plus websocket connection state.</p>
            </div>
          </div>
        </div>
      </section>
    </div>
  );
}

function UtilsPage({
  marketStatus,
  refreshMarketStatus,
  r2Status,
  r2Form,
  setR2Form,
  r2Job,
  startR2Job,
  refreshR2Status,
  refreshR2Job,
  downloadForm,
  setDownloadForm,
  downloadJob,
  downloadMessage,
  startNiftyOptionsDownload,
  refreshDownloadJob,
  cancelDownloadJob,
}) {
  const marketStats = marketStatus?.stats || {};
  const r2Jobs = r2Status?.jobs || [];

  return (
    <div className="page-stack">
      <header className="workspace-hero">
        <div>
          <p>Utils</p>
          <h2>Watch the local market cache, move data to R2, and trigger historical FYERS downloads.</h2>
        </div>
      </header>

      <div className="workspace-grid two-cols">
        <section className="panel">
          <div className="panel-title">
            <h3>Market Cache Status</h3>
            <span>{marketStatus?.ok ? "ready" : "needs attention"}</span>
          </div>
          <div className="bot-actions single-row">
            <button className="secondary-button" onClick={refreshMarketStatus}>
              Refresh Cache Status
            </button>
          </div>
          {marketStatus ? (
            <>
              <div className="metric-grid">
                <Metric label="Trade Dates" value={num(marketStatus.trade_dates)} />
                <Metric label="Option Rows" value={num(marketStats.option_rows)} />
                <Metric label="Spot Rows" value={num(marketStats.spot_rows)} />
                <Metric label="Date Range" value={marketStatus.date_min && marketStatus.date_max ? `${marketStatus.date_min} -> ${marketStatus.date_max}` : "-"} />
              </div>
              <div className="workspace-grid two-cols">
                <div className="subpanel">
                  <div className="subpanel-head">
                    <strong>Storage Paths</strong>
                    <span>local cache</span>
                  </div>
                  <StatusList
                    items={[
                      { label: "Manifest", value: marketStatus.manifest?.exists ? "Present" : "Missing", accent: marketStatus.manifest?.exists ? "positive" : "negative" },
                      { label: "DuckDB", value: marketStatus.duckdb?.exists ? "Present" : "Missing", accent: marketStatus.duckdb?.exists ? "positive" : "negative" },
                      { label: "Spot", value: marketStatus.spot?.exists ? "Present" : "Missing", accent: marketStatus.spot?.exists ? "positive" : "negative" },
                      { label: "Options", value: marketStatus.options?.exists ? "Present" : "Missing", accent: marketStatus.options?.exists ? "positive" : "negative" },
                    ]}
                  />
                </div>
                <div className="subpanel">
                  <div className="subpanel-head">
                    <strong>Warnings</strong>
                    <span>quality checks</span>
                  </div>
                  {marketStatus.warnings?.length ? (
                    <div className="note-list">
                      {marketStatus.warnings.map((warning, index) => (
                        <p key={`${warning}-${index}`}>{warning}</p>
                      ))}
                    </div>
                  ) : (
                    <div className="note-list">
                      <p>Cache structure looks healthy.</p>
                      <p>DuckDB catalog is available for backtests and runtime analytics.</p>
                    </div>
                  )}
                </div>
              </div>
            </>
          ) : (
            <div className="empty-board compact-empty">
              <h2>No cache status yet.</h2>
              <p>Use the refresh button to load the current market-cache diagnostics.</p>
            </div>
          )}
        </section>

        <section className="panel">
          <div className="panel-title">
            <h3>R2 Sync Console</h3>
            <span>{r2Status?.configured ? "configured" : "unconfigured"}</span>
          </div>
          <div className="field-grid three-cols">
            <SelectField label="Command" value={r2Form.command} onChange={(v) => setR2Form((p) => ({ ...p, command: v }))}>
              <option value="list-missing">List Missing</option>
              <option value="upload">Upload</option>
              <option value="download">Download</option>
              <option value="sync">Sync</option>
              <option value="verify">Verify</option>
            </SelectField>
            <Field label="Date From" type="date" value={r2Form.date_from} onChange={(v) => setR2Form((p) => ({ ...p, date_from: v }))} />
            <Field label="Date To" type="date" value={r2Form.date_to} onChange={(v) => setR2Form((p) => ({ ...p, date_to: v }))} />
          </div>
          <label className="switch-row toggle-pad">
            <input type="checkbox" checked={Boolean(r2Form.dry_run)} onChange={(e) => setR2Form((p) => ({ ...p, dry_run: e.target.checked }))} />
            Dry run
          </label>
          <div className="bot-actions">
            <button className="run-button" onClick={startR2Job}>
              Start R2 Job
            </button>
            <button className="secondary-button" onClick={refreshR2Status}>
              Refresh R2 Status
            </button>
            <button className="secondary-button" onClick={() => refreshR2Job()}>
              Refresh Current Job
            </button>
          </div>
          <div className="workspace-grid two-cols">
            <div className="subpanel">
              <div className="subpanel-head">
                <strong>R2 Configuration</strong>
                <span>{r2Status?.ok ? "reachable" : "not ready"}</span>
              </div>
              <StatusList
                items={[
                  { label: "Bucket", value: r2Status?.bucket || "-" },
                  { label: "Endpoint", value: r2Status?.endpoint || "-" },
                  { label: "Prefix", value: r2Status?.prefix || "-" },
                  { label: "Access Keys", value: r2Status?.has_access_key && r2Status?.has_secret_key ? "Present" : "Missing", accent: r2Status?.has_access_key && r2Status?.has_secret_key ? "positive" : "negative" },
                ]}
              />
              {r2Status?.error ? <div className="strategy-note">{r2Status.error}</div> : null}
            </div>
            <div className="subpanel">
              <div className="subpanel-head">
                <strong>Current Job</strong>
                <span>{r2Job?.job_id || "none"}</span>
              </div>
              {r2Job ? (
                <StatusList
                  items={[
                    { label: "Command", value: r2Job.command || "-" },
                    { label: "Status", value: r2Job.status || "-" },
                    { label: "Dry Run", value: r2Job.dry_run ? "Yes" : "No" },
                    { label: "Message", value: r2Job.message || "-" },
                  ]}
                />
              ) : (
                <div className="note-list">
                  <p>No R2 job has been started from the UI yet.</p>
                </div>
              )}
            </div>
          </div>
          {r2Jobs.length ? (
            <div className="event-log top-gap">
              {r2Jobs.slice().reverse().map((job) => (
                <div className="event" key={job.job_id}>
                  <span>{formatDateTime(job.updated_at || job.created_at)}</span>
                  <strong>{job.command}</strong>
                  <p>{job.message || job.status}</p>
                </div>
              ))}
            </div>
          ) : null}
        </section>
      </div>

      <div className="workspace-grid two-cols">
        <section className="panel">
          <div className="panel-title">
            <h3>NIFTY Option 1-Minute Data</h3>
            <span>historical candles</span>
          </div>
          <div className="strategy-note">
            Use custom dates when you know the session to fetch. Leave dates blank to use lookback days. For expired contracts, paste exact FYERS symbols.
          </div>
          <div className="field-grid three-cols">
            <Field label="Start Date" type="date" value={downloadForm.start_date} onChange={(v) => setDownloadForm((p) => ({ ...p, start_date: v }))} />
            <Field label="End Date" type="date" value={downloadForm.end_date} onChange={(v) => setDownloadForm((p) => ({ ...p, end_date: v }))} />
            <Field label="Lookback Days" value={downloadForm.lookback_days} onChange={(v) => setDownloadForm((p) => ({ ...p, lookback_days: v }))} />
            <Field label="Strike Count" value={downloadForm.strike_count} onChange={(v) => setDownloadForm((p) => ({ ...p, strike_count: v }))} />
            <Field label="Max Symbols" value={downloadForm.max_symbols} onChange={(v) => setDownloadForm((p) => ({ ...p, max_symbols: v }))} />
            <Field
              label="Delay Seconds"
              value={downloadForm.request_delay_seconds}
              onChange={(v) => setDownloadForm((p) => ({ ...p, request_delay_seconds: v }))}
            />
          </div>
          <label className="field wide-field">
            <span>Optional Symbols CSV</span>
            <textarea
              value={downloadForm.symbols}
              onChange={(e) => setDownloadForm((p) => ({ ...p, symbols: e.target.value }))}
              placeholder="NSE:NIFTY26MAY24000CE, NSE:NIFTY26MAY24000PE"
            />
          </label>
          <div className="bot-actions">
            <button className="run-button" onClick={startNiftyOptionsDownload}>
              Start Download
            </button>
            <button className="secondary-button" onClick={refreshDownloadJob}>
              Refresh Status
            </button>
            <button className="danger-button" onClick={cancelDownloadJob}>
              Cancel
            </button>
          </div>
        </section>

        <section className="panel">
          <div className="panel-title">
            <h3>Download Status</h3>
            <span>{downloadJob?.job_id || "no job"}</span>
          </div>
          {downloadMessage ? <div className="bot-message">{downloadMessage}</div> : null}
          {downloadJob ? (
            <div className="download-status">
              <Metric label="Status" value={downloadJob.status || "-"} />
              <Metric label="Completed" value={`${downloadJob.completed_symbols || 0}/${downloadJob.total_symbols || 0}`} />
              <Metric label="Failed" value={downloadJob.failed_symbols || 0} />
              <p>{downloadJob.message || downloadJob.error || "Waiting for status."}</p>
              {downloadJob.output_dir ? <p>Output: {downloadJob.output_dir}</p> : null}
            </div>
          ) : (
            <div className="empty-board compact-empty">
              <h2>No download yet.</h2>
              <p>Start with Max Symbols = 4 to test FYERS permissions and rate limits safely.</p>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}
