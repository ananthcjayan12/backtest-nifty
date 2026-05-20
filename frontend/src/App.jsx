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
  itm_offset: 150,
  stop_loss_pct: 15,
  partial_exit_pct: 25,
  full_target_pct: 55,
  sl_change_pct: 27,
  adverse_exit_minutes: 150,
  preview_limit: 600
};

function fmtMoney(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "-";
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0
  }).format(Number(value));
}

function fmtNumber(value, digits = 2) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "-";
  return Number(value).toFixed(digits);
}

function fmtPct(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return "-";
  return `${(Number(value) * 100).toFixed(2)}%`;
}

function tone(value) {
  if (Number(value) > 0) return "positive";
  if (Number(value) < 0) return "negative";
  return "";
}

function updateForm(setForm, key, value) {
  setForm((prev) => ({ ...prev, [key]: value }));
}

function MiniLineChart({ data, xKey, yKey, kind = "equity" }) {
  const path = useMemo(() => {
    if (!data?.length) return "";
    const values = data.map((row) => Number(row[yKey]));
    const min = Math.min(...values);
    const max = Math.max(...values);
    const spread = max - min || 1;
    const width = 720;
    const height = 180;
    return data
      .map((row, idx) => {
        const x = (idx / Math.max(data.length - 1, 1)) * width;
        const y = height - ((Number(row[yKey]) - min) / spread) * height;
        return `${idx === 0 ? "M" : "L"} ${x.toFixed(2)} ${y.toFixed(2)}`;
      })
      .join(" ");
  }, [data, yKey]);

  return (
    <svg className={`chart chart-${kind}`} viewBox="0 0 720 190" role="img">
      <path d={path} />
      <line x1="0" x2="720" y1="184" y2="184" />
    </svg>
  );
}

