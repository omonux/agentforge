import "./alpaca-workspace.css";
import { useEffect, useRef, useState, type FormEvent } from "react";
import { API, apiFetch } from "./api";

export default function AlpacaPaperTicket() {
  const submitting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState("");
  const [reference, setReference] = useState("");

  const [auto, setAuto] = useState<{enabled: number; message: string; activity?: {id: string; created: string; message: string}[]}>();
  const [autoError, setAutoError] = useState("");
  const [changing, setChanging] = useState(false);
  const autoPath = API + "/api/v1/trading/alpaca-paper-auto";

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
    if (!(stop < entry && entry < target)) {
      setResult("Set the stop below entry and the target above entry.");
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
        body: JSON.stringify({ symbol, quantity: Number(fields.get("quantity")),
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

  const events = auto?.activity ?? [];
  return <section className="panel alpaca-workspace" aria-labelledby="alpaca-title">
    <header className="alpaca-header">
      <div><span className="alpaca-mode">Alpaca Paper</span><h3 id="alpaca-title">Stock trading workspace</h3>
      <p>Monitor simulated orders, account values, and your AI’s decisions.</p></div>
      <button className="secondary" type="button" disabled={refreshing} onClick={() => void refreshFigures()}>
        {refreshing ? "Refreshing…" : "Refresh balances and price"}
      </button>
    </header>
    <dl className="alpaca-metrics" aria-live="polite">
      {["Paper account", "Live account", "SPY · latest IEX trade"].map(label =>
        <div key={label}><dt>{label}</dt><dd>{figures[label] ?? "Refresh to load"}</dd></div>)}
    </dl>
    <div className="alpaca-engine">
      <div><h4>Automatic paper trading</h4><p>SPY · US market hours · Up to one simulated share per day</p></div>
      <button className="alpaca-switch" data-state={auto ? (auto.enabled ? "on" : "off") : "unknown"}
        type="button" role="switch" aria-label="Automatic Alpaca paper trading"
        aria-checked={Boolean(auto?.enabled)} disabled={!auto || changing}
        onClick={() => void setEnabled(!auto?.enabled)}>
        <span className="alpaca-track" aria-hidden="true"/>{changing ? "Updating…" : !auto ? "Checking…" : auto.enabled ? "Enabled" : "Disabled"}
      </button>
      <p className="alpaca-status" role="status">{autoError || auto?.message || "Loading automation status…"}</p>
    </div>
    <section className="alpaca-history" aria-labelledby="alpaca-history-title">
      <h4 id="alpaca-history-title">AI decision history</h4>
      <p>Scan results, BUY or WAIT explanations, and planned exits. Confirm fills and executed exits in Alpaca Paper Orders.</p>
      {events.length ? <ol>{events.map(event => {
        const kind = event.message.startsWith("AI assessment: BUY") ? "BUY"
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
      <p>Send a simulated stock entry with a stop loss and take profit.</p>
    <form className="backtestform" onSubmit={submit}>
      <fieldset disabled={busy}>
        <label>Stock symbol<input name="symbol" maxLength={10} required placeholder="e.g. SPY"/></label>
        <label>Whole shares<input name="quantity" type="number" min="1" max="100" step="1" defaultValue="1" required/></label>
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
