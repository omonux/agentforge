import { useState } from "react";
import { Activity, AlertTriangle, ArrowRight, BookOpenCheck, ClipboardList, LockKeyhole, Radar, ShieldCheck, ShieldAlert } from "lucide-react";
import "./ghostlink-security.css";

type Mode = "defensive" | "offensive";
export default function GhostlinkSecurityOperations() {
  const [mode, setMode] = useState<Mode>("defensive");
  return <div className="ghostlink-room">
    <section className="ghostlink-hero">
      <div className="ghostlink-hero-mark"><ShieldCheck size={25}/></div>
      <div className="ghostlink-hero-copy"><span>OMONUX SECURITY OPERATIONS</span><h2>Ghostlink Security Operations</h2><p>A separate security workspace for authorized assessments, findings and remediation.</p></div>
      <div className="ghostlink-status"><i/> SERVICE NOT CONNECTED</div>
    </section>
    <div className="ghostlink-notice"><LockKeyhole size={17}/><div><b>Isolated integration · setup pending</b><p>This department is added to AgentForge, but no Ghostlink service is connected and no scans can run yet. Your existing Ghostlink repository and other AgentForge departments are unchanged.</p></div></div>
    <div className="ghostlink-mode-tabs" role="tablist" aria-label="Security mode">
      <button type="button" role="tab" aria-selected={mode==="defensive"} className={mode==="defensive"?"selected":""} onClick={()=>setMode("defensive")}><ShieldCheck size={17}/> Defensive</button>
      <button type="button" role="tab" aria-selected={mode==="offensive"} className={mode==="offensive"?"selected":""} onClick={()=>setMode("offensive")}><Radar size={17}/> Authorized offensive</button>
    </div>
    {mode==="defensive" ? <div className="ghostlink-capability-grid">
      <article><Activity/><h3>Asset & exposure review</h3><p>Inventory approved assets and review externally visible services.</p><small>Planned capability</small></article>
      <article><ShieldAlert/><h3>Vulnerability assessment</h3><p>Identify and prioritize security weaknesses with evidence and safe checks.</p><small>Planned capability</small></article>
      <article><BookOpenCheck/><h3>Remediation tracking</h3><p>Record recommended fixes, owners, verification and closure history.</p><small>Planned capability</small></article>
    </div> : <div className="ghostlink-capability-grid">
      <article><Radar/><h3>Scoped reconnaissance</h3><p>Assess only explicitly approved domains, IP ranges and test environments.</p><small>Planned capability</small></article>
      <article><LockKeyhole/><h3>Controlled validation</h3><p>Validate suspected issues with non-destructive checks and clear limits.</p><small>Planned capability</small></article>
      <article><ClipboardList/><h3>Evidence & reporting</h3><p>Produce reproducible findings, severity, impact and safe reproduction notes.</p><small>Planned capability</small></article>
    </div>}
    <section className="ghostlink-next">
      <div><span>INTEGRATION CHECKLIST</span><h3>What is needed to make scans live</h3></div>
      <ul><li><span>01</span> Deploy a separate Ghostlink-compatible security service.</li><li><span>02</span> Configure an authenticated service URL and secret in Render.</li><li><span>03</span> Add an explicit allowlist of assets you own or are authorized to test.</li><li><span>04</span> Connect scan jobs, findings and audit history through a restricted API.</li></ul>
      <p><AlertTriangle size={16}/> No target is scanned, contacted or modified by this preview.</p>
    </section>
    <div className="ghostlink-footer">Separate service boundary <ArrowRight size={14}/> AgentForge workspace · approval-first security testing</div>
  </div>;
}
