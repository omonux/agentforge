import { FormEvent, useEffect, useRef, useState } from "react";
import { Check, Mic, MicOff, Send, Volume2, VolumeX } from "lucide-react";
import { API, apiFetch } from "./api";

type Turn = { role: "user" | "assistant"; text: string };
type AssistantReply = {
  kind?: "result" | "confirmation";
  action?: string;
  message?: string;
  data?: Record<string, any>;
  detail?: string;
};
type SpeechWindow = Window & { SpeechRecognition?: any; webkitSpeechRecognition?: any };

const GREETING = "Good day, sir. I'm AgentForge, your AI workspace assistant, created to help you build, research, manage tasks, and review your paper-trading workspace. What are we building today?";

function number(value: unknown, digits = 2): string {
  if (value == null || value === "") return "not available";
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(digits) : "not available";
}

function formatReport(reply: AssistantReply, prompt: string): string {
  const lines = [reply.message || "Here is the latest verified workspace information.", `Retrieved: ${new Date().toLocaleString()}`];
  const data = reply.data || {};
  const portfolio = data.portfolio;
  if (portfolio) {
    const analytics = portfolio.analytics || {};
    lines.push("", "All-time paper account snapshot:");
    lines.push(`Engine: ${portfolio.running ? "running" : "stopped"} · Paper mode only`);
    lines.push(`Equity: $${number(portfolio.equity)} · Realized P&L: $${number(portfolio.realized_pnl)} · Open P&L: $${number(portfolio.unrealized_pnl)}`);
    if (analytics.closed_trades != null) lines.push(`Closed trades: ${analytics.closed_trades} · Win rate: ${number(analytics.win_rate_percent, 1)}% · Profit factor: ${number(analytics.profit_factor, 2)}`);
    if (Array.isArray(portfolio.positions) && portfolio.positions.length) {
      lines.push("Open paper positions:");
      for (const position of portfolio.positions.slice(0, 5)) {
        const pnl = position.unrealized_pnl == null ? "mark unavailable" : `${Number(position.unrealized_pnl) >= 0 ? "+" : ""}$${number(position.unrealized_pnl)}`;
        lines.push(`${position.symbol} ${position.side} · ${pnl}`);
      }
    } else {
      lines.push("There are no open paper positions.");
    }
    if (portfolio.notice) lines.push(`Note: ${portfolio.notice}`);
    if (/\b(this week|past week|last week|today|yesterday)\b/i.test(prompt)) lines.push("This report contains all-time totals; a date-filtered weekly/daily report is not available here yet.");
  }
  if (data.running != null && !portfolio) lines.push(`Paper engine: ${data.running ? "running" : "stopped"} · paper mode only.`);
  if (Array.isArray(data.recent_events) && data.recent_events.length) {
    lines.push("", "Recent recorded events:");
    for (const event of data.recent_events.slice(0, 3)) lines.push(`${event.event_type}${event.symbol ? ` · ${event.symbol}` : ""}: ${event.details || "recorded"}`);
  }
  if (Array.isArray(data.actions) && data.actions.length) {
    lines.push("", "Paper-cycle result:");
    for (const action of data.actions.slice(0, 5)) lines.push(typeof action === "string" ? action : JSON.stringify(action));
  }
  if (Array.isArray(data.tasks)) {
    lines.push("", "Saved tasks (" + data.tasks.length + "):");
    for (const task of data.tasks.slice(0, 5)) {
      if (task && typeof task === "object") {
        const title = typeof task.title === "string" && task.title.trim() ? task.title : "Untitled task";
        const status = typeof task.status === "string" && task.status.trim() ? task.status : "status unavailable";
        lines.push("• " + title + " — " + status);
      } else if (typeof task === "string" && task.trim()) {
        lines.push("• " + task);
      }
    }
    if (data.tasks.length > 5) lines.push("…and " + (data.tasks.length - 5) + " more.");
  } else if (Number.isFinite(data.tasks)) {
    lines.push("", "Saved tasks: " + data.tasks + ".");
  }
  if (Array.isArray(data.agents)) {
    const names = data.agents
      .map((agent: unknown) => typeof agent === "string" ? agent : agent && typeof agent === "object" && "name" in agent && typeof agent.name === "string" ? agent.name : "")
      .filter(Boolean);
    lines.push("", names.length ? "Configured agent types: " + names.join(", ") + "." : "No configured agent types were returned.");
  }
  if (data.counts && typeof data.counts === "object") {
    const counts = data.counts as Record<string, unknown>;
    const labels: Array<[string, string]> = [["tasks", "tasks"], ["leads", "leads"], ["support_tickets", "support tickets"], ["content_items", "content drafts"]];
    const summary = labels
      .filter(([key]) => Number.isFinite(counts[key]))
      .map(([key, label]) => String(counts[key]) + " " + label);
    if (summary.length) lines.push("", "Workspace records: " + summary.join(" · ") + ".");
  }  return lines.join("\n");
}

