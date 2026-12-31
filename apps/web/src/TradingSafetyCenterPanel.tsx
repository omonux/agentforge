import { useState } from "react";
import type { ReactNode } from "react";
import { apiFetch, API } from "./api";
import { Activity, AlertOctagon, CheckCircle2, CircleAlert, RefreshCw, ShieldCheck } from "lucide-react";

type Snapshot = {
  paper: any | null;
  safety: any | null;
  spot: any | null;
  autonomous: any | null;
};

async function readStatus(path: string) {
  const response = await apiFetch(API + path, { signal: AbortSignal.timeout(10000) });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(typeof payload.detail === "string" ? payload.detail : "Status request failed (HTTP " + response.status + ").");
  }
  return payload;
}

function StatePill({ good, warning, children }: { good?: boolean; warning?: boolean; children: ReactNode }) {
  const background = good ? "rgba(45,170,112,.14)" : warning ? "rgba(220,160,55,.14)" : "rgba(130,145,165,.13)";
  const color = good ? "#72d6a5" : warning ? "#f0c36d" : "var(--muted,#9eacc0)";
  return <span style={{ display: "inline-flex", alignItems: "center", borderRadius: 999, padding: "4px 9px", background, color, fontSize: 11, fontWeight: 800, textTransform: "capitalize" }}>{children}</span>;
}

