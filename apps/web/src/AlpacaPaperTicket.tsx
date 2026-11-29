import "./alpaca-workspace.css";
import "./alpaca-performance.css";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { API, apiFetch } from "./api";
import AlpacaCryptoPaperAuto from "./AlpacaCryptoPaperAuto";

type PaperPerformance = {
  realized_pnl_usd: number;
  unrealized_pnl_usd: number | null;
  ai_orders: number;
  closed_trades: number;
  winning_trades: number;
  losing_trades: number;
  open_positions: {symbol: string; quantity: number; entry_price: number; mark_price?: number; unrealized_pnl_usd?: number}[];
  latest_ai_action: string;
  notice: string;
};

type UniverseRow = {
  symbol: string;
  status: string;
  rank: number | null;
  score: number;
  price: number | null;
  change_5_bars_pct: number | null;
  change_15_bars_pct: number | null;
  volume_ratio: number | null;
  resistance: number | null;
  reason: string;
};

type UniverseSnapshot = {
  status: string;
  scanned_at?: string;
  symbols_scanned: number;
  universe_size?: number;
  eligible_count: number;
  message: string;
  ai_decision?: string;
  selected_symbol?: string | null;
  ai_reason?: string;
  symbols?: string[];
  ranked_candidates: UniverseRow[];
  rows: UniverseRow[];
  council?: {supporting_votes?:number; completed_agents?:number; errors?:string[]; agents?: {id:string;name:string;stance:string;status:string;reason:string;evidence?:string[]}[]};
};

