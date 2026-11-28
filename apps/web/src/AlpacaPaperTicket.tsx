import { useRef, useState, type FormEvent } from "react";
import { API, apiFetch } from "./api";

export default function AlpacaPaperTicket() {
  const submitting = useRef(false);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState("");
  const [reference, setReference] = useState("");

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
