import { useEffect, useRef, useState } from "react";
import {
  Activity,
  AlertTriangle,
  BookOpen,
  CheckCircle2,
  Clock3,
  Copy,
  Cpu,
  Download,
  FileText,
  FlaskConical,
  History,
  KeyRound,
  LoaderCircle,
  Lock,
  MessageSquare,
  Network,
  Plus,
  RefreshCw,
  Send,
  ServerCog,
  Settings2,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Target,
  Terminal,
  Trash2,
  Wrench,
} from "lucide-react";
import { API, apiFetch } from "./api";
import "./omonux-cyber.css";

async function getJson(path: string, init?: RequestInit) {
  const response = await apiFetch(API + path, init);
  let data: any = null;
  try { data = await response.json(); } catch { /* handled below */ }
  if (!response.ok) throw new Error(data?.detail || "Request failed (" + response.status + ")");
  return data;
}
const postJson = (path: string, body: any) =>
  getJson(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const patchJson = (path: string, body: any) =>
  getJson(path, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const putJson = (path: string, body: any) =>
  getJson(path, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const delJson = (path: string) => getJson(path, { method: "DELETE" });

function fmtTime(value: any) {
  if (!value) return "";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}
function shortId(value: any) { return String(value || "").slice(0, 8); }
function sevClass(value: any) { return "sev " + String(value || "info").toLowerCase(); }

const QUICK_PROMPTS = [
  { label: "Review code", prompt: "Review this code for security issues:\n```python\n\n```" },
  { label: "Review config", prompt: "Review this configuration for security problems:\n" },
  { label: "Check dependencies", prompt: "Check this dependency manifest for supply-chain and pinning risks:\n" },
  { label: "Triage logs", prompt: "Help triage this incident log excerpt:\n" },
  { label: "Plan monitoring", prompt: "Design a security monitoring and alerting plan for a small FastAPI web application." },
  { label: "IDOR lab", prompt: "Give me a beginner IDOR lab exercise I can run in an isolated local environment and explain the defensive fix." },
];

const TABS = [
  { id: "command", label: "Command", icon: MessageSquare },
  { id: "tasks", label: "Tasks", icon: Activity },
  { id: "reports", label: "Reports", icon: FileText },
  { id: "findings", label: "Findings", icon: ShieldAlert },
  { id: "playbooks", label: "Playbooks", icon: BookOpen },
  { id: "tools", label: "Tool Registry", icon: Wrench },
  { id: "labs", label: "Lab Research", icon: FlaskConical },
  { id: "providers", label: "AI Providers", icon: Cpu },
  { id: "targets", label: "Targets", icon: Target },
];

export default function OmonuxCyber() {
  const [tab, setTab] = useState("command");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [status, setStatus] = useState<any>(null);
  const [convos, setConvos] = useState<any[]>([]);
  const [activeConv, setActiveConv] = useState("");
  const [messages, setMessages] = useState<any[]>([]);
  const [input, setInput] = useState("");
  const [tasks, setTasks] = useState<any[]>([]);
  const [selectedTask, setSelectedTask] = useState<any>(null);
  const [reports, setReports] = useState<any[]>([]);
  const [selectedReport, setSelectedReport] = useState<any>(null);
  const [executions, setExecutions] = useState<any[]>([]);
  const [toolsData, setToolsData] = useState<any>(null);
  const [labsData, setLabsData] = useState<any>(null);
  const [providersData, setProvidersData] = useState<any>(null);
  const [settingsData, setSettingsData] = useState<any>(null);
  const [targetsData, setTargetsData] = useState<any>(null);
  const [findingsData, setFindingsData] = useState<any>(null);
  const [selectedFinding, setSelectedFinding] = useState<any>(null);
  const [findingNote, setFindingNote] = useState("");
  const [findingFilter, setFindingFilter] = useState("");
  const [playbooksData, setPlaybooksData] = useState<any>(null);
  const [interopData, setInteropData] = useState<any>(null);
  const [selectedPlaybook, setSelectedPlaybook] = useState("");
  const [findingBusy, setFindingBusy] = useState("");
  const [providerForm, setProviderForm] = useState({ name: "", base_url: "", model: "", api_key: "", timeout_seconds: 45, max_retries: 2, activate: true });
  const [settingsForm, setSettingsForm] = useState({ memory_window: 20, temperature: 0.2, active_provider_id: "" });
  const [targetForm, setTargetForm] = useState({ label: "", target: "", target_type: "domain", scope_notes: "", allow_active_scan: true });
  const [evidence, setEvidence] = useState<Record<string, string>>({});
  const [providerBusy, setProviderBusy] = useState("");
  const streamRef = useRef<HTMLDivElement | null>(null);

  const refreshStatus = () => getJson("/api/v1/cyber/status").then(setStatus);
  const refreshConvos = () => getJson("/api/v1/cyber/conversations").then(d => setConvos(d.conversations || []));
  const refreshTasks = () => getJson("/api/v1/cyber/tasks").then(d => setTasks(d.tasks || []));
  const refreshReports = () => getJson("/api/v1/cyber/reports").then(d => setReports(d.reports || []));
  const refreshExecutions = () => getJson("/api/v1/cyber/executions").then(d => setExecutions(d.executions || []));
  const refreshProviders = async () => {
    const [providers, settings] = await Promise.all([getJson("/api/v1/cyber/providers"), getJson("/api/v1/cyber/settings")]);
    setProvidersData(providers);
    setSettingsData(settings);
    setSettingsForm({
      memory_window: settings.settings?.memory_window ?? 20,
      temperature: settings.settings?.temperature ?? 0.2,
      active_provider_id: settings.settings?.active_provider_id || "",
    });
  };
  const refreshTargets = () => getJson("/api/v1/cyber/targets").then(setTargetsData);
  const refreshFindings = (statusFilter = findingFilter) =>
    getJson("/api/v1/cyber/findings" + (statusFilter ? "?status=" + statusFilter : "")).then(d => {
      setFindingsData(d);
      setSelectedFinding((current: any) => current ? (d.findings || []).find((f: any) => f.id === current.id) || null : null);
    });
  const refreshPlaybooks = () => getJson("/api/v1/cyber/playbooks").then(setPlaybooksData);
  const refreshInterop = () => getJson("/api/v1/cyber/interop").then(setInteropData);

  useEffect(() => {
    let cancelled = false;
    async function load() {
      setLoading(true);
      const jobs = [
        refreshStatus(),
        refreshConvos(),
        refreshTasks(),
        refreshReports(),
        refreshExecutions(),
        getJson("/api/v1/cyber/tools").then(setToolsData),
        getJson("/api/v1/cyber/labs").then(setLabsData),
        refreshProviders(),
        refreshTargets(),
        refreshFindings(""),
        refreshPlaybooks(),
        refreshInterop(),
      ];
      const results = await Promise.allSettled(jobs);
      if (cancelled) return;
      const failed = results.find(result => result.status === "rejected");
      if (failed && failed.status === "rejected") setError(failed.reason instanceof Error ? failed.reason.message : "Some CYBER data could not be loaded.");
      setLoading(false);
    }
    void load();
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    if (streamRef.current) streamRef.current.scrollTop = streamRef.current.scrollHeight;
  }, [messages, busy]);

  async function loadConversation(ident: string) {
    setError("");
    try {
      const detail = await getJson("/api/v1/cyber/conversations/" + ident);
      setActiveConv(ident);
      setMessages(detail.messages || []);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Conversation could not be loaded.");
    }
  }

  function newConversation() {
    setActiveConv("");
    setMessages([]);
    setError("");
    setInput("");
  }

  async function deleteConversation() {
    if (!activeConv || !window.confirm("Delete this investigation and its messages?")) return;
    try {
      await delJson("/api/v1/cyber/conversations/" + activeConv);
      setActiveConv("");
      setMessages([]);
      await Promise.allSettled([refreshConvos(), refreshTasks(), refreshReports(), refreshStatus()]);
      setNotice("Investigation deleted.");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Conversation could not be deleted.");
    }
  }

  async function sendMessage(textOverride?: string) {
    const text = (textOverride ?? input).trim();
    if (!text || busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    if (textOverride === undefined) setInput("");
    setMessages(prev => [...prev, { id: "local-" + Date.now(), role: "user", content: text, created: new Date().toISOString(), meta: {} }]);
    try {
      const result = await postJson("/api/v1/cyber/chat", { message: text, conversation_id: activeConv || null, playbook_id: selectedPlaybook || null });
      const detail = await getJson("/api/v1/cyber/conversations/" + result.conversation_id);
      setActiveConv(result.conversation_id);
      setMessages(detail.messages || []);
      await Promise.allSettled([refreshStatus(), refreshConvos(), refreshTasks(), refreshReports(), refreshExecutions(), refreshFindings()]);
      if (result.task_id) {
        try { setSelectedTask(await getJson("/api/v1/cyber/tasks/" + result.task_id)); } catch { /* list refresh already happened */ }
      }
      if (result.report_id) {
        try { setSelectedReport((await getJson("/api/v1/cyber/reports/" + result.report_id)).report); } catch { /* optional */ }
      }
    } catch (e) {
      setMessages(prev => prev.filter(message => !String(message.id).startsWith("local-")));
      if (textOverride === undefined) setInput(text);
      setError(e instanceof Error ? e.message : "The command could not be completed.");
    } finally {
      setBusy(false);
    }
  }

  async function openTask(ident: string) {
    setError("");
    try {
      const detail = await getJson("/api/v1/cyber/tasks/" + ident);
      setSelectedTask(detail);
      setTab("tasks");
    } catch (e) { setError(e instanceof Error ? e.message : "Task could not be loaded."); }
  }

  async function openReport(ident: string) {
    setError("");
    try {
      const detail = await getJson("/api/v1/cyber/reports/" + ident);
      setSelectedReport(detail.report);
      setTab("reports");
    } catch (e) { setError(e instanceof Error ? e.message : "Report could not be loaded."); }
  }

  async function copyText(text: string, label: string) {
    try { await navigator.clipboard.writeText(text); setNotice(label + " copied to clipboard."); }
    catch { setError("Clipboard access was blocked by the browser."); }
  }

  function downloadReport(report: any) {
    const blob = new Blob([report.body || ""], { type: "text/markdown" });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement("a");
    anchor.href = url;
    anchor.download = (report.title || "omonux-cyber-report").replace(/[^a-z0-9_-]+/gi, "-").toLowerCase() + ".md";
    anchor.click();
    URL.revokeObjectURL(url);
    setNotice("Report downloaded.");
  }

  async function downloadExport(ident: string, fmt: "markdown" | "json" | "sarif" | "skill") {
    setError("");
    try {
      const envelope = await getJson("/api/v1/cyber/reports/" + ident + "/export?format=" + fmt);
      const blob = new Blob([envelope.content || ""], { type: envelope.content_type || "text/plain" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = envelope.filename || "omonux-cyber-report.txt";
      anchor.click();
      URL.revokeObjectURL(url);
      setNotice("Report exported as " + fmt.toUpperCase() + ".");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Report export failed.");
    }
  }

  async function triageFinding(ident: string, status: string) {
    setError("");
    setFindingBusy(ident + status);
    try {
      const result = await patchJson("/api/v1/cyber/findings/" + ident, { status, note: findingNote });
      setSelectedFinding(result.finding);
      await Promise.allSettled([refreshFindings(), refreshStatus()]);
      setNotice("Finding marked " + status.replace(/_/g, " ") + ".");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Finding could not be updated.");
    } finally {
      setFindingBusy("");
    }
  }

  async function saveProvider(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setNotice("");
    setProviderBusy("create");
    try {
      await postJson("/api/v1/cyber/providers", {
        ...providerForm,
        timeout_seconds: Number(providerForm.timeout_seconds),
        max_retries: Number(providerForm.max_retries),
      });
      setProviderForm({ name: "", base_url: "", model: "", api_key: "", timeout_seconds: 45, max_retries: 2, activate: true });
      await Promise.allSettled([refreshProviders(), refreshStatus()]);
      setNotice("Provider saved. The API key is encrypted at rest and is never shown again.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Provider could not be saved.");
    } finally { setProviderBusy(""); }
  }

  async function providerAction(ident: string, action: "activate" | "test" | "delete") {
    setError("");
    setNotice("");
    setProviderBusy(ident + action);
    try {
      if (action === "activate") await postJson("/api/v1/cyber/providers/" + ident + "/activate", {});
      if (action === "test") {
        const result = await postJson("/api/v1/cyber/providers/" + ident + "/test", {});
        setNotice("Connection test passed: " + (result.reply || "provider responded"));
      }
      if (action === "delete") {
        if (!window.confirm("Delete this saved provider? Its encrypted key will also be removed.")) { setProviderBusy(""); return; }
        await delJson("/api/v1/cyber/providers/" + ident);
      }
      await Promise.allSettled([refreshProviders(), refreshStatus()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Provider action failed.");
    } finally { setProviderBusy(""); }
  }

  async function saveSettings(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    try {
      await putJson("/api/v1/cyber/settings", {
        active_provider_id: settingsForm.active_provider_id || "",
        memory_window: Number(settingsForm.memory_window),
        temperature: Number(settingsForm.temperature),
      });
      await Promise.allSettled([refreshProviders(), refreshStatus()]);
      setNotice("CYBER settings saved.");
    } catch (err) { setError(err instanceof Error ? err.message : "Settings could not be saved."); }
  }

  async function addTarget(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    try {
      await postJson("/api/v1/cyber/targets", targetForm);
      setTargetForm({ label: "", target: "", target_type: "domain", scope_notes: "", allow_active_scan: true });
      await Promise.allSettled([refreshTargets(), refreshStatus()]);
      setNotice("Target registered as unverified. Record authorization evidence before any active use.");
    } catch (err) { setError(err instanceof Error ? err.message : "Target could not be registered."); }
  }

  async function authorizeTarget(ident: string) {
    const text = (evidence[ident] || "").trim();
    if (!text) { setError("Authorization evidence is required before a target can be authorized."); return; }
    setError("");
    try {
      await postJson("/api/v1/cyber/targets/" + ident + "/authorize", { evidence: text, expires: "" });
      setEvidence(prev => ({ ...prev, [ident]: "" }));
      await Promise.allSettled([refreshTargets(), refreshStatus()]);
      setNotice("Target authorized with recorded evidence.");
    } catch (err) { setError(err instanceof Error ? err.message : "Target could not be authorized."); }
  }

  async function revokeTarget(ident: string) {
    setError("");
    try {
      await postJson("/api/v1/cyber/targets/" + ident + "/revoke", { reason: "Revoked by owner from CYBER workspace" });
      await Promise.allSettled([refreshTargets(), refreshStatus()]);
      setNotice("Target authorization revoked.");
    } catch (err) { setError(err instanceof Error ? err.message : "Target could not be revoked."); }
  }

  async function removeTarget(ident: string) {
    if (!window.confirm("Delete this target record?")) return;
    setError("");
    try {
      await delJson("/api/v1/cyber/targets/" + ident);
      await Promise.allSettled([refreshTargets(), refreshStatus()]);
      setNotice("Target deleted.");
    } catch (err) { setError(err instanceof Error ? err.message : "Target could not be deleted."); }
  }

  const providerConfigured = Boolean(status?.provider?.configured);
  const activeProvider = status?.provider?.active;
  const scope = targetsData?.scope || status?.targets || {};
  const toolList = toolsData?.tools || [];
  const labList = labsData?.labs || [];
  const targetList = targetsData?.targets || [];
  const providerList = providersData?.providers || [];
  const activeConversation = convos.find(item => item.id === activeConv);

  return (
    <div className="ocyber">
      <section className="ocyber-hero">
        <div className="ocyber-hero-brand">
          <div className="ocyber-mark"><ShieldCheck size={26} /></div>
          <div>
            <span>OMONUX SECURITY DEPARTMENT</span>
            <h1>OMONUX CYBER</h1>
            <p>Defensive intelligence · source review · configuration analysis · controlled lab research</p>
          </div>
        </div>
        <div className="ocyber-hero-meta">
          <span className={providerConfigured ? "ocyber-pill ok" : "ocyber-pill warn"}>
            <i /> {providerConfigured ? "AI provider ready" : "Deterministic mode"}
          </span>
          <span className="ocyber-pill">DEFENSIVE ANALYSIS ONLY</span>
        </div>
      </section>

      <div className="ocyber-kpis">
        <div className="ocyber-kpi"><Cpu size={17} /><div><small>ACTIVE MODEL</small><b>{activeProvider?.model || (providerConfigured ? "Configured" : "Local analysis")}</b><span>{activeProvider?.name || "Add a provider in AI Providers"}</span></div></div>
        <div className="ocyber-kpi"><Activity size={17} /><div><small>TASKS RUN</small><b>{status?.counts?.tasks ?? 0}</b><span>Persistent execution history</span></div></div>
        <div className="ocyber-kpi"><FileText size={17} /><div><small>REPORTS</small><b>{status?.counts?.reports ?? 0}</b><span>Saved security findings</span></div></div>
        <div className="ocyber-kpi"><Wrench size={17} /><div><small>TOOLS READY</small><b>{status?.tools?.available ?? 0}<em>/{status?.tools?.total ?? 0}</em></b><span>Reused CyberLab registry</span></div></div>
        <div className="ocyber-kpi"><ShieldAlert size={17} /><div><small>OPEN FINDINGS</small><b>{status?.findings?.open ?? 0}<em>/{status?.findings?.total ?? 0}</em></b><span>Lifecycle · {(status?.playbooks ?? 0)} playbooks</span></div></div>
      </div>

      <nav className="ocyber-tabs" aria-label="OMONUX CYBER sections">
        {TABS.map(item => {
          const Icon = item.icon;
          return <button key={item.id} type="button" className={tab === item.id ? "ocyber-tab active" : "ocyber-tab"} onClick={() => setTab(item.id)}><Icon size={15} />{item.label}</button>;
        })}
        <button type="button" className="ocyber-tab ocyber-refresh" onClick={() => { setLoading(true); void Promise.allSettled([refreshStatus(), refreshConvos(), refreshTasks(), refreshReports(), refreshExecutions(), getJson("/api/v1/cyber/tools").then(setToolsData), refreshProviders(), refreshTargets(), refreshFindings(), refreshPlaybooks(), refreshInterop()]).finally(() => setLoading(false)); }} title="Refresh CYBER data"><RefreshCw size={15} className={loading ? "ocyber-spin" : ""} /> Refresh</button>
      </nav>

      {error && <div className="ocyber-banner error" role="alert"><AlertTriangle size={16} />{error}<button type="button" onClick={() => setError("")} aria-label="Dismiss error">×</button></div>}
      {notice && <div className="ocyber-banner ok" role="status"><CheckCircle2 size={16} />{notice}<button type="button" onClick={() => setNotice("")} aria-label="Dismiss notice">×</button></div>}

      {tab === "command" && <div className="ocyber-command-layout">
        <aside className="ocyber-convos">
          <div className="ocyber-convos-head"><span>INVESTIGATIONS</span><button type="button" onClick={newConversation}><Plus size={14} /> New</button></div>
          {convos.length === 0 && <p className="ocyber-empty-small">No investigations yet. Describe a security task to create one.</p>}
          {convos.map(item => <button key={item.id} type="button" className={activeConv === item.id ? "ocyber-convo active" : "ocyber-convo"} onClick={() => void loadConversation(item.id)}>
            <MessageSquare size={15} />
            <span><b>{item.title}</b><small>{item.message_count} message(s) · {fmtTime(item.updated)}</small></span>
          </button>)}
          <div className="ocyber-convos-foot"><Lock size={13} /> Session memory is stored only in your workspace database.</div>
        </aside>

        <section className="ocyber-chat">
          <div className="ocyber-chat-head">
            <div>
              <span className="ocyber-eyebrow">NATURAL-LANGUAGE SECURITY COMMAND</span>
              <h2>{activeConversation?.title || "New investigation"}</h2>
            </div>
            {activeConv && <button type="button" className="ocyber-ghost danger" onClick={() => void deleteConversation()} title="Delete investigation"><Trash2 size={15} /> Delete</button>}
          </div>

          <div className="ocyber-stream" ref={streamRef}>
            {messages.length === 0 && <div className="ocyber-welcome">
              <div className="ocyber-terminal-line"><span>$</span> omonux-cyber --defensive</div>
              <h3>Describe a cybersecurity task in plain language.</h3>
              <p>OMONUX CYBER detects the intent, builds a task plan, runs safe local analysis, explains the result and saves a report. Paste code, configuration, dependency manifests or log excerpts directly into the command box.</p>
              <div className="ocyber-welcome-grid">
                {(status?.capabilities || []).slice(0, 6).map((cap: string) => <span key={cap}><CheckCircle2 size={13} />{cap}</span>)}
              </div>
              <p className="ocyber-safety-note"><Lock size={13} /> No external targets are scanned or modified from this chat. Active scanning is not exposed here.</p>
            </div>}

            {messages.map(message => <article key={message.id} className={"ocyber-msg " + message.role}>
              <div className="ocyber-avatar">{message.role === "user" ? "O" : <ShieldCheck size={15} />}</div>
              <div className="ocyber-msg-body">
                <div className="ocyber-msg-meta">
                  <b>{message.role === "user" ? "OWNER" : "OMONUX CYBER"}</b>
                  <span>{fmtTime(message.created)}</span>
                  {message.meta?.intent && <em>{String(message.meta.intent).replace(/_/g, " ")}</em>}
                  {message.meta?.severity && message.meta.severity !== "info" && <i className={sevClass(message.meta.severity)}>{message.meta.severity}</i>}
                  {message.meta?.provider_used && <small>{message.meta.provider_used}</small>}
                </div>
                <pre className="ocyber-msg-text">{message.content}</pre>
                {(message.meta?.report_id || message.meta?.task_id) && <div className="ocyber-msg-actions">
                  {message.meta?.report_id && <button type="button" className="ocyber-link" onClick={() => void openReport(message.meta.report_id)}><FileText size={13} /> Open report</button>}
                  {message.meta?.task_id && <button type="button" className="ocyber-link" onClick={() => void openTask(message.meta.task_id)}><Activity size={13} /> View task</button>}
                </div>}
              </div>
            </article>)}

            {busy && <div className="ocyber-msg assistant"><div className="ocyber-avatar"><ShieldCheck size={15} /></div><div className="ocyber-msg-body"><div className="ocyber-msg-meta"><b>OMONUX CYBER</b><span>analysing…</span></div><div className="ocyber-typing"><i /><i /><i /></div></div></div>}
          </div>

          <div className="ocyber-compose">
            <textarea
              rows={4}
              value={input}
              onChange={event => setInput(event.target.value)}
              onKeyDown={event => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  void sendMessage();
                }
              }}
              placeholder="Describe the cybersecurity task… e.g. 'Review this Flask login endpoint for security issues' and paste the code. Shift+Enter for a new line."
              aria-label="Natural-language cybersecurity command"
            />
            <div className="ocyber-compose-bar">
              <span><Lock size={13} /> Local defensive analysis · no external target execution</span>
              <button type="button" className="ocyber-send" disabled={!input.trim() || busy} onClick={() => void sendMessage()}>
                {busy ? <LoaderCircle size={16} className="ocyber-spin" /> : <Send size={16} />} Analyze
              </button>
            </div>
            <div className="ocyber-playbook-pick">
              <label htmlFor="ocyber-playbook-select"><BookOpen size={13} /> Playbook</label>
              <select id="ocyber-playbook-select" value={selectedPlaybook} onChange={event => setSelectedPlaybook(event.target.value)}>
                <option value="">Auto-detect intent</option>
                {(playbooksData?.playbooks || []).filter((playbook: any) => playbook.id !== "general-guidance").map((playbook: any) => (
                  <option key={playbook.id} value={playbook.id}>{playbook.title}</option>
                ))}
              </select>
            </div>
            <div className="ocyber-suggestions">
              {QUICK_PROMPTS.map(item => <button key={item.label} type="button" onClick={() => { setInput(item.prompt); }}>{item.label}</button>)}
            </div>
          </div>
        </section>
      </div>}

      {tab === "tasks" && <div className="ocyber-two-col">
        <div className="ocyber-list">
          <div className="ocyber-list-head"><span>TASK EXECUTION HISTORY</span><small>{tasks.length} task(s)</small></div>
          {tasks.length === 0 && <p className="ocyber-empty-small">No tasks yet. Run a command to create the first one.</p>}
          {tasks.map(task => <button key={task.id} type="button" className={selectedTask?.task?.id === task.id ? "ocyber-list-item active" : "ocyber-list-item"} onClick={() => void openTask(task.id)}>
            <div><b>{task.title}</b><small>{String(task.intent).replace(/_/g, " ")} · {fmtTime(task.created)}</small></div>
            <span className={sevClass(task.severity)}>{task.severity}</span>
          </button>)}
        </div>
        <div className="ocyber-detail">
          {!selectedTask && <div className="ocyber-empty"><Activity size={26} /><b>Select a task</b><span>Review its plan, steps, findings and linked report.</span></div>}
          {selectedTask && <div className="ocyber-detail-inner">
            <div className="ocyber-detail-head">
              <div><span className="ocyber-eyebrow">{String(selectedTask.task.intent).replace(/_/g, " ").toUpperCase()}</span><h3>{selectedTask.task.title}</h3></div>
              <div className="ocyber-chip-row"><span className={sevClass(selectedTask.task.severity)}>{selectedTask.task.severity}</span><span className="ocyber-chip">{selectedTask.task.status}</span><span className="ocyber-chip">{selectedTask.task.provider}</span></div>
            </div>
            <div className="ocyber-kv"><span>Task ID</span><code>{selectedTask.task.id}</code></div>
            <div className="ocyber-kv"><span>Created</span><span>{fmtTime(selectedTask.task.created)}</span></div>
            <h4>Objective</h4>
            <pre className="ocyber-pre">{selectedTask.task.objective}</pre>
            <h4>Plan</h4>
            <p className="ocyber-text">{selectedTask.task.plan?.approach || selectedTask.task.plan?.summary || "—"}</p>
            {Array.isArray(selectedTask.task.plan?.steps) && selectedTask.task.plan.steps.length > 0 && <ol className="ocyber-steps">
              {selectedTask.task.plan.steps.map((step: any, index: number) => <li key={index}><b>{step.title}</b><small>{step.tool || "analysis"} · {step.detail || "executed locally"}</small></li>)}
            </ol>}
            <h4>Findings ({selectedTask.task.result?.findings?.length || 0})</h4>
            {(!selectedTask.task.result?.findings || selectedTask.task.result.findings.length === 0) && <p className="ocyber-text">No findings were produced by the executed checks.</p>}
            <div className="ocyber-findings">
              {(selectedTask.task.result?.findings || []).map((finding: any, index: number) => <article key={index} className="ocyber-finding">
                <div className="ocyber-finding-head"><span className={sevClass(finding.severity)}>{finding.severity}</span><b>{finding.title}</b><small>{finding.location}</small></div>
                <p>{finding.explanation}</p>
                {finding.evidence && <pre className="ocyber-pre tiny">{finding.evidence}</pre>}
                <p className="ocyber-remediation"><b>Fix:</b> {finding.remediation}</p>
              </article>)}
            </div>
            {selectedTask.report && <button type="button" className="ocyber-primary" onClick={() => void openReport(selectedTask.report.id)}><FileText size={15} /> Open report</button>}
          </div>}
        </div>
      </div>}

      {tab === "reports" && <div className="ocyber-two-col">
        <div className="ocyber-list">
          <div className="ocyber-list-head"><span>SECURITY REPORTS</span><small>{reports.length} report(s)</small></div>
          {reports.length === 0 && <p className="ocyber-empty-small">No reports yet. Run an analysis task to generate one.</p>}
          {reports.map(report => <button key={report.id} type="button" className={selectedReport?.id === report.id ? "ocyber-list-item active" : "ocyber-list-item"} onClick={() => void openReport(report.id)}>
            <div><b>{report.title}</b><small>{fmtTime(report.created)} · {report.kind}</small></div>
            <span className={sevClass(report.severity)}>{report.severity}</span>
          </button>)}
        </div>
        <div className="ocyber-detail">
          {!selectedReport && <div className="ocyber-empty"><FileText size={26} /><b>Select a report</b><span>View, copy or download the saved findings and remediation guidance.</span></div>}
          {selectedReport && <div className="ocyber-detail-inner">
            <div className="ocyber-detail-head">
              <div><span className="ocyber-eyebrow">OMONUX CYBER REPORT · {fmtTime(selectedReport.created)}</span><h3>{selectedReport.title}</h3></div>
              <div className="ocyber-report-actions">
                <button type="button" className="ocyber-ghost" onClick={() => void copyText(selectedReport.body || "", "Report")}><Copy size={14} /> Copy</button>
                <button type="button" className="ocyber-ghost" onClick={() => void downloadExport(selectedReport.id, "markdown")}><Download size={14} /> MD</button>
                <button type="button" className="ocyber-ghost" onClick={() => void downloadExport(selectedReport.id, "json")}><Download size={14} /> JSON</button>
                <button type="button" className="ocyber-ghost" onClick={() => void downloadExport(selectedReport.id, "sarif")}><Download size={14} /> SARIF</button>
                <button type="button" className="ocyber-ghost" onClick={() => void downloadExport(selectedReport.id, "skill")}><Download size={14} /> Skill</button>
              </div>
            </div>
            <div className="ocyber-chip-row"><span className={sevClass(selectedReport.severity)}>{selectedReport.severity}</span><span className="ocyber-chip">{selectedReport.kind}</span><span className="ocyber-chip">{selectedReport.findings?.length || 0} findings</span></div>
            <pre className="ocyber-report-body">{selectedReport.body}</pre>
          </div>}
        </div>
      </div>}

      {tab === "findings" && <div className="ocyber-two-col">
        <div className="ocyber-list">
          <div className="ocyber-list-head"><span>FINDING LIFECYCLE</span><small>{findingsData?.summary?.open ?? 0} open · {findingsData?.summary?.total ?? 0} total</small></div>
          <div className="ocyber-filter-row">
            <select value={findingFilter} onChange={event => { const value = event.target.value; setFindingFilter(value); void refreshFindings(value); }}>
              <option value="">All statuses</option>
              {["new", "triaged", "accepted", "false_positive", "risk_accepted", "fixed"].map(status => <option key={status} value={status}>{status.replace(/_/g, " ")}</option>)}
            </select>
          </div>
          {(findingsData?.findings || []).length === 0 && <p className="ocyber-empty-small">No findings recorded yet. Run an analysis task to populate the lifecycle register.</p>}
          {(findingsData?.findings || []).map((finding: any) => <button key={finding.id} type="button" className={selectedFinding?.id === finding.id ? "ocyber-list-item active" : "ocyber-list-item"} onClick={() => { setSelectedFinding(finding); setFindingNote(finding.triage_note || ""); }}>
            <div><b>{finding.title}</b><small>{finding.location || "unspecified"} · {finding.status.replace(/_/g, " ")} · seen {finding.occurrences}x</small></div>
            <span className={sevClass(finding.severity)}>{finding.severity}</span>
          </button>)}
        </div>
        <div className="ocyber-detail">
          {!selectedFinding && <div className="ocyber-empty"><ShieldAlert size={26} /><b>Select a finding</b><span>Review evidence, remediation and update its triage status across reports.</span></div>}
          {selectedFinding && <div className="ocyber-detail-inner">
            <div className="ocyber-detail-head">
              <div><span className="ocyber-eyebrow">TRACKED FINDING · {selectedFinding.source_intent || "analysis"}</span><h3>{selectedFinding.title}</h3></div>
              <div className="ocyber-chip-row"><span className={sevClass(selectedFinding.severity)}>{selectedFinding.severity}</span><span className="ocyber-chip">{selectedFinding.status}</span><span className="ocyber-chip">seen {selectedFinding.occurrences}x</span></div>
            </div>
            <div className="ocyber-kv"><span>Fingerprint</span><code>{selectedFinding.fingerprint}</code></div>
            <div className="ocyber-kv"><span>Location</span><span>{selectedFinding.location || "unspecified"} · confidence {selectedFinding.confidence}</span></div>
            <div className="ocyber-kv"><span>First seen</span><span>{fmtTime(selectedFinding.first_seen)} · last report {shortId(selectedFinding.last_report_id)}</span></div>
            <h4>Evidence</h4>
            <pre className="ocyber-pre tiny">{selectedFinding.evidence || "(no evidence captured)"}</pre>
            <h4>Explanation</h4>
            <p className="ocyber-text">{selectedFinding.explanation}</p>
            <h4>Remediation</h4>
            <p className="ocyber-text ocyber-remediation"><b>Fix:</b> {selectedFinding.remediation}</p>
            <h4>Triage note</h4>
            <textarea className="ocyber-triage-note" rows={3} value={findingNote} onChange={event => setFindingNote(event.target.value)} placeholder="Document why this finding is accepted, fixed or a false positive…" />
            <div className="ocyber-triage-actions">
              {(["triaged", "accepted", "false_positive", "risk_accepted", "fixed"] as const).map(status =>
                <button key={status} type="button" className="ocyber-ghost" disabled={findingBusy !== "" || selectedFinding.status === status} onClick={() => void triageFinding(selectedFinding.id, status)}>
                  {findingBusy === selectedFinding.id + status ? <LoaderCircle size={14} className="ocyber-spin" /> : <CheckCircle2 size={14} />} {status.replace(/_/g, " ")}
                </button>
              )}
              <button type="button" className="ocyber-ghost" disabled={findingBusy !== "" || selectedFinding.status === "new"} onClick={() => void triageFinding(selectedFinding.id, "new")}><RefreshCw size={14} /> reopen</button>
            </div>
            {selectedFinding.last_report_id && <button type="button" className="ocyber-primary" onClick={() => void openReport(selectedFinding.last_report_id)}><FileText size={15} /> Open linked report</button>}
          </div>}
        </div>
      </div>}

      {tab === "playbooks" && <div className="ocyber-section">
        <div className="ocyber-section-head">
          <div><span className="ocyber-eyebrow">DETERMINISTIC MULTI-AGENT PLAYBOOKS</span><h3>Specialist agents, coverage and external component evaluation</h3><p>{playbooksData?.execution_model || "Deterministic local specialist stages with persisted agent transcripts."} {playbooksData?.safety || "No shell, network, active scanning or exploitation capability."}</p></div>
          <div className="ocyber-chip-row"><span className="ocyber-chip">{playbooksData?.playbooks?.length || 0} playbooks</span><span className="ocyber-chip">{playbooksData?.agents?.length || 0} agents</span><span className="ocyber-chip ok">local only</span></div>
        </div>
        <div className="ocyber-tool-grid">
          {(playbooksData?.playbooks || []).map((playbook: any) => <article key={playbook.id} className="ocyber-tool-card">
            <div className="ocyber-tool-head">
              <div><span>{String(playbook.intent).replace(/_/g, " ")}</span><h4>{playbook.title}</h4></div>
              <span className="ocyber-chip">{playbook.stages.length} stages</span>
            </div>
            <code className="ocyber-slug">{playbook.id}</code>
            <p>{playbook.description}</p>
            <div className="ocyber-tool-flags">
              {(playbook.agent_names || []).map((agent: string) => <span key={agent}>{agent}</span>)}
            </div>
            <ol className="ocyber-playbook-steps">
              {(playbook.stages || []).map((stage: any, index: number) => <li key={index}><b>{stage.action}</b><small>{stage.agent} · {stage.tool}</small></li>)}
            </ol>
            <button type="button" className="ocyber-ghost" onClick={() => { setSelectedPlaybook(playbook.id); setTab("command"); setNotice("Playbook selected: " + playbook.title); }}><BookOpen size={14} /> Use this playbook</button>
          </article>)}
        </div>
        <div className="ocyber-section-head">
          <div><span className="ocyber-eyebrow">CYBERNEUROVA / STRIX / ATEX REUSE EVALUATION</span><h3>Verified components and non-invasive interoperability</h3><p>{interopData?.reuse_evaluation?.boundary || "No external process is executed and no credential directory is read."}</p></div>
          <div className="ocyber-chip-row">
            <span className="ocyber-chip">{interopData?.local_environment?.cyberneurova_cli_present ? "CyberNeurova present" : "CyberNeurova not detected"}</span>
            <span className="ocyber-chip">{interopData?.local_environment?.strix_present ? "Strix present" : "Strix not detected"}</span>
            <span className="ocyber-chip ok">no external execution</span>
          </div>
        </div>
        <div className="ocyber-tool-grid">
          {(interopData?.reuse_evaluation?.evaluated || []).map((item: any) => <article key={item.component} className="ocyber-tool-card">
            <div className="ocyber-tool-head"><div><span>{item.reuse_decision.replace(/_/g, " ")}</span><h4>{item.component}</h4></div><span className="ocyber-chip">{item.license}</span></div>
            <p>{item.observed_distribution || item.security_scanner_findings}</p>
            <div className="ocyber-interop-list"><b>Adopted</b><ul>{(item.what_was_adopted || []).map((line: string) => <li key={line}>{line}</li>)}</ul></div>
            <div className="ocyber-interop-list"><b>Not reused</b><ul>{(item.what_was_not_reused || []).map((line: string) => <li key={line}>{line}</li>)}</ul></div>
            <small>{(item.risk_notes || []).join(" ")}</small>
          </article>)}
        </div>
        <div className="ocyber-safety-panel">
          <Network size={20} />
          <div><span className="ocyber-eyebrow">AGENT EXCHANGE + OFFLINE CLI</span><h3>Portable exports for external coding agents</h3>
            <ul>
              <li>Saved reports export as Markdown, JSON, SARIF 2.1.0 and portable SKILL.md documents.</li>
              <li>Offline CLI entrypoint: <code>python -m app.cyber_cli analyze code_review FILE --format sarif --fail-on high</code></li>
              <li>Declarative manifest: {(interopData?.tool_manifest?.tools || []).map((tool: any) => tool.name).join(", ") || "analyze, playbooks, rules"} — wrap at your discretion; OMONUX CYBER never launches external agents.</li>
            </ul></div>
        </div>
      </div>}

      {tab === "tools" && <div className="ocyber-section">
        <div className="ocyber-section-head">
          <div><span className="ocyber-eyebrow">REUSED CYBERLAB TOOL REGISTRY</span><h3>Available security tools and capabilities</h3><p>{toolsData?.permission_model || "Deterministic permission gates control tool use."} {toolsData?.execution_note || ""}</p></div>
          <div className="ocyber-chip-row"><span className="ocyber-chip">{toolsData?.total || 0} tools</span><span className="ocyber-chip ok">{toolsData?.available || 0} available</span><span className={toolsData?.kali_bridge_online ? "ocyber-chip ok" : "ocyber-chip warn"}>{toolsData?.kali_bridge_online ? "Kali bridge online" : "Kali bridge offline"}</span></div>
        </div>
        <div className="ocyber-tool-grid">
          {toolList.map((tool: any) => <article key={tool.slug} className="ocyber-tool-card">
            <div className="ocyber-tool-head">
              <div><span>{String(tool.category).replace(/-/g, " ")}</span><h4>{tool.name}</h4></div>
              <span className={tool.availability?.status === "available" ? "ocyber-chip ok" : "ocyber-chip warn"}>{tool.availability?.status || "unknown"}</span>
            </div>
            <code className="ocyber-slug">{tool.slug}</code>
            <p>{tool.description}</p>
            <div className="ocyber-tool-flags">
              <span>executor: {tool.executor}</span>
              {tool.active_probe ? <span className="flag warn">active probe</span> : <span className="flag">passive/local</span>}
              {tool.requires_authorization && <span className="flag warn">authorization required</span>}
              {tool.destructive && <span className="flag danger">destructive</span>}
              {tool.needs_kali && <span className="flag">needs Kali</span>}
            </div>
            <small>{tool.availability?.reason}</small>
          </article>)}
        </div>
      </div>}

      {tab === "labs" && <div className="ocyber-section">
        <div className="ocyber-safety-panel">
          <FlaskConical size={20} />
          <div><span className="ocyber-eyebrow">CONTROLLED SECURITY EDUCATION</span><h3>Authorized lab research only</h3>
            <ul>{(labsData?.safety_policy || []).map((line: string) => <li key={line}>{line}</li>)}</ul></div>
        </div>
        <div className="ocyber-lab-grid">
          {labList.map((lab: any) => <article key={lab.id} className="ocyber-lab-card">
            <div className="ocyber-lab-head"><span>{lab.category}</span><em>{lab.difficulty}</em></div>
            <h4>{lab.title}</h4>
            <p>{lab.objective}</p>
            <div className="ocyber-lab-env"><b>Environment:</b> {lab.environment}</div>
            <ol>{(lab.methodology || []).map((step: string) => <li key={step}>{step}</li>)}</ol>
            <div className="ocyber-lab-lesson"><ShieldCheck size={14} /> <span>{lab.defensive_lesson}</span></div>
          </article>)}
        </div>
      </div>}

      {tab === "providers" && <div className="ocyber-section">
        <div className="ocyber-section-head">
          <div><span className="ocyber-eyebrow">INDEPENDENT MODEL CONFIGURATION</span><h3>AI providers for OMONUX CYBER</h3><p>OpenAI-compatible endpoints. Keys are encrypted with SECRET_ENCRYPTION_KEY and never returned by the API. Without a provider, CYBER runs in deterministic local-analysis mode.</p></div>
          <div className="ocyber-chip-row"><span className={providersData?.configured ? "ocyber-chip ok" : "ocyber-chip warn"}>{providersData?.configured ? "Provider configured" : "No provider configured"}</span><span className={providersData?.encryption_configured ? "ocyber-chip ok" : "ocyber-chip warn"}>{providersData?.encryption_configured ? "Encryption ready" : "SECRET_ENCRYPTION_KEY missing"}</span></div>
        </div>

        <div className="ocyber-provider-grid">
          {providerList.map((provider: any) => <article key={provider.id} className={provider.is_active ? "ocyber-provider-card active" : "ocyber-provider-card"}>
            <div className="ocyber-provider-head">
              <div><span>{provider.source === "environment" ? "ENVIRONMENT FALLBACK" : "SAVED PROVIDER"}</span><h4>{provider.name}</h4></div>
              {provider.is_active && <span className="ocyber-chip ok">active</span>}
            </div>
            <dl>
              <div><dt>Model</dt><dd>{provider.model}</dd></div>
              <div><dt>Base URL</dt><dd>{provider.base_url}</dd></div>
              <div><dt>API key</dt><dd>{provider.has_api_key ? "Stored encrypted" : "Not set"}</dd></div>
              {provider.timeout_seconds && <div><dt>Timeout / retries</dt><dd>{provider.timeout_seconds}s · {provider.max_retries} retries</dd></div>}
            </dl>
            {provider.source !== "environment" && <div className="ocyber-provider-actions">
              {!provider.is_active && <button type="button" className="ocyber-ghost" disabled={providerBusy !== ""} onClick={() => void providerAction(provider.id, "activate")}>Activate</button>}
              <button type="button" className="ocyber-ghost" disabled={providerBusy !== ""} onClick={() => void providerAction(provider.id, "test")}>{providerBusy === provider.id + "test" ? <LoaderCircle size={14} className="ocyber-spin" /> : <Sparkles size={14} />} Test</button>
              <button type="button" className="ocyber-ghost danger" disabled={providerBusy !== ""} onClick={() => void providerAction(provider.id, "delete")}><Trash2 size={14} /> Delete</button>
            </div>}
            {provider.source === "environment" && <p className="ocyber-text small">Configured by CYBER_AI_BASE_URL / CYBER_AI_MODEL. Activate it by selecting it in settings below.</p>}
          </article>)}
          {providerList.length === 0 && <p className="ocyber-empty-small">No providers configured yet. Add an OpenAI-compatible endpoint below.</p>}
        </div>

        <div className="ocyber-settings-grid">
          <form className="ocyber-form" onSubmit={saveProvider}>
            <h4><ServerCog size={16} /> Add provider</h4>
            <div className="ocyber-form-grid">
              <label>Display name<input value={providerForm.name} onChange={e => setProviderForm({ ...providerForm, name: e.target.value })} placeholder="Primary reasoning model" required /></label>
              <label>Model ID<input value={providerForm.model} onChange={e => setProviderForm({ ...providerForm, model: e.target.value })} placeholder="gpt-4.1-mini" required /></label>
              <label className="span2">Base URL<input value={providerForm.base_url} onChange={e => setProviderForm({ ...providerForm, base_url: e.target.value })} placeholder="https://api.openai.com/v1" required /></label>
              <label className="span2">API key (optional for local endpoints)<input type="password" autoComplete="new-password" value={providerForm.api_key} onChange={e => setProviderForm({ ...providerForm, api_key: e.target.value })} placeholder="Stored encrypted · never displayed again" /></label>
              <label>Timeout (seconds)<input type="number" min={5} max={300} value={providerForm.timeout_seconds} onChange={e => setProviderForm({ ...providerForm, timeout_seconds: Number(e.target.value) })} /></label>
              <label>Max retries<input type="number" min={1} max={5} value={providerForm.max_retries} onChange={e => setProviderForm({ ...providerForm, max_retries: Number(e.target.value) })} /></label>
            </div>
            <label className="ocyber-check"><input type="checkbox" checked={providerForm.activate} onChange={e => setProviderForm({ ...providerForm, activate: e.target.checked })} /> Activate immediately</label>
            <button type="submit" className="ocyber-primary" disabled={providerBusy === "create"}>{providerBusy === "create" ? <LoaderCircle size={15} className="ocyber-spin" /> : <Plus size={15} />} Save provider</button>
          </form>

          <form className="ocyber-form" onSubmit={saveSettings}>
            <h4><Settings2 size={16} /> CYBER behaviour settings</h4>
            <label>Active provider
              <select value={settingsForm.active_provider_id} onChange={e => setSettingsForm({ ...settingsForm, active_provider_id: e.target.value })}>
                <option value="">Automatic (saved active / environment fallback)</option>
                {providerList.map((provider: any) => <option key={provider.id} value={provider.id}>{provider.name}{provider.is_active ? " · active" : ""}</option>)}
              </select>
            </label>
            <label>Conversation memory window<input type="number" min={4} max={60} value={settingsForm.memory_window} onChange={e => setSettingsForm({ ...settingsForm, memory_window: Number(e.target.value) })} /></label>
            <label>Response temperature ({Number(settingsForm.temperature).toFixed(2)})<input type="range" min={0} max={1} step={0.05} value={settingsForm.temperature} onChange={e => setSettingsForm({ ...settingsForm, temperature: Number(e.target.value) })} /></label>
            <button type="submit" className="ocyber-primary"><ShieldCheck size={15} /> Save settings</button>
            <p className="ocyber-text small"><KeyRound size={12} /> API keys are encrypted at rest. This screen never displays or returns a saved key.</p>
          </form>
        </div>
      </div>}

      {tab === "targets" && <div className="ocyber-section">
        <div className="ocyber-section-head">
          <div><span className="ocyber-eyebrow">AUTHORIZED SCOPE REGISTER</span><h3>Targets and authorization evidence</h3><p>Reuses the existing CyberLab authorization gate. New targets are unverified and cannot be probed until written authorization evidence is recorded. OMONUX CYBER chat does not run active tools.</p></div>
          <div className="ocyber-chip-row"><span className="ocyber-chip">{scope.total ?? 0} targets</span><span className="ocyber-chip ok">{scope.authorized ?? 0} authorized</span></div>
        </div>

        <form className="ocyber-form inline" onSubmit={addTarget}>
          <h4><Target size={16} /> Register target</h4>
          <div className="ocyber-form-grid">
            <label>Label<input value={targetForm.label} onChange={e => setTargetForm({ ...targetForm, label: e.target.value })} placeholder="Staging API" required /></label>
            <label>Type<select value={targetForm.target_type} onChange={e => setTargetForm({ ...targetForm, target_type: e.target.value })}><option value="domain">Domain</option><option value="host">Host</option><option value="url">URL</option><option value="cidr">CIDR</option><option value="repository">Repository</option></select></label>
            <label>Target<input value={targetForm.target} onChange={e => setTargetForm({ ...targetForm, target: e.target.value })} placeholder="staging.example.com" required /></label>
            <label>Scope notes<input value={targetForm.scope_notes} onChange={e => setTargetForm({ ...targetForm, scope_notes: e.target.value })} placeholder="Engagement reference or limits" /></label>
          </div>
          <label className="ocyber-check"><input type="checkbox" checked={targetForm.allow_active_scan} onChange={e => setTargetForm({ ...targetForm, allow_active_scan: e.target.checked })} /> Allow active scanning after authorization</label>
          <button type="submit" className="ocyber-primary"><Plus size={15} /> Register unverified target</button>
        </form>

        <div className="ocyber-target-list">
          {targetList.length === 0 && <p className="ocyber-empty-small">No targets registered.</p>}
          {targetList.map((target: any) => <article key={target.id} className="ocyber-target-card">
            <div className="ocyber-target-head">
              <div><span>{target.target_type}</span><h4>{target.label}</h4><code>{target.target}</code></div>
              <span className={target.effective_authorization === "authorized" ? "ocyber-chip ok" : "ocyber-chip warn"}>{target.effective_authorization || target.authorization}</span>
            </div>
            {target.scope_notes && <p className="ocyber-text small">{target.scope_notes}</p>}
            {target.authorization_evidence && <p className="ocyber-text small"><b>Evidence:</b> {target.authorization_evidence}</p>}
            <div className="ocyber-target-actions">
              {target.effective_authorization !== "authorized" && <>
                <input value={evidence[target.id] || ""} onChange={e => setEvidence(prev => ({ ...prev, [target.id]: e.target.value }))} placeholder="Written authorization evidence / ticket reference" />
                <button type="button" className="ocyber-primary" onClick={() => void authorizeTarget(target.id)}><ShieldCheck size={14} /> Record authorization</button>
              </>}
              {target.effective_authorization === "authorized" && <button type="button" className="ocyber-ghost danger" onClick={() => void revokeTarget(target.id)}>Revoke authorization</button>}
              <button type="button" className="ocyber-ghost danger" onClick={() => void removeTarget(target.id)}><Trash2 size={14} /> Delete</button>
            </div>
          </article>)}
        </div>
      </div>}

      <div className="ocyber-footer"><ShieldCheck size={14} /> OMONUX CYBER · defensive cybersecurity workspace · independent from trading and billing · local-only playbooks · no external scanning from chat</div>
    </div>
  );
}
