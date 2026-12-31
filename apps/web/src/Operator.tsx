import { useState } from "react";
import { apiFetch, API } from "./api";
import CondorIntegrationPanel from "./CondorIntegrationPanel";
import TradingSafetyCenterPanel from "./TradingSafetyCenterPanel";
import { Bot, BrainCircuit, CheckCircle2, CircleAlert, Code2, Compass, LoaderCircle, LockKeyhole, Send, ShieldCheck, Store, TrendingUp, Workflow } from "lucide-react";

const departments = [
  { id: "auto", name: "Central AI Operator", detail: "Understand your objective, route it to specialists and coordinate multi-agent work.", icon: BrainCircuit },
  { id: "research", name: "Research & Market Intelligence", detail: "Search the live web, read accessible websites, compare sources and prepare cited reports.", icon: Compass },
  { id: "sales", name: "Sales", detail: "Qualify prospects, prepare offers and plan follow-ups.", icon: TrendingUp },
  { id: "support", name: "Customer Support", detail: "Understand customer issues and prepare accurate replies.", icon: ShieldCheck },
  { id: "content", name: "Content Studio", detail: "Create scripts, campaigns and content plans.", icon: Bot },
  { id: "automation", name: "Automation", detail: "Design repeatable workflows and operational checklists.", icon: Workflow },
];

