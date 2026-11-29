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

  return <section className="panel backtestpanel">
    <h3>Alpaca Paper stock order</h3>
    <h4>Alpaca balances and stock price</h4>
    <button className="secondary" type="button" disabled={refreshing} onClick={() => void refreshFigures()}>
      {refreshing ? "Refreshing…" : "Refresh balances and price"}
    </button>
    <dl aria-live="polite">{Object.entries(figures).map(([label, value]) =>
      <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    <h4>Automatic paper trading</h4>
    <p>Scans SPY during US market hours. The AI can approve one simulated share per market day with stop loss and take profit.</p>
    <button className="secondary" type="button" role="switch" aria-label="Automatic Alpaca paper trading"
      aria-checked={Boolean(auto?.enabled)} disabled={!auto || changing}
      style={{background: auto ? (auto.enabled ? "#14643c" : "#8b2532") : undefined, color: "#fff"}}
      onClick={() => void setEnabled(!auto?.enabled)}>
      {changing ? "Updating…" : !auto ? "Checking…" : auto.enabled ? "ON · Enabled" : "OFF · Disabled"}
    </button>
    <p role="status">{autoError || auto?.message || "Loading automation status…"}</p>
    <details open>
      <summary>AI decision history</summary>
      <p>See what the stock scanner checked, the AI's BUY or WAIT explanation, and any paper order acknowledgement. This AI does not produce a numeric confidence score.</p>
      <p>Entry acknowledgement records Alpaca's response. Check Alpaca Paper Orders for fills and stop-loss or take-profit execution.</p>
      {auto?.activity?.length ? <ol>{auto.activity.map(event =>
        <li key={event.id}><time dateTime={event.created}>{new Date(event.created).toLocaleString()}</time> · {event.message}</li>
      )}</ol> : <p>New scans will appear here after automation runs.</p>}
    </details>
    <p>Send a simulated buy limit order with a stop loss and take profit. Check fills and exit orders in your Alpaca Paper dashboard.</p>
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
  </section>;
}