export default function TradingSafetyCenterPanel() {
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);

  async function refresh() {
    setBusy(true);
    setErrors([]);
    const paths = [
      "/api/v1/trading/auto/status",
      "/api/v1/trading/safety/status",
      "/api/v1/trading/spot-testnet/status",
      "/api/v1/trading/spot-testnet/auto/status",
    ];
    try {
      const results = await Promise.allSettled(paths.map(readStatus));
      const values = results.map((result, index) => {
        if (result.status === "fulfilled") return result.value;
        return null;
      });
      const labels = ["Paper engine", "Emergency stop", "Spot Testnet", "Autonomous Testnet"];
      setErrors(results.flatMap((result, index) => result.status === "rejected" ? [labels[index] + ": " + (result.reason instanceof Error ? result.reason.message : "status unavailable")] : []));
      setSnapshot({ paper: values[0], safety: values[1], spot: values[2], autonomous: values[3] });
    } finally {
      setBusy(false);
    }
  }

  const paperSettings = snapshot?.paper?.settings || {};
  const stopKnown = typeof snapshot?.safety?.emergency_stopped === "boolean";
  const stopActive = stopKnown ? snapshot?.safety?.emergency_stopped === true : true;
  const paperMode = paperSettings.mode === "paper";
  const testnetEnabled = snapshot?.autonomous?.enabled === true;
  const spotMode = snapshot?.spot?.mode === "SPOT_TESTNET_ONLY";

  return <section className="operator-panel" aria-labelledby="trading-safety-center-title">
    <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
      <div>
        <h3 id="trading-safety-center-title"><ShieldCheck size={17} style={{ verticalAlign: "middle", marginRight: 7 }} /> Trading Safety Center</h3>
        <p style={{ fontSize: 12, color: "var(--muted,#9eacc0)", margin: "5px 0 0" }}>Read-only overview of existing trading controls. This panel cannot start engines, reset stops or submit orders.</p>
      </div>
      <button type="button" className="operator-submit" onClick={refresh} disabled={busy}><RefreshCw size={15} />{busy ? "Checking…" : "Refresh safety checks"}</button>
    </div>

    {!snapshot && <p className="operator-research-note">Not checked yet. Refresh to read the current paper, emergency-stop and Testnet settings.</p>}

    {snapshot && <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(170px,1fr))", gap: 10, marginTop: 14 }}>
      <div className="operator-research">
        <b><Activity size={14} style={{ verticalAlign: "middle" }} /> Paper trading</b>
        <p style={{ margin: "8px 0" }}><StatePill good={paperMode && snapshot.paper?.running === false} warning={snapshot.paper?.running === true}>{snapshot.paper?.running ? "running" : snapshot.paper?.running === false ? "stopped" : "unknown"}</StatePill></p>
        <small>{paperMode ? "Paper mode confirmed" : "Paper mode not verified"}</small>
      </div>
      <div className="operator-research">
        <b><AlertOctagon size={14} style={{ verticalAlign: "middle" }} /> Emergency stop</b>
        <p style={{ margin: "8px 0" }}><StatePill good={stopKnown && !stopActive} warning={stopActive}>{!stopKnown ? "state unavailable — fail closed" : stopActive ? "ACTIVE" : "clear"}</StatePill></p>
        <small>{snapshot.safety?.reason || (stopKnown ? "No stop reason recorded" : "Could not verify the stop latch")}</small>
      </div>
      <div className="operator-research">
        <b><ShieldCheck size={14} style={{ verticalAlign: "middle" }} /> Spot execution</b>
        <p style={{ margin: "8px 0" }}><StatePill good={spotMode}>{spotMode ? "testnet only" : "not verified"}</StatePill></p>
        <small>{snapshot.spot?.live_credentials_used === false ? "Live credentials not used by this integration" : "Credential mode not verified"}</small>
      </div>
      <div className="operator-research">
        <b><Activity size={14} style={{ verticalAlign: "middle" }} /> Autonomous worker</b>
        <p style={{ margin: "8px 0" }}><StatePill good={snapshot.autonomous?.enabled === false} warning={testnetEnabled}>{testnetEnabled ? "enabled" : snapshot.autonomous?.enabled === false ? "disabled" : "unknown"}</StatePill></p>
        <small>{snapshot.autonomous?.symbol || "BTCUSDT"} · Testnet worker</small>
      </div>
    </div>}

    {snapshot && <div className="operator-research" style={{ marginTop: 12 }}>
      <b>Existing paper risk limits</b>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(135px,1fr))", gap: 12, marginTop: 10 }}>
        <div><small>Risk per trade</small><p style={{ margin: "4px 0", fontWeight: 800 }}>{paperSettings.risk_percent ?? "—"}%</p></div>
        <div><small>Daily loss stop</small><p style={{ margin: "4px 0", fontWeight: 800 }}>{paperSettings.max_daily_loss_percent ?? "—"}%</p></div>
        <div><small>Max open positions</small><p style={{ margin: "4px 0", fontWeight: 800 }}>{paperSettings.max_open_positions ?? "—"}</p></div>
        <div><small>Trades per day</small><p style={{ margin: "4px 0", fontWeight: 800 }}>{paperSettings.max_trades_per_day ?? "—"}</p></div>
        <div><small>Cooldown</small><p style={{ margin: "4px 0", fontWeight: 800 }}>{paperSettings.cooldown_minutes ?? "—"} min</p></div>
        <div><small>Paper stake cap</small><p style={{ margin: "4px 0", fontWeight: 800 }}>{paperSettings.max_paper_stake_usdt == null ? "—" : "$" + paperSettings.max_paper_stake_usdt}</p></div>
      </div>
    </div>}

    {snapshot && <div className="operator-research">
      <b>Spot Testnet limits</b>
      <p style={{ margin: "7px 0 0", fontSize: 12 }}>Per order: ${snapshot.spot?.limits_usdt?.per_order ?? snapshot.autonomous?.max_order_usdt ?? "—"} USDT · Combined daily: ${snapshot.spot?.limits_usdt?.combined_daily ?? snapshot.autonomous?.combined_daily_notional_cap_usdt ?? "—"} USDT</p>
      <p className="operator-research-note">Autonomous worker: minimum AI evidence score {snapshot.autonomous?.minimum_ai_confidence ?? "—"}; at most {snapshot.autonomous?.max_trades_per_utc_day ?? "—"} trades/day; cooldown {snapshot.autonomous?.cooldown_seconds ?? "—"} seconds. These are existing Testnet settings, not a promise of profitability.</p>
    </div>}

    {errors.length > 0 && <div className="operator-error" role="alert" style={{ marginTop: 12 }}><CircleAlert size={14} style={{ verticalAlign: "middle", marginRight: 5 }} />Some checks could not be read: {errors.join(" · ")}</div>}
    {snapshot && <p className="operator-research-note">This dashboard reports stored settings and service state only. A green status is not proof of profitable strategy performance or guaranteed exchange execution. If any safety state cannot be verified, treat trading as blocked.</p>}
  </section>;
}
