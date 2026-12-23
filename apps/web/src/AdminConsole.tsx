import { useCallback, useEffect, useState } from "react";
import { Activity, AlertTriangle, Database, KeyRound, RefreshCw, ShieldCheck, TerminalSquare } from "lucide-react";
import { apiFetch, API } from "./api";

type AdminSnapshot = {
  authority: string;
  mode: string;
  generated_at: string;
  capabilities: Record<string, boolean>;
  inventory: { tables: string[]; counts: Record<string, number> };
  integrations: Array<{ name: string; configured: boolean; secret_value_exposed: boolean }>;
  trading: { settings: Record<string, unknown> | null; safety: Record<string, unknown> | null };
};
type AuditEvent = { id: string; actor: string; action: string; details: Record<string, unknown>; created_at: string };

export default function AdminConsole() {
  const [snapshot, setSnapshot] = useState<AdminSnapshot | null>(null);
  const [events, setEvents] = useState<AuditEvent[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const refresh = useCallback(async () => {
    setBusy(true);
    setError("");
    try {
      const [overviewResponse, auditResponse] = await Promise.all([
        apiFetch(API + "/api/v1/admin/overview"),
        apiFetch(API + "/api/v1/admin/audit?limit=30"),
      ]);
      const overview = await overviewResponse.json();
      const audit = await auditResponse.json();
      if (!overviewResponse.ok) throw new Error(overview.detail || "Admin overview failed");
      if (!auditResponse.ok) throw new Error(audit.detail || "Admin audit history failed");
      setSnapshot(overview);
      setEvents(audit.events || []);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load admin data");
    } finally {
      setBusy(false);
    }
  }, []);

  useEffect(() => { void refresh(); }, [refresh]);

  const countEntries = Object.entries(snapshot?.inventory.counts || {});
  const capabilities = Object.entries(snapshot?.capabilities || {});

  return <div style={{ display: "grid", gap: 18 }}>
    <section className="panel" style={{ padding: 22 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
          <div className="featureicon"><ShieldCheck /></div>
          <div><small>OWNER-DELEGATED ADMINISTRATION</small><h2 style={{ margin: "5px 0" }}>Admin Console</h2><p style={{ margin: 0 }}>Owner-authorized workspace administration backed by the configured database.</p></div>
        </div>
        <button className="secondary" type="button" onClick={() => void refresh()} disabled={busy}><RefreshCw size={15}/>{busy ? "Refreshing…" : "Refresh data"}</button>
      </div>
      <div className="operator-safety" style={{ marginTop: 18 }}><AlertTriangle size={16}/> Operator can inspect workspace data and make audited updates to supported CRM, support, content and workflow records. Deletion, secret readback, external sends, deployments and live financial execution remain disabled.</div>
      {error && <p role="alert" style={{ color: "var(--danger,#ef6b73)" }}>{error}</p>}
      {snapshot && <small style={{ display: "block", marginTop: 12, color: "var(--muted,#9eacc0)" }}>Authority: {snapshot.authority} · Mode: {snapshot.mode} · Updated: {new Date(snapshot.generated_at).toLocaleString()}</small>}
    </section>

    {snapshot && <>
      <div className="stats">
        <div className="panel"><Database/><small>Database tables</small><h2>{snapshot.inventory.tables.length}</h2><span>Detected in workspace</span></div>
        <div className="panel"><KeyRound/><small>Configured integrations</small><h2>{snapshot.integrations.length}</h2><span>Names only · values hidden</span></div>
        <div className="panel"><Activity/><small>Tracked records</small><h2>{countEntries.reduce((sum, [, value]) => sum + value, 0)}</h2><span>Across supported modules</span></div>
        <div className="panel"><TerminalSquare/><small>Audit events</small><h2>{events.length}</h2><span>Recent admin activity</span></div>
      </div>

      <section className="panel" style={{ padding: 22 }}>
        <h3>Workspace inventory</h3>
        <div className="operator-history">{countEntries.map(([name, count]) => <div key={name}><Database size={16}/><span><b>{name.replace(/_/g, " ")}</b><small>Stored records</small></span><strong>{count}</strong></div>)}</div>
      </section>

      <section className="panel" style={{ padding: 22 }}>
        <h3>Permission and capability status</h3>
        <div className="operator-history">{capabilities.map(([name, enabled]) => <div key={name}><ShieldCheck size={16}/><span><b>{name.replace(/_/g, " ")}</b><small>{enabled ? "Available in this release" : "Not enabled in this release"}</small></span><strong>{enabled ? "ON" : "OFF"}</strong></div>)}</div>
      </section>

      <section className="panel" style={{ padding: 22 }}>
        <h3>Integration connections</h3>
        {snapshot.integrations.length ? <div className="operator-history">{snapshot.integrations.map(item => <div key={item.name}><KeyRound size={16}/><span><b>{item.name.replace(/_/g, " ")}</b><small>Credential material is never returned</small></span><strong>{item.configured ? "Configured" : "Missing"}</strong></div>)}</div> : <p>No saved integration credentials were detected.</p>}
      </section>

      <section className="panel" style={{ padding: 22 }}>
        <h3>Trading safety snapshot</h3>
        <p>Paper-trading configuration only. No exchange order controls are exposed here.</p>
        <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere", maxHeight: 280, overflow: "auto" }}>{JSON.stringify(snapshot.trading, null, 2)}</pre>
      </section>

      <section className="panel" style={{ padding: 22 }}>
        <h3>Admin audit history</h3>
        {events.length ? <div className="operator-history">{events.map(event => <div key={event.id}><Activity size={16}/><span><b>{event.action}</b><small>{event.actor} · {new Date(event.created_at).toLocaleString()}</small></span></div>)}</div> : <p>No admin events recorded yet.</p>}
      </section>
    </>}
  </div>;
}
