"""Offline CLI for OMONUX CYBER (local defensive analysis only).

Run from the backend directory:

    python -m app.cyber_cli analyze code_review path/to/file.py --format sarif
    cat requirements.txt | python -m app.cyber_cli analyze dependency_analysis
    python -m app.cyber_cli playbooks
    python -m app.cyber_cli rules
    python -m app.cyber_cli export saved-report.json --format sarif

The CLI never imports the web application, database, provider keys or any
network client. It reads local text, invokes the deterministic engines and
prints the result. Exit code 2 is returned when ``--fail-on`` is reached.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import cyber_analysis as analysis
from . import cyber_interop, cyber_playbooks, cyber_rulepacks, cyber_triage

VERSION = "2.0.0"
INTENT_ALIASES = {
    "auto": "",
    "code": "code_review",
    "code_review": "code_review",
    "config": "config_review",
    "config_review": "config_review",
    "deps": "dependency_analysis",
    "dependency": "dependency_analysis",
    "dependency_analysis": "dependency_analysis",
    "incident": "incident_support",
    "incident_support": "incident_support",
    "threat": "threat_intel",
    "threat_intel": "threat_intel",
    "architecture": "architecture_review",
    "architecture_review": "architecture_review",
    "monitoring": "monitoring_design",
    "monitoring_design": "monitoring_design",
    "lab": "lab_training",
    "lab_training": "lab_training",
    "composite": "composite_review",
    "composite_review": "composite_review",
    "general": "general_question",
    "general_question": "general_question",
}
SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
MAX_CLI_INPUT = analysis.MAX_INPUT_CHARS


def _read_input(file_path: str | None) -> str:
    if file_path and file_path != "-":
        path = Path(file_path)
        data = path.read_text(encoding="utf-8", errors="replace")
        return data[:MAX_CLI_INPUT]
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    return sys.stdin.read(MAX_CLI_INPUT)


def _resolve_playbook(intent_arg: str, playbook_id: str | None, text: str) -> tuple[dict[str, Any] | None, str]:
    if playbook_id:
        playbook = cyber_playbooks.get_playbook(playbook_id)
        if not playbook:
            raise ValueError(f"Unknown playbook '{playbook_id}'. Use 'playbooks' to list available playbooks.")
        return playbook, playbook["intent"]
    key = (intent_arg or "auto").strip().lower()
    if key not in INTENT_ALIASES:
        aliases = ", ".join(sorted(k for k in INTENT_ALIASES if k != "auto"))
        raise ValueError(f"Unknown intent '{intent_arg}'. Choose one of: {aliases}.")
    intent = INTENT_ALIASES[key]
    if not intent:
        intent, _ = analysis.classify_intent(text)
    if intent == "composite_review":
        return cyber_playbooks.get_playbook("comprehensive-local-review"), "composite_review"
    return cyber_playbooks.playbook_for_intent(intent), intent


def _json_dump(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False, default=str)


def _emit(content: str, output: str | None) -> None:
    if output:
        Path(output).write_text(content, encoding="utf-8")
    else:
        sys.stdout.write(content)
        if not content.endswith("\n"):
            sys.stdout.write("\n")


def cmd_analyze(args: argparse.Namespace) -> int:
    text = _read_input(args.file)
    playbook, intent = _resolve_playbook(args.intent, args.playbook, text)
    assert playbook is not None
    result = cyber_playbooks.execute_playbook(text, playbook["id"], intent=intent)
    findings = result["findings"]
    fmt = (args.format or "markdown").lower()
    if fmt in ("md", "markdown"):
        report = analysis.build_report(
            intent=intent,
            objective=text[:2000] or "(no input supplied)",
            plan=result["plan"],
            findings=findings,
            details=result["details"],
            summary=result["summary"],
            provider="OMONUX CYBER offline CLI (deterministic local engine)",
            generated_at=datetime.now(timezone.utc).isoformat(),
        )
        output = report["body"]
    elif fmt == "json":
        payload = {
            "schema": "omonux-cyber-cli/2.0",
            "intent": intent,
            "playbook": result["playbook"],
            "summary": result["summary"],
            "findings": findings,
            "coverage": result["coverage"],
            "agent_events": result["agent_events"],
            "details": {
                k: v for k, v in (result.get("details") or {}).items() if k not in ("coverage", "agent_events")
            },
            "priority_ranking": [
                {"fingerprint": f.get("fingerprint"), "severity": f.get("severity"), "risk_score": f.get("risk_score"), "title": f.get("title")}
                for f in findings
            ],
        }
        output = _json_dump(payload)
    elif fmt == "sarif":
        payload = cyber_triage.findings_to_sarif(
            findings,
            tool_name="OMONUX CYBER CLI",
            tool_version=VERSION,
            run_id=playbook["id"],
        )
        output = _json_dump(payload)
    else:
        raise ValueError(f"Unsupported format '{fmt}'.")
    _emit(output, args.output)
    if args.fail_on:
        threshold = SEVERITY_ORDER[args.fail_on]
        if any(SEVERITY_ORDER.get(str(f.get("severity") or "info").lower(), 0) >= threshold for f in findings):
            return 2
    return 0


def cmd_playbooks(args: argparse.Namespace) -> int:
    payload = {
        "playbooks": cyber_playbooks.list_playbooks(),
        "agents": cyber_playbooks.list_agents(),
        "allowed_local_tools": sorted(cyber_playbooks.ALLOWED_LOCAL_TOOLS),
    }
    if (args.format or "json") == "markdown":
        lines = ["# OMONUX CYBER playbooks", ""]
        for playbook in payload["playbooks"]:
            lines.append(f"## {playbook['title']} (`{playbook['id']}`)")
            lines.append("")
            lines.append(playbook["description"])
            lines.append("")
            lines.append("- Intent: " + playbook["intent"])
            lines.append("- Agents: " + ", ".join(playbook["agent_names"]))
            lines.append("")
            for stage in playbook["stages"]:
                lines.append(f"  - {stage['agent']}: {stage['action']} (`{stage['tool']}`)")
            lines.append("")
        output = "\n".join(lines)
    else:
        output = _json_dump(payload)
    _emit(output, args.output)
    return 0


def cmd_rules(args: argparse.Namespace) -> int:
    payload = cyber_rulepacks.list_rulepacks()
    if (args.format or "json") == "markdown":
        lines = ["# OMONUX CYBER rule packs", ""]
        for pack in payload["packs"]:
            lines.append(f"## {pack['name']} (`{pack['id']}` v{pack['version']})")
            lines.append("")
            lines.append(f"- Kind: {pack['kind']} · Rules: {pack['rule_count']}")
            for rule in pack["rules"]:
                lines.append(f"  - [{rule['severity'].upper()}] {rule['id']} — {rule['title']}")
            lines.append("")
        output = "\n".join(lines)
    else:
        output = _json_dump(payload)
    _emit(output, args.output)
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    path = Path(args.file)
    raw = json.loads(path.read_text(encoding="utf-8"))
    report = raw.get("report") if isinstance(raw, dict) and isinstance(raw.get("report"), dict) else raw
    if not isinstance(report, dict):
        raise ValueError("Export input must be a report JSON object or an API export containing 'report'.")
    fmt = (args.format or "markdown").lower()
    if fmt == "skill":
        envelope = cyber_interop.skill_export(report)
        content = envelope["content"]
    elif fmt in ("markdown", "md"):
        content = str(report.get("body") or "")
    elif fmt == "json":
        content = _json_dump({"schema": "omonux-cyber-report/2.0", "report": report})
    elif fmt == "sarif":
        content = _json_dump(cyber_triage.report_to_sarif(report))
    else:
        raise ValueError(f"Unsupported format '{fmt}'.")
    _emit(content, args.output)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omonux-cyber",
        description="OMONUX CYBER offline defensive analysis CLI (local only, no network access).",
    )
    parser.add_argument("--version", action="store_true", help="Print version and exit.")
    sub = parser.add_subparsers(dest="command")

    analyze = sub.add_parser("analyze", help="Run a local defensive analysis playbook.")
    analyze.add_argument("intent", nargs="?", default="auto", help="Intent or alias (default: auto).")
    analyze.add_argument("file", nargs="?", default=None, help="Local file to analyze; reads stdin when omitted.")
    analyze.add_argument("--playbook", default=None, help="Explicit playbook id.")
    analyze.add_argument("--format", default="markdown", choices=["markdown", "md", "json", "sarif"])
    analyze.add_argument("--fail-on", default=None, choices=["critical", "high", "medium", "low", "info"])
    analyze.add_argument("--output", default=None, help="Write output to this file instead of stdout.")
    analyze.set_defaults(func=cmd_analyze)

    playbooks = sub.add_parser("playbooks", help="List built-in playbooks and specialist agents.")
    playbooks.add_argument("--format", default="json", choices=["json", "markdown"])
    playbooks.add_argument("--output", default=None)
    playbooks.set_defaults(func=cmd_playbooks)

    rules = sub.add_parser("rules", help="List built-in and custom rule packs.")
    rules.add_argument("--format", default="json", choices=["json", "markdown"])
    rules.add_argument("--output", default=None)
    rules.set_defaults(func=cmd_rules)

    export = sub.add_parser("export", help="Convert a saved report JSON export to another format.")
    export.add_argument("file", help="Path to a report JSON export.")
    export.add_argument("--format", default="sarif", choices=["markdown", "md", "json", "sarif", "skill"])
    export.add_argument("--output", default=None)
    export.set_defaults(func=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "version", False) and not getattr(args, "command", None):
        print(f"omonux-cyber {VERSION}")
        return 0
    if not getattr(args, "command", None):
        parser.print_help()
        return 0
    try:
        return int(args.func(args))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