export default function Operator({ onNotice }: { onNotice?: (message: string) => void }) {
  const [task, setTask] = useState("");
  const [department, setDepartment] = useState("auto");
  const [orchestrationId, setOrchestrationId] = useState("");
  const [title, setTitle] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState("");
  const [research, setResearch] = useState<any>(null);
  const [error, setError] = useState("");
  const [history, setHistory] = useState<any[]>([]);
  const [pendingConfirmation, setPendingConfirmation] = useState<{message:string;action:string}|null>(null);
  const [lastData, setLastData] = useState<any>(null);
  const run = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!task.trim()) return;
    setBusy(true); setError(""); setResult(""); setResearch(null); setPendingConfirmation(null); setLastData(null);
    try {
      const requestTitle = title.trim();
      const body = department === "auto"
        ? { message: ((requestTitle ? "Objective title: " + requestTitle + "\n\n" : "") + task.trim()).slice(0, 2000), confirm: false }
        : { agent: department, title: requestTitle || "Operator task", prompt: task.trim() };
      const endpoint = department === "auto" ? "/api/v1/assistant/command" : "/api/v1/tasks";
      const response = await apiFetch(API + endpoint, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(120_000) });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "The task could not be completed (HTTP " + response.status + ").");
      const output = department === "auto"
        ? (typeof data.message === "string" && data.message.trim() ? data.message : JSON.stringify(data, null, 2) || "The Operator returned an empty response.")
        : (typeof data.output === "string" && data.output.trim() ? data.output : typeof data.result === "string" && data.result.trim() ? data.result : JSON.stringify(data, null, 2) || "The specialist returned an empty response.");
      setResult(output);
      setLastData(data.data || null);
      if (data.kind === "confirmation" && typeof data.message === "string") setPendingConfirmation({ message: data.message, action: data.action || "confirm" });
      const parsedLinks = output.split("\n").flatMap((line, index, allLines) => { const match = line.match(/^\[(\d+)\]\s+(.+)$/); const url = allLines[index + 1]?.match(/^(https?:\/\/\S+)/)?.[1]; return match && url ? [{ id: Number(match[1]), title: match[2], url, provider: "Research", fetch_status: "see report" }] : []; });
      const sources = Array.isArray(data.data?.sources) ? data.data.sources : parsedLinks;
      setResearch(data.data?.research_mode === "live_web" || sources.length ? { sources, providers: Array.isArray(data.data?.providers_used) ? data.data.providers_used : [], pagesRead: data.data?.pages_read ?? null, errors: Array.isArray(data.data?.provider_errors) ? data.data.provider_errors : [] } : null);
      setOrchestrationId(data.data?.orchestration_id || "");
      setHistory(items => [{ id: data.data?.orchestration_id || data.data?.task_id || data.id || Date.now(), title: requestTitle || task.trim().slice(0, 64), department, status: data.data?.status || data.status || "submitted" }, ...items].slice(0, 6));
      onNotice?.(department === "auto" ? "Objective sent to the Central AI Operator." : "Operator task submitted to " + (departments.find(item => item.id === department)?.name || department) + ".");
    } catch (e) { setError(e instanceof Error ? e.message : "Operator unavailable."); }
    finally { setBusy(false); }
  };
  const confirmPendingAction = async () => {
    if (!pendingConfirmation || !task.trim()) return;
    setBusy(true); setError("");
    try {
      const response = await apiFetch(API + "/api/v1/assistant/command", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: task.trim(), confirm: true }),
        signal: AbortSignal.timeout(120_000),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "The approved action failed (HTTP " + response.status + ").");
      setResult(typeof data.message === "string" ? data.message : JSON.stringify(data, null, 2));
      setLastData(data.data || null);
      setPendingConfirmation(data.kind === "confirmation" ? { message: data.message, action: data.action || "confirm" } : null);
      onNotice?.("AgentForge returned the result of the confirmed action.");
    } catch (e) { setError(e instanceof Error ? e.message : "Could not confirm the action."); }
    finally { setBusy(false); }
  };
  const refreshOrchestration = async () => {
    if (!orchestrationId) return;
    try {
      const response = await apiFetch(API + "/api/v1/orchestrations/" + orchestrationId, { signal: AbortSignal.timeout(15_000) });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Could not refresh orchestration (HTTP " + response.status + ").");
      const lines = [
        "Orchestration: " + data.id,
        "Overall status: " + data.status,
        ...((data.tasks || []).map((item: any) => item.agent + ": " + item.status + " · " + item.id + (item.error ? " · " + item.error : "")))
      ];
      setResult(lines.join("\n"));
      setResearch(null);
      setHistory(items => items.map(item => item.id === orchestrationId ? { ...item, status: data.status } : item));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not refresh orchestration.");
    }
  };
  return <div className="operator-page">
    <style>{`.operator-page{display:grid;gap:20px}.operator-hero{position:relative;overflow:hidden;border:1px solid var(--line,#263447);border-radius:20px;padding:26px;background:linear-gradient(135deg,rgba(39,92,150,.22),rgba(22,30,48,.94));display:flex;align-items:center;justify-content:space-between;gap:20px}.operator-hero h2{font-size:26px;margin:8px 0}.operator-hero p{max-width:650px;color:var(--muted,#9eacc0);margin:0;line-height:1.6}.operator-kicker{font-size:11px;letter-spacing:1.5px;color:#8fc5ff;font-weight:800}.operator-orb{width:76px;height:76px;flex:0 0 76px;border-radius:24px;display:grid;place-items:center;background:rgba(74,151,238,.16);border:1px solid rgba(112,181,255,.4);color:#9dccff}.operator-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}.operator-dept{border:1px solid var(--line,#263447);border-radius:14px;padding:16px;background:var(--panel,#111b2a);text-align:left;color:inherit;cursor:pointer}.operator-dept.selected{border-color:#65aef7;box-shadow:0 0 0 1px rgba(101,174,247,.2)}.operator-dept svg{color:#8fc5ff}.operator-dept b{display:block;margin:10px 0 6px}.operator-dept p{font-size:12px;color:var(--muted,#9eacc0);line-height:1.5;margin:0}.operator-work{display:grid;grid-template-columns:minmax(0,1.4fr) minmax(240px,.8fr);gap:16px}.operator-panel{border:1px solid var(--line,#263447);border-radius:16px;padding:20px;background:var(--panel,#111b2a)}.operator-panel h3{margin:0 0 8px}.operator-panel label{display:block;font-size:12px;font-weight:700;margin:14px 0 7px}.operator-panel input,.operator-panel textarea{width:100%;box-sizing:border-box;border:1px solid var(--line,#34445a);border-radius:10px;background:var(--input,#0c1420);color:inherit;padding:12px;font:inherit}.operator-panel textarea{min-height:140px;resize:vertical}.operator-submit{display:inline-flex;align-items:center;gap:8px;margin-top:14px;border:0;border-radius:10px;background:#2679c9;color:white;padding:11px 16px;font-weight:700;cursor:pointer}.operator-submit:disabled{opacity:.55;cursor:wait}.operator-output{white-space:pre-wrap;overflow-wrap:anywhere;line-height:1.6;font-size:13px;max-height:420px;overflow:auto;color:var(--text,#dce7f5)}.operator-research{border:1px solid var(--line,#263447);border-radius:12px;padding:12px;margin-top:14px;background:rgba(24,45,67,.28)}.operator-research-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap;font-size:12px;color:var(--muted,#9eacc0);margin-bottom:9px}.operator-research-list{display:grid;gap:9px}.operator-research-link{display:grid;gap:3px;text-decoration:none;color:var(--text,#dce7f5);font-size:13px}.operator-research-link b{color:#8fc5ff}.operator-research-link small{color:var(--muted,#9eacc0)}.operator-research-note{font-size:11px;color:var(--muted,#9eacc0);margin-top:10px}.operator-safety{display:flex;gap:9px;align-items:flex-start;font-size:12px;color:var(--muted,#9eacc0);line-height:1.5;margin-top:14px}.operator-error{color:#ff9e9e;font-size:13px}.operator-history{display:grid;gap:10px}.operator-history div{display:flex;gap:10px;align-items:center;font-size:12px}.operator-history small{display:block;color:var(--muted,#9eacc0);margin-top:3px}@media(max-width:760px){.operator-work{grid-template-columns:1fr}.operator-hero{align-items:flex-start}.operator-orb{width:54px;height:54px;flex-basis:54px}}`}</style>
    <section className="operator-hero"><div><span className="operator-kicker">OMONUX INTELLIGENCE CORE · LIVE WEB RESEARCH</span><h2>AgentForge Operator</h2><p>Your central operations desk. Route work to AgentForge specialists, search live public websites, read accessible pages and open cited sources. AI synthesis uses your configured provider.</p></div><div className="operator-orb"><BrainCircuit size={36}/></div></section>
    <CondorIntegrationPanel/>
    <TradingSafetyCenterPanel/>
    <div><h3 style={{margin:"0 0 12px"}}>Choose a department</h3><div className="operator-grid">{departments.map(item=>{const Icon=item.icon;return <button type="button" key={item.id} className={"operator-dept "+(department===item.id?"selected":"")} onClick={()=>setDepartment(item.id)}><Icon size={20}/><b>{item.name}</b><p>{item.detail}</p></button>})}</div></div>
    <div className="operator-work"><form className="operator-panel" onSubmit={run}><h3>Give the Operator a task</h3><p style={{fontSize:12,color:"var(--muted,#9eacc0)"}}>The Operator routes natural-language requests to connected AgentForge tools and specialist agents. It can perform bounded multi-step work, show execution evidence and pause for approval where required.</p><label htmlFor="operator-title">Task name</label><input id="operator-title" value={title} onChange={e=>setTitle(e.target.value)} placeholder="e.g. Find a profitable product opportunity"/><label htmlFor="operator-task">Your instructions</label><textarea id="operator-task" required value={task} onChange={e=>setTask(e.target.value)} placeholder="Explain what you want AgentForge to accomplish, what market or customer it should focus on, and what a useful result looks like."/><button className="operator-submit" disabled={busy||!task.trim()}>{busy?<><LoaderCircle size={16}/> Working…</>:<><Send size={16}/> Run with AgentForge</>}</button><div className="operator-safety"><LockKeyhole size={16}/> The Operator can use connected AgentForge tools. Financial actions, customer-facing sends, publishing and production changes remain protected by explicit authorization and the connected service controls.</div>{error&&<p className="operator-error"><CircleAlert size={15}/> {error}</p>}</form>
    <section className="operator-panel"><h3>Operator result</h3>{result?<div className="operator-output">{result}</div>:<p style={{fontSize:13,color:"var(--muted,#9eacc0)"}}>Your task or orchestration result will appear here.</p>}{pendingConfirmation&&<div className="operator-research" role="alert"><div className="operator-research-head"><LockKeyhole size={15}/><b>Approval required</b></div><p>{pendingConfirmation.message}</p><button type="button" className="operator-submit" disabled={busy} onClick={confirmPendingAction}>{busy?"Processing…":"Approve this action"}</button><p className="operator-research-note">Only approve if this is the exact action you requested. The backend revalidates its safety checks.</p></div>}{research&&<div className="operator-research"><div className="operator-research-head"><CheckCircle2 size={14}/><b>Live web research</b><span>{research.sources.length} sources</span>{research.pagesRead!=null&&<span>· {research.pagesRead} pages read</span>}{research.providers.length>0&&<span>· {research.providers.join(", ")}</span>}</div><div className="operator-research-list">{research.sources.map((source:any)=><a className="operator-research-link" href={source.url} target="_blank" rel="noopener noreferrer" key={source.id+"-"+source.url}><b>[{source.id}] {source.title}</b><small>{source.provider||"Public website"} · {source.published||source.fetch_status||"Retrieved"} · {source.url}</small></a>)}</div>{research.errors.length>0&&<p className="operator-research-note">Some search providers were unavailable. Results may be incomplete.</p>}</div>}{orchestrationId&&<button type="button" className="operator-submit" onClick={refreshOrchestration}>Refresh coordination status</button>}{lastData?.sequence&&<div className="operator-research"><b>Execution ledger</b><p>{lastData.sequence.steps_completed} of {lastData.sequence.steps_requested} steps completed · {lastData.sequence.status}</p>{lastData.sequence.results?.map((item:any)=><p key={item.step}>{item.step}. {item.tool}: {item.status} — {item.message}</p>)}</div>}<div className="operator-safety"><CheckCircle2 size={16}/> Results are returned from the existing AgentForge task service.</div><hr style={{border:0,borderTop:"1px solid var(--line,#263447)",margin:"18px 0"}}/><h3>Recent Operator runs</h3><div className="operator-history">{history.length?history.map(item=><div key={item.id}><Code2 size={16}/><span><b>{item.title}</b><small>{item.department} · {item.status}</small></span></div>):<small style={{color:"var(--muted,#9eacc0)"}}>No Operator runs in this session yet.</small>}</div></section></div>
    <section className="operator-panel"><h3>Self-improvement & permissions</h3><p style={{fontSize:13,color:"var(--muted,#9eacc0)",lineHeight:1.6}}>The Central AI Operator routes a natural-language objective through the assistant command API. Multi-agent plans are stored as orchestrations with specialist task IDs, dependencies, execution status and results. Direct external integrations, source-code editing and persistent conversational memory remain separately permissioned capabilities and are not implied by task completion.</p><div className="operator-safety"><ShieldCheck size={16}/> Recommended policy: allow research and draft changes automatically; require your approval for code merges, production settings, deployments, customer-facing sends and financial actions.</div></section>
  </div>;
}