function needsWorkspaceCommand(prompt: string): boolean {
  const q = prompt.toLowerCase().trim();
  // Route operational and research intents to the authenticated Operator API.
  // The conversational /chat endpoint is deliberately read-only and cannot
  // retrieve live sources, create tasks, or inspect workspace records.
  if (/\b(binance|bybit|okx|paper[- ]trading|portfolio|open positions?|closed positions?|exchange testnet|spot testnet|trading performance|trade history|trade log|p\s*&\s*l)\b/.test(q)) return true;
  if (/\b(research|investigate|look into|find sources?|gather evidence|market analysis|threat intelligence|latest news|current price|live research|search the web|look up current|compare (?:the latest|current|recent))\b/.test(q)) return true;
  if (/\b(create|make|turn .{0,40} into|add|assign|save|remember|draft|delete|remove|update|change|stop|pause|halt|start|enable|resume|run|execute|scan|publish|send|confirm|approve|cancel|organize)\b/.test(q)) return true;
  if (/\b(show|check|list|inspect|retrieve|report|review|summari[sz]e)\b.{0,80}\b(workspace status|tasks?|leads?|sales pipeline|support tickets?|content drafts?|workflows?|orchestrations?|admin|integrations|health|overview|paper trading|trading performance|trade history)\b/.test(q)) return true;
  if (/\b(what tasks (?:do i have|are open)|my tasks|task backlog|workspace status|agentforge status|paper trading status|trading status|sales pipeline|support inbox|content studio|workflow status)\b/.test(q)) return true;
  return false;
}