function MonthlyBars({ data }) {
  const maxAbs = Math.max(...(data || []).map((row) => Math.abs(Number(row.pnl_lot))), 1);
  return (
    <div className="monthly-bars">
      {(data || []).map((row) => {
        const height = Math.max(6, (Math.abs(row.pnl_lot) / maxAbs) * 100);
        return (
          <div className="bar-column" key={row.month}>
            <div className="bar-track">
              <div
                className={`bar ${row.pnl_lot >= 0 ? "bar-profit" : "bar-loss"}`}
                style={{ height: `${height}%` }}
              />
            </div>
            <span>{row.month.slice(2)}</span>
          </div>
        );
      })}
    </div>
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

function Field({ label, value, onChange, type = "text", step }) {
  return (
    <label className="field">
      <span>{label}</span>
      <input type={type} step={step} value={value} onChange={(event) => onChange(event.target.value)} />
    </label>
  );
}

function SelectField({ label, value, onChange, children }) {
  return (
    <label className="field">
      <span>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        {children}
      </select>
    </label>
  );
}

function App() {
  const [health, setHealth] = useState("Checking API");
  const [form, setForm] = useState(defaults);
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [settingsName, setSettingsName] = useState("");
  const [savedSettings, setSavedSettings] = useState([]);
  const [selectedSetting, setSelectedSetting] = useState("");

  useEffect(() => {
    fetch("/api/health")
      .then((res) => res.json())
      .then(() => setHealth("API connected"))
      .catch(() => setHealth("API offline"));
  }, []);

  async function refreshSettings() {
    try {
      const response = await fetch("/api/strategy-settings");
      const payload = await response.json();
      setSavedSettings(payload.items || []);
    } catch {
      setSavedSettings([]);
    }
  }

  useEffect(() => {
    refreshSettings();
  }, []);

  async function runBacktest() {
    setLoading(true);
    setError("");
    try {
      const response = await fetch("/api/backtest", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(form)
      });
      const payload = await response.json();
      setResult(payload);
    } catch (err) {
      setError(String(err));
    } finally {
      setLoading(false);
    }
  }

  async function saveCurrentSettings() {
    const name = settingsName.trim();
    if (!name) {
      setError("Enter a strategy setting name before saving.");
      return;
    }
    setError("");
    const response = await fetch("/api/strategy-settings", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, settings: form })
    });
    const payload = await response.json();
    if (!response.ok) {
      setError(payload.error || "Could not save strategy settings.");
      return;
    }
    setSelectedSetting(payload.slug);
    await refreshSettings();
  }

  async function loadSelectedSettings(slug) {
    setSelectedSetting(slug);
    if (!slug) return;
    setError("");
    const response = await fetch(`/api/strategy-settings/${encodeURIComponent(slug)}`);
    const payload = await response.json();
    if (!response.ok) {
      setError(payload.error || "Could not load strategy settings.");
      return;
    }
    setForm({ ...defaults, ...payload.settings });
    setSettingsName(payload.name || slug);
  }

  const summary = result?.summary || {};
  const exitRows = Object.entries(result?.exit_reason_counts || {});
  const trades = result?.trades_preview || [];
  const isZlemaBuy = form.strategy === "zlema_buy";
  const resultStrategy = result?.params?.strategy || form.strategy;
  const strategyLabel = resultStrategy === "zlema_buy" ? "ZLEMA option buying report" : "Credit spread report";
  const baseLotSize = 65;
  const effectiveLotSize = Number(result?.params?.lot_size || (Number(form.num_lots || 1) * baseLotSize));
  const capital = result?.capital_required || {};

  return (
    <main className="terminal">
      <aside className="builder">
        <div className="brand-row">
          <div>
            <p>NIFTY Options Lab</p>
            <h1>Strategy Builder</h1>
          </div>
          <span className="api-pill">{health}</span>
        </div>

        <section className="builder-section">
          <div className="section-title">
            <span>01</span>
            <h2>Market Setup</h2>
          </div>
          <div className="field-grid">
            <SelectField label="Strategy" value={form.strategy} onChange={(v) => updateForm(setForm, "strategy", v)}>
              <option value="credit_spread">Credit Spread Seller</option>
              <option value="zlema_buy">ZLEMA Option Buyer</option>
            </SelectField>
            <Field label="Start" value={form.start_date} onChange={(v) => updateForm(setForm, "start_date", v)} />
            <Field label="End" value={form.end_date} onChange={(v) => updateForm(setForm, "end_date", v)} />
            <Field label="No. of Lots" value={form.num_lots} onChange={(v) => updateForm(setForm, "num_lots", v)} />
            <SelectField label="Expiry Days" value={form.expiry_day_mode} onChange={(v) => updateForm(setForm, "expiry_day_mode", v)}>
              <option value="all">All trading days</option>
              <option value="exclude">Exclude expiry days</option>
              <option value="only">Only expiry days</option>
            </SelectField>
            {!isZlemaBuy ? (
              <>
                <Field label="Entry From" value={form.entry_start} onChange={(v) => updateForm(setForm, "entry_start", v)} />
                <Field label="Entry Until" value={form.entry_end} onChange={(v) => updateForm(setForm, "entry_end", v)} />
                <Field label="Exit Time" value={form.exit_time} onChange={(v) => updateForm(setForm, "exit_time", v)} />
              </>
            ) : null}
            <SelectField label="Signal" value={form.signal_scope} onChange={(v) => updateForm(setForm, "signal_scope", v)}>
              <option value="spot">spot</option>
              <option value="nearest-expiry">nearest-expiry</option>
              <option value="all-expiries">all-expiries</option>
            </SelectField>
            {isZlemaBuy ? (
              <SelectField label="Direction" value={form.trade_side} onChange={(v) => updateForm(setForm, "trade_side", v)}>
                <option value="Both">Both</option>
                <option value="CE only">CE only</option>
                <option value="PE only">PE only</option>
              </SelectField>
            ) : null}
          </div>
        </section>

        {!isZlemaBuy ? (
          <section className="builder-section">
            <div className="section-title">
              <span>02</span>
              <h2>Spread Legs</h2>
            </div>
            <div className="leg-card">
              <div>
                <small>Sell</small>
                <strong>{form.short_otm} OTM</strong>
              </div>
              <div>
                <small>Buy Hedge</small>
                <strong>{form.long_otm} OTM</strong>
              </div>
            </div>
            <div className="field-grid">
              <Field label="Short OTM" value={form.short_otm} onChange={(v) => updateForm(setForm, "short_otm", v)} />
              <Field label="Long OTM" value={form.long_otm} onChange={(v) => updateForm(setForm, "long_otm", v)} />
            </div>
          </section>
        ) : (
          <section className="builder-section">
            <div className="section-title">
              <span>02</span>
              <h2>ZLEMA Signal</h2>
            </div>
            <div className="strategy-note">
              Buys ITM NIFTY CE/PE when ZLEMA slope, candle body, RSI band, pullback, and 15-min trend filters agree.
            </div>
            <div className="field-grid">
              <Field label="ZLEMA Length" value={form.zlema_length} onChange={(v) => updateForm(setForm, "zlema_length", v)} />
              <Field label="Slope Bars" value={form.zlema_slope_bars} onChange={(v) => updateForm(setForm, "zlema_slope_bars", v)} />
              <Field label="Min Body %" value={form.min_body_pct} onChange={(v) => updateForm(setForm, "min_body_pct", v)} step="0.05" />
              <Field label="Pullback Bars" value={form.pullback_bars} onChange={(v) => updateForm(setForm, "pullback_bars", v)} />
              <Field label="RSI Length" value={form.rsi_length} onChange={(v) => updateForm(setForm, "rsi_length", v)} />
              <Field label="Cooldown Bars" value={form.cooldown_bars} onChange={(v) => updateForm(setForm, "cooldown_bars", v)} />
              <Field label="RSI Bull Min" value={form.rsi_bull_min} onChange={(v) => updateForm(setForm, "rsi_bull_min", v)} />
              <Field label="RSI Bull Max" value={form.rsi_bull_max} onChange={(v) => updateForm(setForm, "rsi_bull_max", v)} />
              <Field label="RSI Bear Min" value={form.rsi_bear_min} onChange={(v) => updateForm(setForm, "rsi_bear_min", v)} />
              <Field label="RSI Bear Max" value={form.rsi_bear_max} onChange={(v) => updateForm(setForm, "rsi_bear_max", v)} />
            </div>
            <label className="switch-row">
              <input
                type="checkbox"
                checked={form.use_pullback}
                onChange={(e) => updateForm(setForm, "use_pullback", e.target.checked)}
              />
              <span>Require pullback to ZLEMA</span>
            </label>
            <label className="switch-row">
              <input
                type="checkbox"
                checked={form.use_htf_trend}
                onChange={(e) => updateForm(setForm, "use_htf_trend", e.target.checked)}
              />
              <span>Require 15-min trend confirmation</span>
            </label>
          </section>
        )}

        {isZlemaBuy ? (
          <section className="builder-section">
            <div className="section-title">
              <span>03</span>
              <h2>Trade Windows</h2>
            </div>
            <div className="field-grid">
              <Field label="Morning From" value={form.morning_start} onChange={(v) => updateForm(setForm, "morning_start", v)} />
              <Field label="Morning Until" value={form.morning_end} onChange={(v) => updateForm(setForm, "morning_end", v)} />
              <Field label="Afternoon From" value={form.afternoon_start} onChange={(v) => updateForm(setForm, "afternoon_start", v)} />
              <Field label="Afternoon Until" value={form.afternoon_end} onChange={(v) => updateForm(setForm, "afternoon_end", v)} />
              <Field label="Squareoff From" value={form.squareoff_start} onChange={(v) => updateForm(setForm, "squareoff_start", v)} />
              <Field label="Squareoff Until" value={form.squareoff_end} onChange={(v) => updateForm(setForm, "squareoff_end", v)} />
              <Field label="Max Trades/Day" value={form.max_trades_per_day} onChange={(v) => updateForm(setForm, "max_trades_per_day", v)} />
            </div>
          </section>
        ) : null}

        <section className="builder-section">
          <div className="section-title">
            <span>{isZlemaBuy ? "04" : "03"}</span>
            <h2>Risk & Execution</h2>
          </div>
          {isZlemaBuy ? (
            <div className="field-grid">
              <Field label="ITM Offset" value={form.itm_offset} onChange={(v) => updateForm(setForm, "itm_offset", v)} />
              <Field label="Stop Loss %" value={form.stop_loss_pct} onChange={(v) => updateForm(setForm, "stop_loss_pct", v)} />
              <Field label="Partial Exit %" value={form.partial_exit_pct} onChange={(v) => updateForm(setForm, "partial_exit_pct", v)} />
              <Field label="Full Target %" value={form.full_target_pct} onChange={(v) => updateForm(setForm, "full_target_pct", v)} />
              <Field label="Move SL After %" value={form.sl_change_pct} onChange={(v) => updateForm(setForm, "sl_change_pct", v)} />
              <Field label="Adverse Exit Min" value={form.adverse_exit_minutes} onChange={(v) => updateForm(setForm, "adverse_exit_minutes", v)} />
              <Field label="Slippage" value={form.slippage_per_unit} onChange={(v) => updateForm(setForm, "slippage_per_unit", v)} />
              <Field label="Brokerage" value={form.brokerage_per_order} onChange={(v) => updateForm(setForm, "brokerage_per_order", v)} />
            </div>
          ) : (
            <>
              <div className="field-grid">
                <Field label="Target" value={form.profit_target_pct_credit} onChange={(v) => updateForm(setForm, "profit_target_pct_credit", v)} />
                <Field label="Stop" value={form.stop_loss_pct_credit} onChange={(v) => updateForm(setForm, "stop_loss_pct_credit", v)} />
                <Field label="BE Trigger" value={form.breakeven_trigger_pct_credit} onChange={(v) => updateForm(setForm, "breakeven_trigger_pct_credit", v)} />
                <Field label="Slippage" value={form.slippage_per_unit} onChange={(v) => updateForm(setForm, "slippage_per_unit", v)} />
                <Field label="Brokerage" value={form.brokerage_per_order} onChange={(v) => updateForm(setForm, "brokerage_per_order", v)} />
                <Field label="Roll Trigger" value={form.roll_trigger_pct_credit} onChange={(v) => updateForm(setForm, "roll_trigger_pct_credit", v)} />
              </div>
              <label className="switch-row">
                <input
                  type="checkbox"
                  checked={form.enable_roll}
                  onChange={(e) => updateForm(setForm, "enable_roll", e.target.checked)}
                />
                <span>Enable one defensive roll</span>
              </label>
            </>
          )}
          <button className="run-button" disabled={loading} onClick={runBacktest}>
            {loading ? "Running backtest..." : "Run Backtest"}
          </button>
        </section>

        <section className="builder-section">
          <div className="section-title">
            <span>{isZlemaBuy ? "05" : "04"}</span>
            <h2>Saved Settings</h2>
          </div>
          <div className="field-grid">
            <Field label="Setting Name" value={settingsName} onChange={setSettingsName} />
            <SelectField label="Load Setting" value={selectedSetting} onChange={loadSelectedSettings}>
              <option value="">Select saved setting</option>
              {savedSettings.map((item) => (
                <option value={item.slug} key={item.slug}>
                  {item.name}
                </option>
              ))}
            </SelectField>
          </div>
          <button className="secondary-button" type="button" onClick={saveCurrentSettings}>
            Save Current Settings
          </button>
        </section>
      </aside>

      <section className="analysis">
        {error ? <div className="error">{error}</div> : null}
        <div className="analysis-header">
          <div>
            <p>Strategy Analytics</p>
            <h2>{strategyLabel}</h2>
          </div>
          {result ? <span>{result.trades_total} trades</span> : <span>Ready</span>}
        </div>

        {result ? (
          <>
            <div className="metric-grid">
              <Metric label="Net PnL" value={fmtMoney(summary.total_pnl_lot)} accent={tone(summary.total_pnl_lot)} />
              <Metric label="Win Rate" value={fmtPct(summary.win_rate)} />
              <Metric label="Avg Monthly" value={fmtMoney(summary.avg_monthly_pnl_lot)} accent={tone(summary.avg_monthly_pnl_lot)} />
              <Metric label="Charges" value={fmtMoney(result.charges_total)} accent="negative" />
              <Metric label="Gross PnL" value={fmtMoney(result.gross_total)} />
              <Metric label="Best Trade" value={fmtMoney(result.best_trade)} accent="positive" />
              <Metric label="Worst Trade" value={fmtMoney(result.worst_trade)} accent="negative" />
              <Metric label="Trades" value={summary.trades} />
              <Metric label="Est. Avg Capital" value={fmtMoney(capital.avg_per_trade)} />
              <Metric label="Est. Max Capital" value={fmtMoney(capital.max_per_trade)} />
              <Metric label="Rec. Capital (15% buffer)" value={fmtMoney(capital.recommended_with_buffer)} />
              <Metric label="Effective Qty" value={effectiveLotSize} />
            </div>

            <div className="chart-grid">
              <div className="panel">
                <div className="panel-title">
                  <h3>Equity Curve</h3>
                  <span>{fmtMoney(summary.total_pnl_lot)}</span>
                </div>
                <MiniLineChart data={result.equity_curve} yKey="equity" kind="equity" />
              </div>
              <div className="panel">
                <div className="panel-title">
                  <h3>Drawdown</h3>
                  <span className="negative">{fmtMoney(Math.min(...result.drawdown_curve.map((row) => row.drawdown), 0))}</span>
                </div>
                <MiniLineChart data={result.drawdown_curve} yKey="drawdown" kind="drawdown" />
              </div>
            </div>

            <div className="lower-grid">
              <div className="panel">
                <div className="panel-title">
                  <h3>Monthly PnL</h3>
                  <span>{summary.profitable_months || "-"} profitable months</span>
                </div>
                <MonthlyBars data={result.monthly_pnl} />
                <table className="compact-table">
                  <tbody>
                    {result.monthly_pnl.map((row) => (
                      <tr key={row.month}>
                        <td>{row.month}</td>
                        <td className={tone(row.pnl_lot)}>{fmtMoney(row.pnl_lot)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>

              <div className="panel">
                <div className="panel-title">
                  <h3>Exit Breakdown</h3>
                  <span>management behavior</span>
                </div>
                <table className="compact-table">
                  <tbody>
                    {exitRows.map(([reason, count]) => (
                      <tr key={reason}>
                        <td>{reason}</td>
                        <td>{count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>

            <div className="panel">
              <div className="panel-title">
                <h3>Trade Ledger</h3>
                <span>first {result.trades_preview_count} rows</span>
              </div>
              <div className="table-wrap">
                <table className="ledger">
                  <thead>
                    <tr>
                      <th>Date</th>
                      <th>Side</th>
                      <th>Expiry</th>
                      <th>Leg</th>
                      <th>Entry</th>
                      <th>Gross</th>
                      <th>Charges</th>
                      <th>Net</th>
                      <th>Exit</th>
                    </tr>
                  </thead>
                  <tbody>
                    {trades.map((trade, idx) => {
                      const isLong = String(trade.side).startsWith("long_");
                      return (
                        <tr key={`${trade.trade_date}-${idx}`}>
                          <td>{trade.trade_date}</td>
                          <td>{trade.side}</td>
                          <td>{trade.expiry}</td>
                          <td>{isLong ? trade.long_strike : `${trade.short_strike}/${trade.long_strike}`}</td>
                          <td>{isLong ? `Debit ${fmtNumber(Math.abs(trade.credit))}` : `Credit ${fmtNumber(trade.credit)}`}</td>
                          <td className={tone(trade.gross_pnl_per_unit)}>{fmtMoney(trade.gross_pnl_per_unit * effectiveLotSize)}</td>
                          <td className="negative">{fmtMoney(trade.total_charges)}</td>
                          <td className={tone(trade.pnl_lot)}>{fmtMoney(trade.pnl_lot)}</td>
                          <td>{trade.exit_reason}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        ) : (
          <div className="empty-board">
            <h2>Build a strategy on the left, then run the backtest.</h2>
            <p>Results will show equity curve, drawdown, monthly returns, trade ledger, costs, and red/green PnL.</p>
          </div>
        )}
      </section>
    </main>
  );
}

export default App;
