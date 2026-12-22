import React from "react";

type Props = { children: React.ReactNode };
type State = { failed: boolean };

export default class AppErrorBoundary extends React.Component<Props, State> {
  state: State = { failed: false };

  static getDerivedStateFromError(): State {
    return { failed: true };
  }

  componentDidCatch(error: Error, info: React.ErrorInfo) {
    // Keep diagnostics in the browser console; never expose stack traces to users.
    console.error("AgentForge interface render failed", error, info.componentStack);
  }

  render() {
    if (this.state.failed) {
      return (
        <main role="alert" style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 24, boxSizing: "border-box", background: "#0b1220", color: "#e6edf7", fontFamily: "system-ui, sans-serif" }}>
          <section style={{ width: "min(100%, 520px)", border: "1px solid #334155", borderRadius: 16, padding: 24, background: "#111c2d" }}>
            <h1 style={{ marginTop: 0, fontSize: 22 }}>AgentForge could not display this screen</h1>
            <p style={{ color: "#b8c5d8", lineHeight: 1.6 }}>A page component failed to load. Your saved workspace data has not been changed. Reload the page to try again.</p>
            <button type="button" onClick={() => window.location.reload()} style={{ border: 0, borderRadius: 9, padding: "11px 16px", background: "#2679c9", color: "#fff", fontWeight: 700, cursor: "pointer" }}>Reload AgentForge</button>
          </section>
        </main>
      );
    }
    return this.props.children;
  }
}