export default function AlpacaPaperTicket() {
  const submitting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState("");
  const [reference, setReference] = useState("");

  const [auto, setAuto] = useState<{enabled: number; message: string; activity?: {id: string; created: string; message: string}[]}>();
  const [autoError, setAutoError] = useState("");
  const [changing, setChanging] = useState(false);
  const [performance, setPerformance] = useState<PaperPerformance>();
  const [performanceError, setPerformanceError] = useState("");
  const [performanceRefreshing, setPerformanceRefreshing] = useState(false);
  const [universe, setUniverse] = useState<UniverseSnapshot>();
  const [universeError, setUniverseError] = useState("");
  const [universeRefreshing, setUniverseRefreshing] = useState(false);
  const autoPath = API + "/api/v1/trading/alpaca-paper-auto";

  async function refreshUniverse() {
    setUniverseRefreshing(true);
    try {
      const res = await apiFetch(autoPath + "/universe", {signal: AbortSignal.timeout(15000)});
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not load stock scan results.");
      setUniverse(data);
      setUniverseError("");
    } catch (error) {
      setUniverseError(error instanceof Error ? error.message : "Could not load stock scan results.");
    } finally {
      setUniverseRefreshing(false);
    }
  }

  useEffect(() => {
    void refreshUniverse();
    const timer = window.setInterval(() => void refreshUniverse(), 60000);
    return () => window.clearInterval(timer);
  }, [autoPath]);

  async function refreshPerformance() {
    setPerformanceRefreshing(true);
    try {
      const res = await apiFetch(autoPath + "/performance", {signal: AbortSignal.timeout(20000)});
      const data = await res.json().catch(() => null);
      if (!res.ok) throw new Error(typeof data?.detail === "string" ? data.detail : "Could not load AI trade results.");
      setPerformance(data);
      setPerformanceError("");
    } catch (error) {
      setPerformanceError(error instanceof Error ? error.message : "Could not load AI trade results.");
    } finally {
      setPerformanceRefreshing(false);
    }
  }

  useEffect(() => {
    void refreshPerformance();
    const timer = window.setInterval(() => void refreshPerformance(), 60000);
    return () => window.clearInterval(timer);
  }, [autoPath]);

  useEffect(() => {
    async function refresh() {
      try {
        const res = await apiFetch(autoPath, {signal: AbortSignal.timeout(20000)});
        if (!res.ok) throw new Error();
        setAuto(await res.json());
        setAutoError("");
      } catch {
        setAutoError("Status refresh failed. Any status shown is from the last successful check.");
      }
    }
    void refresh();
    const timer = window.setInterval(refresh, 30000);
    return () => window.clearInterval(timer);
  }, [autoPath]);

  async function setEnabled(enabled: boolean) {
    setChanging(true);
    try {
      const res = await apiFetch(autoPath, {method: "PUT", headers: {"Content-Type": "application/json"},
        signal: AbortSignal.timeout(15000), body: JSON.stringify({enabled})});
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not change paper automation.");
      setAuto(data);
      setAutoError("");
    } catch (error) {
      setAutoError(error instanceof Error ? error.message : "Could not change paper automation.");
    } finally {
      setChanging(false);
    }
  }

  const [figures, setFigures] = useState<Record<string, string>>({});
  const [refreshing, setRefreshing] = useState(false);
  async function refreshFigures() {
    setRefreshing(true);
    const base = API + "/api/v1/trading/live-account/";
    async function read(path: string, method: "GET" | "POST") {
      const res = await apiFetch(base + path, {method, signal: AbortSignal.timeout(25000)});
      const data = await res.json().catch(() => null);
      if (!res.ok) {
        throw new Error(res.status === 401 ? "Sign in again to check this account."
          : typeof data?.detail === "string" ? data.detail : `AgentForge returned HTTP ${res.status}.`);
      }
      return data;
    }
    const problem = (reason: unknown) => reason instanceof Error && reason.name === "Error"
      ? reason.message : "Request timed out or the connection dropped. Try refreshing.";
    const usd = (value: unknown) => value != null && Number.isFinite(Number(value))
      ? Number(value).toLocaleString("en-US", {style: "currency", currency: "USD"}) : "Unavailable";
    try {
      const results = await Promise.allSettled([
        read("alpaca-paper", "POST"), read("alpaca", "POST"), read("alpaca-paper/spy-price", "GET"),
      ]);
      const next: Record<string, string> = {};
      for (const [index, label] of ["Paper account", "Live account"].entries()) {
        const result = results[index];
        next[label] = result.status === "fulfilled"
          ? `Cash ${usd(result.value.cash)} · Equity ${usd(result.value.equity)}` : problem(result.reason);
      }
      const quote = results[2];
      next["SPY · latest IEX trade"] = quote.status === "fulfilled"
        ? `${usd(quote.value.price)} · ${new Date(quote.value.timestamp).toLocaleString()}`
        : problem(quote.reason);
      setFigures(next);
    } finally {
      setRefreshing(false);
    }
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (submitting.current) return;
    const fields = new FormData(event.currentTarget);
    const symbol = String(fields.get("symbol")).trim().toUpperCase();
    const entry = Number(fields.get("entry_limit"));
    const stop = Number(fields.get("stop_loss"));
    const target = Number(fields.get("take_profit"));
    const quantity = Number(fields.get("quantity"));
    if (!(stop < entry && entry < target)) {
      setResult("Set the stop below entry and the target above entry.");
      return;
    }
    if (!Number.isInteger(quantity) || quantity < 1 || (entry - stop) * quantity > 5 + 1e-9) {
      setResult("Planned loss at the stop must be $5 or less. Reduce the shares or move the stop closer.");
      return;
    }
    if (!window.confirm("Send this simulated bracket order to Alpaca Paper?")) return;
    const clientOrderId = "af-paper-" + crypto.randomUUID().replace(/-/g, "");
    submitting.current = true;
    setBusy(true);
    setReference(clientOrderId);
    setResult("");
    try {
      const response = await apiFetch(API + "/api/v1/trading/live-account/alpaca/paper/bracket", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        signal: AbortSignal.timeout(20_000),
        body: JSON.stringify({ symbol, quantity,
          entry_limit: entry, stop_loss: stop, take_profit: target, client_order_id: clientOrderId }),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check the order fields and Alpaca Paper order history.");
      setResult(`Alpaca acknowledged the order. Status: ${data.status ?? "unknown"}. Order ID: ${data.id}.`);
    } catch (error) {
      setResult(error instanceof Error && error.name === "Error" ? error.message :
        "Could not confirm the outcome. Check Alpaca Paper order history before sending another order.");
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  const usd = (value: number | null | undefined) => value == null || !Number.isFinite(value)
    ? "Unavailable" : `${value > 0 ? "+" : value < 0 ? "−" : ""}${Math.abs(value).toFixed(2)}`;
  const pnlState = (value: number | null | undefined) => value == null ? "unknown"
    : value > 0 ? "gain" : value < 0 ? "loss" : "flat";
  const pct = (value: number | null | undefined) => value == null || !Number.isFinite(value)
    ? "—" : `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
  const events = auto?.activity ?? [];
  return <section id="alpaca-paper-workspace" className="panel alpaca-workspace" aria-labelledby="alpaca-title">
    <header className="alpaca-header">
      <div><span className="alpaca-mode">Alpaca Paper</span><h3 id="alpaca-title">Stocks + crypto workspace</h3>
      <p>U.S.-listed stocks follow U.S. market hours; crypto has a separate 24/7 paper scanner.</p></div>
      <button className="secondary" type="button" disabled={refreshing} onClick={() => void refreshFigures()}>
        {refreshing ? "Refreshing…" : "Refresh balances and price"}
      </button>
    </header>
    <dl className="alpaca-metrics" aria-live="polite">
      {["Paper account", "Live account", "SPY · latest IEX trade"].map(label =>
        <div key={label}><dt>{label}</dt><dd>{figures[label] ?? "Refresh to load"}</dd></div>)}
    </dl>
    <div className="alpaca-engine">
      <div><h4>Automatic paper trading</h4><p>{universe?.universe_size || 110} US stocks and ETFs · 5-minute scans · One share and one AI entry per day. Rules rank recent momentum, volume, and room to resistance; the 12-agent council reviews the top candidate with completed IEX candles on 5-minute, 15-minute and 1-hour timeframes. A paper bracket uses a $5 maximum planned risk. If resistance is reached before the target fills, the exit manager raises the broker stop to 1% below resistance. Gaps can cause larger losses. Scores rank setups; they do not predict profit.</p></div>
      <button className="alpaca-switch" data-state={auto ? (auto.enabled ? "on" : "off") : "unknown"}
        type="button" role="switch" aria-label="Automatic Alpaca paper trading"
        aria-checked={Boolean(auto?.enabled)} disabled={!auto || changing}
        onClick={() => void setEnabled(!auto?.enabled)}>
        <span className="alpaca-track" aria-hidden="true"/>{changing ? "Updating…" : !auto ? "Checking…" : auto.enabled ? "Enabled" : "Disabled"}
      </button>
      <p className="alpaca-status" role="status">{autoError || auto?.message || "Loading automation status…"}</p>
    </div>
    <section id="alpaca-stock-scanner" className="ai-universe" aria-labelledby="ai-universe-title" aria-live="polite">
      <div className="ai-performance-head">
        <div><span>LIVE MARKET RESEARCH · PAPER EXECUTION ONLY</span><h4 id="ai-universe-title">Multi-stock scanner</h4></div>
        <button className="secondary" type="button" disabled={universeRefreshing} onClick={() => void refreshUniverse()}>
          {universeRefreshing ? "Refreshing…" : "Refresh scan"}
        </button>
      </div>
      <div className="ai-universe-summary">
        <span><b>{universe?.symbols_scanned ?? "—"}</b> scanned</span>
        <span><b>{universe?.eligible_count ?? "—"}</b> passed filters</span>
        <span><b>{universe?.ai_decision || "—"}</b> AI decision</span>
        <span><b>{universe?.selected_symbol || "No entry"}</b> selected</span>
      </div>
      <p role="status">{universeError || universe?.message || "Waiting for the next market-hours scan."}{universe?.scanned_at ? ` Last scan: ${new Date(universe.scanned_at).toLocaleString()}.` : ""}</p>
      {universe?.ai_reason && <p className="ai-universe-reason"><b>AI explanation:</b> {universe.ai_reason}</p>}
      {universe?.council?.agents?.length ? <details className="alpaca-council-review"><summary>View the 12-agent stock review · {universe.council.supporting_votes ?? 0}/12 BUY · {universe.council.completed_agents ?? 0}/12 completed</summary><div className="alpaca-council-votes">{universe.council.agents.map((agent:any)=><article key={agent.id}><div><b>{agent.name}</b><span data-vote={agent.stance}>{agent.status === "failed" ? "FAILED" : agent.stance}</span></div><p>{agent.reason}</p>{agent.evidence?.length ? <small>{agent.evidence.join(" · ")}</small> : null}</article>)}</div>{universe.council.errors?.length ? <p>Unavailable agents: {universe.council.errors.join("; ")}</p> : null}</details> : null}
      <h5>Top ranked setups</h5>
      {universe?.ranked_candidates?.length ? <div className="ai-universe-table-wrap"><table className="ai-universe-table">
        <thead><tr><th>Rank</th><th>Symbol</th><th>Score</th><th>5-bar</th><th>15-bar</th><th>Vol.</th><th>Resistance</th></tr></thead>
        <tbody>{universe.ranked_candidates.map(row => <tr key={row.symbol}>
          <td>{row.rank}</td><td><b>{row.symbol}</b></td><td>{row.score}/100</td>
          <td>{pct(row.change_5_bars_pct)}</td><td>{pct(row.change_15_bars_pct)}</td>
          <td>{row.volume_ratio == null ? "—" : `${row.volume_ratio.toFixed(2)}×`}</td>
          <td>{row.resistance == null ? "—" : `$${row.resistance.toFixed(2)}`}</td>
        </tr>)}</tbody>
      </table></div> : <p>{universe?.status === "not_scanned" ? "The scanner is ready; it starts checking these symbols during US market hours when automatic trading is enabled." : universe?.status === "waiting_market" ? "The US market is closed. The scanner will resume during market hours." : universe?.status === "blocked_exposure" ? "The Paper account has an open order or position, so this scanner is paused to avoid adding exposure." : universe?.status === "scanned" ? "No setups passed the current filters. The AI waits instead of forcing a trade." : "Waiting for the first market-hours scan."}</p>}
      {universe?.rows?.length ? <details>
        <summary>Review all {universe.rows.length} scanned symbols and skip reasons</summary>
        <div className="ai-universe-table-wrap"><table className="ai-universe-table ai-universe-all">
          <thead><tr><th>Symbol</th><th>Result</th><th>Score</th><th>Price</th><th>Reason</th></tr></thead>
          <tbody>{universe.rows.map(row => <tr key={row.symbol}>
            <td><b>{row.symbol}</b></td><td>{row.status === "eligible" ? `Rank ${row.rank}` : "Skipped"}</td>
            <td>{row.score}</td><td>{row.price == null ? "—" : `$${row.price.toFixed(2)}`}</td><td>{row.reason}</td>
          </tr>)}</tbody>
        </table></div>
      </details> : null}
      {!universe?.rows?.length && universe?.symbols?.length ? <details>
        <summary>Show the {universe.symbols.length}-symbol watchlist</summary>
        <p className="ai-universe-symbols">{universe.symbols.join(" · ")}</p>
      </details> : null}
      <p className="ai-performance-note">Research ranks recent completed 5-minute candles, momentum, volume, and room to resistance. Historical signals cannot identify guaranteed winners. This scanner sends paper orders only.</p>
    </section>
    <AlpacaCryptoPaperAuto />
    <section className="ai-performance" aria-labelledby="ai-performance-title" aria-live="polite">
      <div className="ai-performance-head">
        <div><span>AI · ALPACA PAPER</span><h4 id="ai-performance-title">AI trade results</h4></div>
        <button className="secondary" type="button" disabled={performanceRefreshing} onClick={() => void refreshPerformance()}>
          {performanceRefreshing ? "Checking…" : "Refresh results"}
        </button>
      </div>
      <div className="ai-performance-grid">
        <article><small>Closed-trade P&amp;L</small><strong data-result={pnlState(performance?.realized_pnl_usd)}>{usd(performance?.realized_pnl_usd)}</strong><span>{performance?.closed_trades ?? "—"} closed AI trades</span></article>
        <article><small>Open-trade P&amp;L</small><strong data-result={pnlState(performance?.unrealized_pnl_usd)}>{performance?.open_positions.length ? usd(performance.unrealized_pnl_usd) : "No open AI trade"}</strong><span>{performance?.open_positions.length ? "Broker mark · before fees" : "Waiting for a filled AI entry"}</span></article>
        <article><small>AI trade record</small><strong>{performance ? `${performance.winning_trades} wins · ${performance.losing_trades} losses` : "Loading…"}</strong><span>{performance?.ai_orders ?? 0} AI orders tracked</span></article>
      </div>
      <div className="ai-performance-action"><b>What the AI is doing</b><span>{autoError || auto?.message || performanceError || performance?.latest_ai_action || "Checking the latest AI activity…"}</span></div>
      <p className="ai-performance-note">{performance?.notice || "AI-only results are read from Alpaca Paper order history. No paper order has been sent by this check."} Earlier AI entries may not be included.</p>
    </section>
    <section className="alpaca-history" aria-labelledby="alpaca-history-title">
      <h4 id="alpaca-history-title">AI decision history</h4>
      <p>Scan results, BUY or WAIT explanations, and planned exits. Confirm fills and executed exits in Alpaca Paper Orders.</p>
      {events.length ? <ol>{events.map(event => {
        const kind = event.message.includes("12-agent council:") ? "Council"
          : event.message.startsWith("AI assessment: BUY") ? "BUY"
          : event.message.includes("WAIT") ? "WAIT"
          : event.message.startsWith("Alpaca Paper acknowledged") ? "Acknowledged"
          : event.message.startsWith("Paper bracket planned") ? "Order plan" : "Scan";
        return <li key={event.id}><div><b data-kind={kind}>{kind}</b>
          <time dateTime={event.created}>{new Date(event.created).toLocaleString()}</time></div>
          <p>{event.message}</p></li>;
      })}</ol> : <p className="alpaca-empty">New scans will appear here after automation runs.</p>}
    </section>
    <details className="alpaca-ticket">
      <summary>Manual paper order</summary>
      <p>Manual paper orders are also limited to $5 planned stop risk. Choose a listed symbol and use a realistic limit price; a limit far from the market may remain unfilled. Gaps or slippage can make the actual loss larger.</p>
    <form className="backtestform" onSubmit={submit}>
      <fieldset disabled={busy}>
        <label>Stock symbol<select name="symbol" defaultValue="SPY" required>
          {(universe?.symbols?.length ? universe.symbols : ["SPY"]).map(symbol => <option key={symbol} value={symbol}>{symbol}</option>)}
        </select></label>
        <label>Whole shares (planned stop risk ≤ $5)<input name="quantity" type="number" min="1" max="100" step="1" defaultValue="1" required/></label>
        <label>Entry limit (USD)<input name="entry_limit" type="number" min="0.01" max="9999999.99" step="0.01" required/></label>
        <label>Stop loss (USD)<input name="stop_loss" type="number" min="0.01" max="9999999.99" step="0.01" required/></label>
        <label>Take profit (USD)<input name="take_profit" type="number" min="0.01" max="9999999.99" step="0.01" required/></label>
      </fieldset>
      <button className="primary" disabled={busy}>{busy ? "Submitting…" : "Submit paper order"}</button>
    </form>
    <div role="status">{result}{reference && <p>Client order ID: {reference}</p>}</div>
    </details>
  </section>;
}
