import { useState } from "react";
import { Activity, AlertTriangle, BookOpenCheck, CheckCircle2, ClipboardCheck, Copy, Download, ExternalLink, FileSearch, LoaderCircle, LockKeyhole, RefreshCw, ShieldAlert, ShieldCheck, Wifi } from "lucide-react";
import { API, apiFetch } from "./api";
import "./ghostlink-security.css";

type CheckState = "pass" | "warn" | "fail";
type SecurityCheck = { id: string; title: string; detail: string; state: CheckState };
type Report = { checkedAt: string; checks: SecurityCheck[]; service: { status: string; storage: string; aiConfigured: boolean } };

function StatusIcon({ state }: { state: CheckState }) {
  if (state === "pass") return <CheckCircle2 size={17} aria-hidden="true" />;
  if (state === "fail") return <ShieldAlert size={17} aria-hidden="true" />;
  return <AlertTriangle size={17} aria-hidden="true" />;
}

export default function GhostlinkSecurityOperations() {
  const [checking, setChecking] = useState(false);
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const runSelfCheck = async () => {
    setChecking(true);
    setError("");
    setNotice("");
    try {
      const healthResponse = await apiFetch(API + "/health", { signal: AbortSignal.timeout(15000) });
      let health: any = {};
      try { health = await healthResponse.json(); } catch { /* report the HTTP result below */ }
      const authResponse = await apiFetch(API + "/api/v1/auth/me", { signal: AbortSignal.timeout(15000) }).catch(() => null);
      const headers = healthResponse.headers;
      const csp = headers.get("content-security-policy") || "";
      const checks: SecurityCheck[] = [
        { id: "https", title: "Encrypted browser connection", detail: window.location.protocol === "https:" ? "This workspace is being opened over HTTPS." : "This page is not using HTTPS. Use the secure Render URL.", state: window.location.protocol === "https:" ? "pass" : "fail" },
        { id: "api", title: "Backend and database health", detail: healthResponse.ok && health.database_connected ? "The API responded and reports its database as connected." : "The API or database health check did not return a healthy result.", state: healthResponse.ok && health.database_connected ? "pass" : "fail" },
        { id: "session", title: "Private owner session", detail: authResponse?.ok ? "The backend recognizes the current signed-in session." : "The backend did not confirm an authenticated session. Sign in again if needed.", state: authResponse?.ok ? "pass" : "fail" },
        { id: "csp", title: "Content Security Policy", detail: csp ? "A Content Security Policy header is present." : "No Content-Security-Policy header was visible on the health response.", state: csp ? "pass" : "warn" },
        { id: "frame", title: "Clickjacking protection", detail: headers.get("x-frame-options") || csp.toLowerCase().includes("frame-ancestors") ? "A frame restriction is present." : "No frame restriction was visible on the health response.", state: headers.get("x-frame-options") || csp.toLowerCase().includes("frame-ancestors") ? "pass" : "warn" },
        { id: "mime", title: "MIME-sniffing protection", detail: headers.get("x-content-type-options")?.toLowerCase() === "nosniff" ? "X-Content-Type-Options is set to nosniff." : "The nosniff response header was not visible.", state: headers.get("x-content-type-options")?.toLowerCase() === "nosniff" ? "pass" : "warn" },
        { id: "referrer", title: "Referrer privacy policy", detail: headers.get("referrer-policy") ? "A Referrer-Policy header is present." : "No Referrer-Policy header was visible on the health response.", state: headers.get("referrer-policy") ? "pass" : "warn" },
        { id: "permissions", title: "Browser permissions policy", detail: headers.get("permissions-policy") ? "A Permissions-Policy header is present." : "No Permissions-Policy header was visible on the health response.", state: headers.get("permissions-policy") ? "pass" : "warn" },
        { id: "hsts", title: "HTTPS downgrade protection", detail: headers.get("strict-transport-security") ? "Strict-Transport-Security is present." : "HSTS was not visible. Confirm the reverse proxy adds it in production.", state: headers.get("strict-transport-security") || window.location.hostname === "localhost" ? "pass" : "warn" },
      ];
      setReport({
        checkedAt: new Date().toISOString(),
        checks,
        service: {
          status: health.status || (healthResponse.ok ? "reachable" : "unhealthy"),
          storage: health.storage || "unknown",
          aiConfigured: Boolean(health.ai_configured),
        },
      });
      setNotice("Workspace self-check completed. Review each result and address warnings.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "The security self-check could not complete.");
    } finally {
      setChecking(false);
    }
  };

  const summary = report ? [
    "OMONUX CYBERSPACE SECURITY REPORT",
    "Checked: " + report.checkedAt,
    ...report.checks.map(check => check.state.toUpperCase() + " — " + check.title + ": " + check.detail),
    "Service: " + report.service.status + " | Storage: " + report.service.storage + " | AI configured: " + report.service.aiConfigured,
    "",
    "This is a workspace configuration self-check, not a penetration test or a guarantee that the application is vulnerability-free.",
  ].join("\n") : "";

  const exportReport = () => {
    if (!report) return;
    const blob = new Blob([JSON.stringify({ ...report, scope: "AgentForge workspace self-check only; no external assets scanned" }, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = "omonux-cyberspace-security-report.json";
    anchor.click();
    URL.revokeObjectURL(url);
    setNotice("Security report exported.");
  };

  const copyReport = async () => {
    if (!report) return;
    try {
      await navigator.clipboard.writeText(summary);
      setNotice("Security report copied to clipboard.");
    } catch {
      setError("Clipboard access was blocked by the browser. Use Export report instead.");
    }
  };

  const passed = report?.checks.filter(check => check.state === "pass").length ?? 0;
  const warnings = report?.checks.filter(check => check.state === "warn").length ?? 0;
  const failed = report?.checks.filter(check => check.state === "fail").length ?? 0;

  return <div className="ghostlink-room cyberspace-room">
    <section className="ghostlink-hero cyberspace-hero">
      <div className="ghostlink-hero-mark"><ShieldCheck size={25}/></div>
      <div className="ghostlink-hero-copy"><span>OMONUX · DEFENSIVE SECURITY</span><h2>CyberSpace Security Center</h2><p>Protect your AgentForge workspace, check its security posture and keep a clear record of what needs attention.</p></div>
      <div className="ghostlink-status"><i/> WORKSPACE SELF-CHECK</div>
    </section>

    <section className="cyberspace-run-card">
      <div className="cyberspace-run-copy"><span>LIVE WORKSPACE DIAGNOSTICS</span><h3>Check your AgentForge security</h3><p>Check the live HTTPS connection, backend and database health, signed-in session, and browser-facing security headers. This check only examines your own AgentForge workspace.</p></div>
      <button type="button" className="cyberspace-primary" onClick={runSelfCheck} disabled={checking}>{checking ? <><LoaderCircle className="cyberspace-spin" size={17}/> Checking…</> : <><RefreshCw size={17}/> Run security check</>}</button>
    </section>

    {error && <div className="cyberspace-message error" role="alert">{error}</div>}
    {notice && <div className="cyberspace-message" role="status"><CheckCircle2 size={16}/>{notice}</div>}

    {report && <section className="cyberspace-results" aria-live="polite">
      <div className="cyberspace-results-head"><div><span>LAST SELF-CHECK</span><h3>Security check results</h3><small>{new Date(report.checkedAt).toLocaleString()}</small></div><div className="cyberspace-report-actions"><button type="button" onClick={copyReport}><Copy size={15}/> Copy</button><button type="button" onClick={exportReport}><Download size={15}/> Export report</button></div></div>
      <div className="cyberspace-score-row">
        <div><b className="pass-number">{passed}</b><span>Passed</span></div><div><b className="warn-number">{warnings}</b><span>Warnings</span></div><div><b className="fail-number">{failed}</b><span>Needs attention</span></div>
      </div>
      <div className="cyberspace-check-list">{report.checks.map(check => <article className={"cyberspace-check " + check.state} key={check.id}><StatusIcon state={check.state}/><div><b>{check.title}</b><p>{check.detail}</p></div><span>{check.state === "pass" ? "PASS" : check.state === "warn" ? "REVIEW" : "ACTION"}</span></article>)}</div>
      <p className="cyberspace-disclaimer">This is a configuration and availability self-check, not a vulnerability scan or penetration test. Missing headers may also be hidden by an upstream proxy; verify them in the deployed response before changing production configuration.</p>
    </section>}

    <div className="cyberspace-capability-grid">
      <article><Activity/><h3>Workspace health</h3><p>Check backend availability, database connectivity and service status from the live deployment.</p><small>AVAILABLE · LIVE CHECK</small></article>
      <article><LockKeyhole/><h3>Security configuration</h3><p>Review HTTPS, session recognition and browser security headers returned by your workspace.</p><small>AVAILABLE · LIVE CHECK</small></article>
      <article><BookOpenCheck/><h3>Security policy</h3><p>Read the deployment safeguards, known limitations and requirements before opening AgentForge to customers.</p><small><a href="https://github.com/omonux/agentforge/blob/main/SECURITY.md" target="_blank" rel="noreferrer">Open SECURITY.md <ExternalLink size={12}/></a></small></article>
    </div>

    <section className="cyberspace-scope">
      <div><span>AUTHORIZED SECURITY TESTING</span><h3>Asset scanning and penetration testing</h3><p>These require a dedicated scanner service, a verified asset allowlist, and a controlled job runner. They are not falsely marked as active here. No third-party domains, IP addresses or systems are scanned from this page.</p></div>
      <div className="cyberspace-scope-status"><Wifi size={17}/> Scanner integration not connected</div>
    </section>
    <div className="ghostlink-footer"><ShieldCheck size={14}/> Omonux CyberSpace <span>·</span> defensive-first workspace protection</div>
  </div>;
}
