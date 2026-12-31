import { useState } from "react";
import { apiFetch, API } from "./api";
import { Activity, RefreshCw, ShieldCheck } from "lucide-react";

type Status = {
  configured?: boolean;
  hummingbot_api?: { status?: string; version?: string | null; accounts_count?: number; connectors_count?: number };
  condor_runtime?: { status?: string; workspace_configured?: boolean };
  capabilities?: string[];
};

export default function CondorIntegrationPanel() {
  const [data, setData] = useState<Status | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function refresh() {
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch(API + "/api/v1/condor/status", { signal: AbortSignal.timeout(8000) });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof payload.detail === "string" ? payload.detail : "Could not check the Condor connection.");
      setData(payload);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Condor status is unavailable.");
    } finally {
      setBusy(false);
    }
  }

  const apiStatus = data?.hummingbot_api?.status || "not_checked";
  const label = (value: string) => value.replaceAll("_", " ");
  return <section className="operator-panel" aria-labelledby="condor-integration-title">
    <div style={{display:"flex",alignItems:"center",justifyContent:"space-between",gap:12,flexWrap:"wrap"}}>
      <div><h3 id="condor-integration-title">Condor · Hummingbot connection</h3><p style={{fontSize:12,color:"var(--muted,#9eacc0)",margin:"5px 0 0"}}>Read-only service check. No bot controls or order actions are exposed.</p></div>
      <button type="button" className="operator-submit" onClick={refresh} disabled={busy}><RefreshCw size={15}/>{busy?"Checking…":"Check connection"}</button>
    </div>
    {data && <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(180px,1fr))",gap:10,marginTop:14}}>
      <div className="operator-research"><b><Activity size={14} style={{verticalAlign:"middle"}}/> Hummingbot API</b><p style={{margin:"8px 0 0",textTransform:"capitalize"}}>{label(apiStatus)}</p>{data.hummingbot_api?.version&&<small>Version {data.hummingbot_api.version}</small>}{data.hummingbot_api?.accounts_count!=null&&<small style={{display:"block"}}>{data.hummingbot_api.accounts_count} accounts · {data.hummingbot_api.connectors_count ?? 0} connectors</small>}</div>
      <div className="operator-research"><b><ShieldCheck size={14} style={{verticalAlign:"middle"}}/> Condor agent runtime</b><p style={{margin:"8px 0 0",textTransform:"capitalize"}}>{label(data.condor_runtime?.status || "not_verified")}</p><small>{data.condor_runtime?.workspace_configured?"Workspace URL configured":"Workspace URL not configured"}</small></div>
    </div>}
    {error&&<p className="operator-error" role="alert">{error}</p>}
    {data&&<p className="operator-research-note">The Hummingbot API check does not prove that Condor's Telegram/agent process is running. Configure the API URL and dedicated credentials in the backend environment; never enter secrets in this page.</p>}
    {!data&&!error&&<p className="operator-research-note">Not checked yet. Configure HUMMINGBOT_API_BASE_URL, HUMMINGBOT_API_USERNAME and HUMMINGBOT_API_PASSWORD on the backend first.</p>}
  </section>;
}
