import { FormEvent, useEffect, useRef, useState } from "react";
import { AudioLines, Check, Mic, MicOff, Send, Volume2, VolumeX, X } from "lucide-react";
import { API, apiFetch } from "./api";
import "./agent-voice.css";

type TaskReply = { kind?: "result" | "confirmation"; action?: string; message?: unknown; data?: Record<string, any>; result?: unknown; status?: string; error?: unknown; detail?: unknown };
function readable(value: unknown): string {
  if (typeof value === "string") return value;
  if (value == null) return "";
  if (typeof value === "object") {
    const obj = value as Record<string, unknown>;
    for (const key of ["content", "message", "answer", "text", "detail", "error"]) {
      if (typeof obj[key] === "string") return obj[key] as string;
    }
    return JSON.stringify(value, null, 2);
  }
  return String(value);
}
type Turn = { role: "assistant" | "user"; text: string };

export default function AgentVoiceWidget() {
  const [open, setOpen] = useState(false);
  const [question, setQuestion] = useState("");
  const [turns, setTurns] = useState<Turn[]>([{ role: "assistant", text: "Hello. I'm AgentForge. You can type or speak naturally. What would you like to work on?" }]);
  const [busy, setBusy] = useState(false);
  const [speaking, setSpeaking] = useState(false);
  const [listening, setListening] = useState(false);
  const [voiceEnabled, setVoiceEnabled] = useState(true);
  const [voiceName, setVoiceName] = useState("");
  const [voices, setVoices] = useState<SpeechSynthesisVoice[]>([]);
  const [error, setError] = useState("");
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const recognitionRef = useRef<any>(null);
  const speechRef = useRef<SpeechSynthesisUtterance | null>(null);

  const lastReply = [...turns].reverse().find(t => t.role === "assistant")?.text || "";

  useEffect(() => {
    if (!("speechSynthesis" in window)) return;
    const load = () => setVoices(window.speechSynthesis.getVoices());
    load();
    window.speechSynthesis.onvoiceschanged = load;
    return () => { window.speechSynthesis.cancel(); window.speechSynthesis.onvoiceschanged = null; };
  }, []);

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [turns, busy]);

  function stopSpeaking() {
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
    speechRef.current = null;
    setSpeaking(false);
  }

  function speak(text: string) {
    if (!voiceEnabled) { setError("Voice is muted. Turn on the speaker button to hear AgentForge."); return; }
    if (!("speechSynthesis" in window)) { setError("Speech playback is unavailable in this browser. Try Chrome or Edge."); return; }
    stopSpeaking();
    const utterance = new SpeechSynthesisUtterance(text);
    const selected = voices.find(v => v.name === voiceName);
    if (selected) utterance.voice = selected;
    utterance.rate = 1;
    utterance.pitch = 1;
    utterance.onstart = () => setSpeaking(true);
    utterance.onend = () => { setSpeaking(false); speechRef.current = null; };
    utterance.onerror = (event) => { setSpeaking(false); speechRef.current = null; if (event.error !== "canceled" && event.error !== "interrupted") setError("Voice playback failed. Check your device volume and browser sound permissions."); };
    speechRef.current = utterance;
    window.speechSynthesis.speak(utterance);
  }

  async function toggleListening() {
    if (listening) {
      recognitionRef.current?.stop();
      setListening(false);
      return;
    }

    const w = window as any;
    const SpeechRecognition = w.SpeechRecognition || w.webkitSpeechRecognition;
    if (!SpeechRecognition) {
      setError("Voice input is not supported in this browser. Try the latest Chrome or Edge, or type your request.");
      return;
    }
    if (!window.isSecureContext) {
      setError("Voice input requires a secure HTTPS connection. Open AgentForge using its https:// address.");
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("This browser cannot request microphone access. Update Chrome or check that AgentForge is open over HTTPS.");
      return;
    }

    setError("");
    let stream: MediaStream | undefined;
    try {
      // Request microphone permission directly from this user-initiated click.
      // SpeechRecognition can otherwise fail without showing Chrome's permission prompt.
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      stream.getTracks().forEach(track => track.stop());

      const recognition = new SpeechRecognition();
      recognition.lang = navigator.language || "en-US";
      recognition.interimResults = false;
      recognition.continuous = false;
      recognition.onstart = () => setListening(true);
      recognition.onresult = (event: any) => {
        let finalText = "";
        for (let i = event.resultIndex; i < event.results.length; i++) {
          const transcript = event.results[i][0].transcript;
          if (event.results[i].isFinal) finalText += transcript;
        }
        if (finalText.trim()) { setQuestion(finalText.trim()); void askAgent(finalText.trim()); }
      };
      recognition.onerror = (event: any) => {
        const messages: Record<string, string> = {
          "not-allowed": "Chrome denied microphone access. Open the site controls beside the address bar, set Microphone to Allow, then reload AgentForge.",
          "service-not-allowed": "The browser's speech-recognition service is blocked or unavailable. Microphone access is granted, but Chrome speech recognition cannot start. Try the latest Chrome or Edge and check browser/network restrictions.",
          "audio-capture": "The microphone is unavailable or being used exclusively by another app. Close other recording apps and check the Windows input device.",
          "no-speech": "I didn't detect speech. Check your microphone input level and try again.",
          "network": "The browser speech-recognition service could not connect. Check your internet connection and try again."
        };
        setError(messages[event.error] || "Voice recognition stopped unexpectedly. Check microphone access and try again.");
        setListening(false);
      };
      recognition.onend = () => setListening(false);
      recognitionRef.current = recognition;
      recognition.start();
    } catch (cause) {
      if (stream) stream.getTracks().forEach(track => track.stop());
      const name = cause instanceof DOMException ? cause.name : "";
      if (name === "NotAllowedError" || name === "PermissionDeniedError") {
        setError("Chrome or Windows denied microphone access. Allow Microphone for https://agentforge-omonux.onrender.com in Chrome site settings, then reload.");
      } else if (name === "NotFoundError" || name === "DevicesNotFoundError") {
        setError("No microphone was found. Select your Realtek microphone in Windows sound settings and try again.");
      } else if (name === "NotReadableError" || name === "TrackStartError") {
        setError("The microphone is busy or unavailable. Close Sound Recorder, WhatsApp, or other apps using it, then try again.");
      } else {
        setError("AgentForge could not open the microphone. Check Chrome's site permission and your Windows microphone settings, then try again.");
      }
      setListening(false);
    }
  }

  async function askAgent(promptValue: string, confirmed = false) {
    const prompt = promptValue.trim();
    if (!prompt || busy) return;
    setQuestion("");
    setError("");
    stopSpeaking();
    recognitionRef.current?.stop();
    setListening(false);
    if (!confirmed) setTurns(prev => [...prev, { role: "user", text: prompt }]);
    if (prompt.length < 3) {
      const reply = "Please type at least three characters so I can understand your request.";
      setTurns(prev => [...prev, { role: "assistant", text: reply }]);
      speak(reply);
      return;
    }
    setBusy(true);
    try {
      const response = await apiFetch(API + "/api/v1/assistant/command", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ message: prompt, confirm: confirmed })
      });
      const data = await response.json() as TaskReply;
      if (!response.ok) {
        const detail = readable(data.detail) || readable(data.error);
        if (response.status === 429 || /AI provider HTTP 429/i.test(detail)) throw new Error("The configured AI provider has reached a rate or usage limit. Check its usage limits, then try again later.");
        if (response.status === 422) throw new Error("Please enter a longer message (at least three characters).");
        if (response.status === 401) throw new Error("Your AgentForge session has expired. Refresh the page and sign in again.");
        throw new Error(detail || "The request could not be completed.");
      }
      if (data.kind === "confirmation") {
        setPendingPrompt(prompt);
        const reply = readable(data.message) || "This paper action needs your confirmation.";
        setTurns(prev => [...prev, { role: "assistant", text: reply }]);
        speak(reply);
        return;
      }
      setPendingPrompt(null);
      const reply = readable(data.message) || readable(data.result);
      if (!reply) throw new Error("The assistant returned no response. Check the AgentForge task and orchestration history.");
      setTurns(prev => [...prev, { role: "assistant", text: reply }]);
      speak(reply);
    } catch (e) {
      const message = e instanceof Error ? e.message : "AgentForge is temporarily unavailable.";
      setTurns(prev => [...prev, { role: "assistant", text: message }]);
      setError(message);
    } finally {
      setBusy(false);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void askAgent(question);
  }

  return (
    <div className="af-voice-root">
      {open && <section className="af-companion" aria-label="AgentForge AI companion">
        <header className="af-companion-header">
          <div className="af-brand-lockup"><div className="af-brand-symbol"><img src="/agentforge-mark.svg" alt=""/></div><div><strong>AgentForge</strong><span>PERSONAL AI COMPANION</span></div></div>
          <div className="af-head-actions">
            <button className={"af-sound-toggle" + (voiceEnabled ? " enabled" : "")} onClick={() => { setVoiceEnabled(v => !v); if (voiceEnabled) stopSpeaking(); }} aria-label={voiceEnabled ? "Mute voice" : "Enable voice"}>{voiceEnabled ? <Volume2 size={16}/> : <VolumeX size={16}/>}</button>
            <button className="af-close" onClick={() => { stopSpeaking(); recognitionRef.current?.stop(); setOpen(false); }} aria-label="Close assistant"><X size={18}/></button>
          </div>
        </header>
        <div className="af-core-area">
          <div className={"af-intelligence-core" + (busy ? " thinking" : "") + (speaking ? " speaking" : "") + (listening ? " listening" : "")}>
            <div className="af-core-halo af-halo-a"/><div className="af-core-halo af-halo-b"/><div className="af-core-halo af-halo-c"/>
            <div className="af-core-disc"><img src="/agentforge-mark.svg" alt="AgentForge"/></div>
            <div className="af-core-glint"/>
          </div>
          <div className="af-core-caption">{busy ? "THINKING" : listening ? "LISTENING" : speaking ? "SPEAKING" : "READY TO ASSIST"}</div>
          <div className="af-core-subtitle">{busy ? "Working through your request" : listening ? "I'm listening. Go ahead." : speaking ? "I'm talking to you" : "Your ideas. Put into action."}</div>
          <div className="af-signal-bars" aria-hidden="true">{Array.from({length:17},(_,i)=><i key={i}/>)}</div>
        </div>
        <div className="af-conversation" ref={scrollRef} aria-live="polite">
          {turns.map((turn,i)=><div className={"af-turn " + turn.role} key={i}><span className="af-turn-label">{turn.role === "assistant" ? "AGENTFORGE" : "YOU"}</span><p>{turn.text}</p></div>)}
          {busy && <div className="af-turn assistant"><span className="af-turn-label">AGENTFORGE</span><p className="af-thinking-dots"><i/><i/><i/></p></div>}
        </div>
        {turns.length === 1 && <div className="af-suggestions"><span>TRY ASKING</span><div><button onClick={() => void askAgent("Help me plan my next project.")}>Plan a project</button><button onClick={() => void askAgent("Give me three practical ways to grow my business.")}>Grow my business</button><button onClick={() => void askAgent("Explain what my AgentForge workspace can do.")}>Explore AgentForge</button></div></div>}
        {pendingPrompt && <div className="af-inline-error" role="group" aria-label="Confirm paper action">
          <span>This action requires your approval.</span>
          <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
            <button type="button" onClick={() => void askAgent(pendingPrompt, true)} disabled={busy}><Check size={14}/> Confirm paper action</button>
            <button type="button" onClick={() => { setPendingPrompt(null); setTurns(prev => [...prev, { role: "assistant", text: "Cancelled. No change was made." }]); }}>Cancel</button>
          </div>
        </div>}
        {error && <div className="af-inline-error" role="alert">{error}</div>}
        <form className="af-composer" onSubmit={submit}>
          <button type="button" className={"af-mic-button" + (listening ? " recording" : "")} onClick={toggleListening} aria-label={listening ? "Stop listening" : "Speak your request"}>{listening ? <MicOff size={18}/> : <Mic size={18}/>}</button>
          <input value={question} onChange={e => setQuestion(e.target.value)} placeholder={listening ? "Listening..." : "Message AgentForge..."} aria-label="Message AgentForge" />
          <button type="submit" className="af-send-button" disabled={busy || !question.trim()} aria-label="Send message">{busy ? <span className="af-mini-loader"/> : <Send size={17}/>}</button>
        </form>
        <footer className="af-companion-footer">
          <label>VOICE <select value={voiceName} onChange={e => setVoiceName(e.target.value)}><option value="">System default</option>{voices.filter(v => v.lang.toLowerCase().startsWith("en")).map(v => <option value={v.name} key={v.name}>{v.name}</option>)}</select></label>
          <button type="button" onClick={() => { setError(""); speak("Hello! I am AgentForge. My voice is working."); }}><AudioLines size={13}/> Test voice</button>
          <button type="button" onClick={() => { setError(""); speak(lastReply); }} disabled={!lastReply || !voiceEnabled}>Replay answer</button>
        </footer>
        <div className="af-privacy-note"><Check size={11}/> Your AI provider key stays in AgentForge's secure backend vault.</div>
      </section>}
      <button className={"af-voice-launch" + (busy || speaking || listening ? " active" : "")} onClick={() => setOpen(v => !v)} aria-label={open ? "Close AgentForge" : "Talk to AgentForge"}>
        <span className="af-launch-aura"/><span className="af-launch-symbol"><img src="/agentforge-mark.svg" alt=""/></span><span className="af-launch-pulse"/>
      </button>
    </div>
  );
}