export default function OmonuxVoiceAssistant() {
  const [open, setOpen] = useState(false);
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([]);
  const [busy, setBusy] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [listening, setListening] = useState(false);
  const [muted, setMuted] = useState(false);
  const [voiceLanguage, setVoiceLanguage] = useState(() => typeof navigator !== "undefined" ? navigator.language || "en-US" : "en-US");
  const [availableVoices, setAvailableVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [selectedVoiceURI, setSelectedVoiceURI] = useState("");
  const [voiceMode, setVoiceMode] = useState(false);
  const [error, setError] = useState("");
  const [pendingAction, setPendingAction] = useState<string | null>(null);
  const [lastReply, setLastReply] = useState("");
  const [conversationId, setConversationId] = useState<string | null>(() => {
    try { return typeof window !== "undefined" ? window.localStorage.getItem("agentforge_assistant_conversation") : null; }
    catch { return null; }
  });
  const conversationRef = useRef<HTMLDivElement>(null);
  const recognition = useRef<any>(null);
  const speech = useRef<SpeechSynthesisUtterance | null>(null);
  const voiceModeRef = useRef(false);
  const busyRef = useRef(false);
  const speakingRef = useRef(false);
  const restartTimer = useRef<number | null>(null);
  const microphonePermissionGranted = useRef(false);
  const recognitionStarting = useRef(false);
  const speechSupported = typeof window !== "undefined" && "speechSynthesis" in window;

  useEffect(() => {
    if (conversationRef.current) conversationRef.current.scrollTop = conversationRef.current.scrollHeight;
  }, [turns, busy]);
  useEffect(() => {
    if (!speechSupported) return;
    const refreshVoices = () => setAvailableVoices(window.speechSynthesis.getVoices());
    refreshVoices();
    window.speechSynthesis.addEventListener?.("voiceschanged", refreshVoices);
    return () => window.speechSynthesis.removeEventListener?.("voiceschanged", refreshVoices);
  }, []);
  useEffect(() => {
    try {
      if (conversationId) window.localStorage.setItem("agentforge_assistant_conversation", conversationId);
    } catch { /* Persistent server-side history remains available for this conversation ID. */ }
  }, [conversationId]);
  useEffect(() => () => {
    voiceModeRef.current = false;
    if (restartTimer.current !== null) window.clearTimeout(restartTimer.current);
    recognition.current?.abort();
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  }, []);

  function stopSpeaking() {
    if (speechSupported) window.speechSynthesis.cancel();
    speech.current = null;
    speakingRef.current = false;
    setSpeaking(false);
  }

  function scheduleNextListeningTurn() {
    if (!voiceModeRef.current || busyRef.current || speakingRef.current) return;
    if (restartTimer.current !== null) window.clearTimeout(restartTimer.current);
    restartTimer.current = window.setTimeout(() => {
      restartTimer.current = null;
      if (voiceModeRef.current && !busyRef.current && !speakingRef.current) startRecognition();
    }, 160);
  }

  function speak(text: string) {
    if (!speechSupported) {
      setError("Spoken replies are not supported in this browser. Use the latest Chrome or Edge.");
      voiceModeRef.current = false;
      setVoiceMode(false);
      return;
    }
    if (muted || !text.trim()) {
      scheduleNextListeningTurn();
      return;
    }
    stopSpeaking();
    const normalized = text.replace(/\s+/g, " ").trim();
    const sentences = normalized.match(/[^.!?]+[.!?]?/g) || [normalized];
    const chunks: string[] = [];
    for (const sentence of sentences) {
      let part = "";
      for (const word of sentence.trim().split(/\s+/)) {
        if ((part + " " + word).trim().length > 190 && part) {
          chunks.push(part);
          part = word;
        } else {
          part = (part + " " + word).trim();
        }
      }
      if (part) chunks.push(part);
    }
    let index = 0;
    const speakNext = () => {
      if (index >= chunks.length) {
        speech.current = null;
        speakingRef.current = false;
        setSpeaking(false);
        scheduleNextListeningTurn();
        return;
      }
      const utterance = new SpeechSynthesisUtterance(chunks[index++]);
      utterance.lang = voiceLanguage;
      utterance.rate = 0.96;
      const available = window.speechSynthesis.getVoices();
      const voice = available.find(item => item.voiceURI === selectedVoiceURI)
        || available.find(item => item.lang.toLowerCase() === utterance.lang.toLowerCase())
        || available.find(item => item.lang.toLowerCase().startsWith(utterance.lang.split("-")[0].toLowerCase()))
        || available.find(item => item.lang.toLowerCase().startsWith("en"));
      if (voice) utterance.voice = voice;
      utterance.onstart = () => { speakingRef.current = true; setSpeaking(true); };
      utterance.onend = speakNext;
      utterance.onerror = event => {
        if (event.error !== "canceled" && event.error !== "interrupted") {
          setError("Voice playback failed. Check your device volume and browser sound permissions.");
        }
        speakNext();
      };
      speech.current = utterance;
      window.speechSynthesis.resume();
      window.speechSynthesis.speak(utterance);
    };
    speakingRef.current = true;
    setSpeaking(true);
    speakNext();
  }

  function quickAnswer(prompt: string): string | null {
    const normalized = prompt.toLowerCase().replace(/[’']/g, "").replace(/[^a-z0-9 ]/g, " ").replace(/\s+/g, " ").trim();
    if (/^(hi|hello|hey|good morning|good afternoon|good evening|good day)( sir)?$/.test(normalized)) {
      return "Good day, sir. I'm AgentForge, your AI workspace assistant. What are we building today?";
    }
    if (/^(what can you do|how can you help|what do you help with)$/.test(normalized)) {
      return "I can help manage your AgentForge workspace, plan and track tasks, research ideas, support your projects, and explain your paper-trading results. Paper-trading actions still need your confirmation.";
    }
    return null;
  }

  async function send(value: string, confirmed = false) {
    const prompt = value.trim();
    if (!prompt || busy) return;
    if (!confirmed && pendingAction && /^(yes|yeah|yep|confirm|approve|approved|go ahead|do it)$/i.test(prompt)) {
      setTurns(previous => [...previous, { role: "user", text: prompt }]);
      await send(pendingAction, true);
      return;
    }
    if (!confirmed && pendingAction && /^(no|nope|cancel|stop|don't|do not)$/i.test(prompt)) {
      setPendingAction(null);
      setTurns(previous => [...previous, { role: "user", text: prompt }, { role: "assistant", text: "Cancelled. No change was made." }]);
      speak("Cancelled. No change was made.");
      return;
    }
    setQuestion("");
    setError("");
    stopSpeaking();
    recognition.current?.stop();
    setListening(false);
    if (!confirmed) setTurns(previous => [...previous, { role: "user", text: prompt }]);
    const instantReply = !confirmed ? quickAnswer(prompt) : null;
    if (instantReply) {
      setLastReply(instantReply);
      setTurns(previous => [...previous, { role: "assistant", text: instantReply }]);
      speak(instantReply);
      return;
    }
    busyRef.current = true;
    setBusy(true);
    try {
      let reply: string;
      if (!confirmed && !needsWorkspaceCommand(prompt)) {
        const response = await apiFetch(API + "/api/v1/assistant/chat", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: prompt, conversation_id: conversationId })
        });
        const data = await response.json() as { message?: string; conversation_id?: string; detail?: string };
        if (response.status === 401) throw new Error("Your workspace session expired. Sign in again to continue.");
        if (!response.ok) throw new Error(data.detail || "AgentForge could not answer right now.");
        if (data.conversation_id) setConversationId(data.conversation_id);
        reply = data.message || "I couldn't prepare a reply. Please try again.";
      } else {
        const response = await apiFetch(API + "/api/v1/assistant/command", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: prompt, confirm: confirmed })
        });
        const data = await response.json() as AssistantReply;
        if (response.status === 401) throw new Error("Your workspace session expired. Sign in again to continue.");
        if (!response.ok) throw new Error(data.detail || "The workspace assistant could not complete that request.");
        if (data.kind === "confirmation") {
          setPendingAction(prompt);
          const message = data.message || "Review this action before confirming.";
          setLastReply(message);
          setTurns(previous => [...previous, { role: "assistant", text: message }]);
          speak(message);
          return;
        }
        setPendingAction(null);
        if (/\b(sales|revenue|orders sold|products sold)\b/i.test(prompt) && !data.data) {
          reply = "I can’t verify sales or revenue yet because this assistant has no connected store-order report. Connect a store with order reporting before using sales figures.";
        } else {
          reply = formatReport(data, prompt);
        }
      }
      setLastReply(reply);
      setTurns(previous => [...previous, { role: "assistant", text: reply }]);
      speak(reply);
    } catch (cause) {
      const message = cause instanceof Error ? cause.message : "AgentForge could not answer right now.";
      setError(message);
      setLastReply(message);
      setTurns(previous => [...previous, { role: "assistant", text: message }]);
      speak(message);
    } finally {
      busyRef.current = false;
      setBusy(false);
      if (voiceModeRef.current && !speakingRef.current) scheduleNextListeningTurn();
    }
  }

  async function startRecognition() {
    if (!voiceModeRef.current || busyRef.current || speakingRef.current) return;
    const w = window as SpeechWindow;
    const SpeechRecognition = w.SpeechRecognition || w.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      setError("Voice input is not available in this browser. Try the latest Chrome or Edge, or type your request.");
      voiceModeRef.current = false;
      setVoiceMode(false);
      return;
    }
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      setError("Microphone access requires a secure HTTPS page and a browser that supports microphone permissions. Open the official AgentForge HTTPS address.");
      voiceModeRef.current = false;
      setVoiceMode(false);
      return;
    }

    if (recognitionStarting.current) return;
    recognitionStarting.current = true;
    let stream: MediaStream | undefined;
    try {
      // Ask for microphone permission once per voice session. Re-requesting it
      // after every recognition restart adds unnecessary latency.
      if (!microphonePermissionGranted.current) {
        stream = await navigator.mediaDevices.getUserMedia({ audio: true });
        stream.getTracks().forEach(track => track.stop());
        stream = undefined;
        microphonePermissionGranted.current = true;
      }
      if (!voiceModeRef.current || busyRef.current || speakingRef.current) return;

      const instance = new SpeechRecognition();
      recognition.current = instance;
      instance.lang = voiceLanguage;
      // Keep listening across phrases where supported. Chrome may still end
      // recognition; onend below restarts it without another permission prompt.
      instance.continuous = true;
      instance.interimResults = true;
      instance.maxAlternatives = 1;
      instance.onstart = () => { setError(""); setListening(true); };
      instance.onresult = (event: any) => {
        let transcript = "";
        for (let i = event.resultIndex; i < event.results.length; i++) {
          if (event.results[i].isFinal) {
            const alternative = event.results[i][0];
            const confidence = Number(alternative?.confidence);
            // Ignore low-confidence guesses from silence, room noise, or accidental audio.
            if (Number.isFinite(confidence) && confidence > 0 && confidence < 0.55) continue;
            transcript += alternative?.transcript || "";
          }
        }
        if (!transcript.trim()) return;
        if (/^(stop listening|pause voice|end voice conversation)$/i.test(transcript.trim())) {
          voiceModeRef.current = false;
          setVoiceMode(false);
          recognition.current?.stop();
          setListening(false);
          setTurns(previous => [...previous, { role: "user", text: transcript.trim() }, { role: "assistant", text: "Voice conversation paused." }]);
          setLastReply("Voice conversation paused.");
          return;
        }
        void send(transcript.trim());
      };
      instance.onerror = (event: any) => {
        setListening(false);
        const reason = event.error;
        const messages: Record<string, string> = {
          "not-allowed": "Chrome's speech recognizer denied microphone use. Check the site permission and Windows microphone privacy settings.",
          "service-not-allowed": "Microphone permission was granted, but Chrome's speech-recognition service is blocked or unavailable. Try updating Chrome and checking browser/network restrictions.",
          "audio-capture": "Chrome could not capture audio. Check that the microphone is connected, enabled, and not being used exclusively by another app.",
          "network": "Chrome's speech-recognition service could not connect. Check your internet connection and try again.",
          "no-speech": "I couldn't detect speech. Check the microphone input level and try again."
        };
        if (reason !== "no-speech" && reason !== "aborted") setError(messages[reason] || "Voice recognition stopped unexpectedly. Try again or type your request.");
        if (reason === "not-allowed" || reason === "service-not-allowed" || reason === "audio-capture") {
          voiceModeRef.current = false;
          setVoiceMode(false);
        }
      };
      instance.onend = () => {
        setListening(false);
        if (voiceModeRef.current && !busyRef.current && !speakingRef.current) scheduleNextListeningTurn();
      };
      instance.start();
    } catch (cause) {
      if (stream) stream.getTracks().forEach(track => track.stop());
      const name = cause instanceof DOMException ? cause.name : "";
      const messages: Record<string, string> = {
        "NotAllowedError": "Chrome or Windows denied microphone access. Check Chrome's site permission and Windows Settings > Privacy & security > Microphone.",
        "NotFoundError": "No microphone was found. Connect or enable a microphone, then try again.",
        "NotReadableError": "The microphone is busy or unavailable. Close other apps using it, then try again.",
        "OverconstrainedError": "The selected microphone cannot satisfy the browser audio request. Choose another input device in Chrome.",
        "SecurityError": "The browser blocked microphone access. Confirm AgentForge is open over HTTPS and microphone access is enabled."
      };
      setError(messages[name] || "AgentForge could not open the microphone. Check Chrome and Windows microphone settings, then try again.");
      setListening(false);
      voiceModeRef.current = false;
      setVoiceMode(false);
      microphonePermissionGranted.current = false;
    } finally {
      recognitionStarting.current = false;
    }
  }

  function listen() {
    if (voiceModeRef.current) {
      voiceModeRef.current = false;
      setVoiceMode(false);
      microphonePermissionGranted.current = false;
      if (restartTimer.current !== null) window.clearTimeout(restartTimer.current);
      recognition.current?.stop();
      setListening(false);
      stopSpeaking();
      return;
    }
    setError("");
    stopSpeaking();
    microphonePermissionGranted.current = false;
    voiceModeRef.current = true;
    setVoiceMode(true);
    startRecognition();
  }

  function submit(event: FormEvent) { event.preventDefault(); void send(question); }

  function togglePanel() {
    if (open) {
      voiceModeRef.current = false;
      setVoiceMode(false);
      if (restartTimer.current !== null) window.clearTimeout(restartTimer.current);
      recognition.current?.stop();
      setListening(false);
      stopSpeaking();
    }
    // Opening the panel must be silent. Only speak after the user asks a question
    // or explicitly presses Replay; never introduce the assistant unprompted.
    setOpen(value => !value);
  }

  return <>
    <button type="button" onClick={togglePanel} aria-label={open ? "Close AgentForge voice assistant" : "Open AgentForge voice assistant"} aria-expanded={open}
      style={{ position: "fixed", right: 26, bottom: 98, zIndex: 120, display: "inline-flex", alignItems: "center", gap: 8, padding: "11px 16px", borderRadius: 14, border: "1px solid rgba(215,169,77,.7)", background: "linear-gradient(120deg,#243047,#101827)", color: "#f6ca70", fontWeight: 700, fontSize: 12, cursor: "pointer", boxShadow: "0 12px 35px rgba(0,0,0,.45)" }}>
      {open ? "Close voice" : "🎙 Voice"}
    </button>
    {open && <section aria-label="AgentForge voice assistant" style={{ position: "fixed", right: 26, bottom: 158, zIndex: 119, width: "min(440px,calc(100vw - 28px))", maxHeight: "min(680px,calc(100dvh - 180px))", overflowY: "auto", padding: 20, border: "1px solid rgba(196,155,73,.45)", borderRadius: 18, margin: 0, background: "linear-gradient(120deg,rgba(19,27,48,.98),rgba(9,13,27,.98))", color: "#e5e7eb", boxShadow: "0 24px 90px rgba(0,0,0,.65)" }}>
    <style>{`@keyframes af-orbit{to{transform:rotate(360deg)}} @media(prefers-reduced-motion:reduce){.af-assist-orb{animation:none!important}}`}</style>
    <div style={{ display: "flex", alignItems: "center", gap: 14, marginBottom: 14 }}>
      <div className="af-assist-orb" aria-hidden="true" style={{ width: 54, height: 54, borderRadius: "50%", border: "2px solid #d7a94d", display: "grid", placeItems: "center", color: "#f6ca70", animation: busy || listening || speaking ? "af-orbit 2s linear infinite" : "none", flex: "0 0 auto" }}><Mic size={24}/></div>
      <div style={{ flex: 1 }}><strong style={{ color: "#f6ca70", fontSize: 18 }}>AgentForge · Voice Assistant</strong><div aria-live="polite" style={{ color: "#a9b2c5", fontSize: 13, marginTop: 4 }}>{busy ? "Working on your request…" : listening ? "Listening… speak naturally." : speaking ? "Speaking…" : voiceMode ? "Voice conversation is on · waiting for you to speak." : "Talk or type. Start voice conversation for hands-free back-and-forth."}</div></div>
      <button type="button" className="secondary" onClick={() => { setMuted(value => !value); if (!muted) stopSpeaking(); }} aria-label={muted ? "Enable spoken replies" : "Mute spoken replies"}>{muted ? <VolumeX size={17}/> : <Volume2 size={17}/>}</button>
    </div>
    {!voiceMode && <div ref={conversationRef} aria-live="polite" style={{ maxHeight: 290, overflowY: "auto", padding: "12px 14px", borderRadius: 12, background: "rgba(5,9,18,.55)", whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>
      {turns.map((turn, index) => <div key={index} style={{ marginBottom: 12 }}><small style={{ color: turn.role === "assistant" ? "#f6ca70" : "#9aa8bd" }}>{turn.role === "assistant" ? "AGENTFORGE" : "YOU"}</small><div style={{ marginTop: 3 }}>{turn.text}</div></div>)}
      {busy && <div style={{ color: "#a9b2c5" }}>Preparing a response…</div>}
    </div>}
    {pendingAction && <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap", marginTop: 12 }}><span style={{ flex: "1 1 220px", color: "#f6ca70", fontSize: 13 }}>This action needs your confirmation.</span><button type="button" className="primary" disabled={busy} onClick={() => void send(pendingAction, true)}><Check size={15}/> Confirm paper action</button><button type="button" className="secondary" onClick={() => { setPendingAction(null); setTurns(previous => [...previous, { role: "assistant", text: "Cancelled. No change was made." }]); }}>Cancel</button></div>}
    {error && <p role="alert" style={{ color: "#ffb4a8", marginBottom: 0 }}>{error}</p>}
    <div style={{ display: "flex", gap: 8, marginTop: 12, flexWrap: "wrap", alignItems: "center" }}>
      <label style={{ color: "#a9b2c5", fontSize: 11 }}>LANGUAGE <select aria-label="Voice language" value={voiceLanguage} onChange={event => setVoiceLanguage(event.target.value)} style={{ marginLeft: 5, maxWidth: 130 }}><option value="en-US">English (US)</option><option value="en-GB">English (UK)</option><option value="en-NG">English (Nigeria)</option><option value="fr-FR">French</option><option value="yo-NG">Yoruba</option><option value="ha-NG">Hausa</option></select></label>
      {availableVoices.length > 0 && <label style={{ color: "#a9b2c5", fontSize: 11 }}>VOICE <select aria-label="Spoken voice" value={selectedVoiceURI} onChange={event => setSelectedVoiceURI(event.target.value)} style={{ marginLeft: 5, maxWidth: 150 }}><option value="">Automatic</option>{availableVoices.filter(item => item.lang.toLowerCase().startsWith(voiceLanguage.split("-")[0].toLowerCase())).map(item => <option value={item.voiceURI} key={item.voiceURI}>{item.name}</option>)}</select></label>}
    </div>
    <form onSubmit={submit} style={{ display: "flex", gap: 8, marginTop: 12, flexWrap: "wrap" }}>
      <button type="button" className={voiceMode ? "primary" : "secondary"} style={voiceMode ? { background: "#a73543", borderColor: "#d45d6b" } : undefined} onClick={listen} disabled={busy && !voiceMode} aria-label={voiceMode ? "Pause voice conversation" : "Start voice conversation"}>{voiceMode ? <MicOff size={16}/> : <Mic size={16}/>} {voiceMode ? "Pause voice" : "Start voice conversation"}</button>
      {!voiceMode && <><input aria-label="Ask AgentForge" placeholder="Ask, create a draft, add a lead, or run a task…" value={question} onChange={event => setQuestion(event.target.value)} style={{ flex: "1 1 220px", minWidth: 0, padding: 10, borderRadius: 8 }}/>
      <button type="submit" className="primary" disabled={busy || !question.trim()}><Send size={15}/> Send</button>
      <button type="button" className="secondary" onClick={() => speak(lastReply)} disabled={!speechSupported || busy}><Volume2 size={15}/> Replay</button></>}
    </form>
    <small style={{ display: "block", color: "#9aa8bd", marginTop: 10 }}>Hands-free mode listens, sends your request to AgentForge, speaks the reply, then listens again until you pause it. Choose a supported language and device voice above. Speech recognition and playback use browser speech services; keep this HTTPS tab open and allow microphone access. Paper actions still require your confirmation; live trading and external publishing remain disabled.</small>
    </section>}
  </>;
}
