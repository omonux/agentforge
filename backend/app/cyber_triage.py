"""Finding normalization, risk scoring, dedupe and report export for OMONUX CYBER.

Pure functions with no network, shell or database access. They turn engine
findings into stable fingerprints, prioritize them deterministically and
render interchangeable report formats (Markdown comes from cyber_analysis,
JSON and SARIF 2.1.0 are produced here).
"""
from __future__ import annotations

import hashlib
import re
from typing import Any

SEVERITY_RANK = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
SEVERITY_BASE = {"critical": 92, "high": 70, "medium": 45, "low": 22, "info": 6}
CONFIDENCE_BONUS = {"certain": 8, "likely": 4, "possible": 0}
CONFIDENCE_SARIF = {"certain": "high", "likely": "medium", "possible": "low"}
STATUSES = ("new", "triaged", "accepted", "false_positive", "risk_accepted", "fixed")

_OWASP_TO_CWE = {
    "A01:2021": "CWE-284",
    "A02:2021": "CWE-319",
    "A03:2021": "CWE-89",
    "A04:2021": "CWE-693",
    "A05:2021": "CWE-16",
    "A06:2021": "CWE-1104",
    "A07:2021": "CWE-287",
    "A08:2021": "CWE-502",
    "A09:2021": "CWE-778",
    "A10:2021": "CWE-918",
}


def normalize_location(value: Any) -> str:
    text = str(value or "").strip().lower()
    return re.sub(r"\d+", "", text) or "unspecified"


def normalize_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())[:200]


def fingerprint(finding: dict[str, Any], intent: str = "") -> str:
    """Stable dedupe key independent of evidence values and line numbers."""
    parts = [
        str(intent or finding.get("intent") or ""),
        str(finding.get("id") or finding.get("title") or ""),
        normalize_text(finding.get("title")),
        normalize_location(finding.get("location")),
    ]
    digest = hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()
    return "fp_" + digest[:24]


def priority_score(finding: dict[str, Any]) -> int:
    severity = str(finding.get("severity") or "info").lower()
    confidence = str(finding.get("confidence") or "possible").lower()
    score = SEVERITY_BASE.get(severity, 6) + CONFIDENCE_BONUS.get(confidence, 0)
    return max(0, min(score, 100))


def enrich_finding(finding: dict[str, Any], intent: str = "") -> dict[str, Any]:
    item = dict(finding)
    item["fingerprint"] = item.get("fingerprint") or fingerprint(item, intent)
    item["risk_score"] = priority_score(item)
    return item


def dedupe_findings(findings: list[dict[str, Any]], intent: str = "") -> list[dict[str, Any]]:
    """Deduplicate findings by fingerprint while keeping the highest priority copy."""
    by_fp: dict[str, dict[str, Any]] = {}
    for finding in findings or []:
        if not isinstance(finding, dict):
            continue
        item = enrich_finding(finding, intent)
        key = item["fingerprint"]
        existing = by_fp.get(key)
        if existing is None or (item.get("risk_score", 0), str(item.get("severity"))) > (
            existing.get("risk_score", 0),
            str(existing.get("severity")),
        ):
            if existing is not None:
                item["occurrences"] = int(existing.get("occurrences") or 1) + 1
            by_fp[key] = item
        else:
            existing["occurrences"] = int(existing.get("occurrences") or 1) + 1
    ordered = sorted(
        by_fp.values(),
        key=lambda f: (
            -SEVERITY_RANK.get(str(f.get("severity") or "info").lower(), 0),
            -int(f.get("risk_score") or 0),
            str(f.get("title") or ""),
        ),
    )
    return ordered


def severity_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    counts = {level: 0 for level in ("critical", "high", "medium", "low", "info")}
    for finding in findings or []:
        key = str(finding.get("severity") or "info").lower()
        if key in counts:
            counts[key] += 1
    return counts


def triage_summary(findings: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize a finding collection for dashboards and API responses."""
    by_severity = severity_counts(findings)
    by_status: dict[str, int] = {}
    for finding in findings or []:
        status = str(finding.get("status") or "new").lower()
        by_status[status] = by_status.get(status, 0) + 1
    open_severity = [
        f for f in (findings or []) if str(f.get("status") or "new") not in ("fixed", "false_positive")
    ]
    return {
        "total": len(findings or []),
        "by_severity": by_severity,
        "by_status": by_status,
        "open": len(open_severity),
        "open_max_severity": max(
            (str(f.get("severity") or "info").lower() for f in open_severity),
            key=lambda sev: SEVERITY_RANK.get(sev, 0),
            default="info",
        ),
    }


def findings_to_sarif(
    findings: list[dict[str, Any]],
    *,
    tool_name: str = "OMONUX CYBER",
    tool_version: str = "2.0",
    run_id: str = "",
) -> dict[str, Any]:
    """Render findings as a SARIF 2.1.0 log for code scanning dashboards."""
    rules: dict[str, dict[str, Any]] = {}
    results: list[dict[str, Any]] = []
    for finding in findings or []:
        rule_id = str(finding.get("id") or "omonux-cyber-finding")[:80]
        if rule_id not in rules:
            rule: dict[str, Any] = {
                "id": rule_id,
                "name": str(finding.get("title") or rule_id)[:120],
                "shortDescription": {"text": str(finding.get("title") or rule_id)[:200]},
                "fullDescription": {"text": str(finding.get("explanation") or "")[:1000]},
                "help": {"text": str(finding.get("remediation") or "")[:1000]},
                "properties": {
                    "tags": ["security", "defensive-analysis"],
                    "precision": CONFIDENCE_SARIF.get(
                        str(finding.get("confidence") or "possible").lower(), "low"
                    ),
                },
            }
            owasp = str(finding.get("owasp") or "")
            if owasp:
                rule["properties"]["owasp"] = owasp
                cwe = _OWASP_TO_CWE.get(owasp)
                if cwe:
                    rule["properties"]["tags"].append(cwe.upper())
            rules[rule_id] = rule
        severity = str(finding.get("severity") or "info").lower()
        level_map = {"critical": "error", "high": "error", "medium": "warning", "low": "note", "info": "note"}
        location_text = str(finding.get("location") or "")
        match = re.search(r"line\s+(\d+)", location_text, flags=re.IGNORECASE)
        physical: dict[str, Any] = {}
        if match:
            physical["region"] = {"startLine": max(1, int(match.group(1)))}
        result: dict[str, Any] = {
            "ruleId": rule_id,
            "level": level_map.get(severity, "note"),
            "message": {
                "text": (
                    f"[{severity.upper()}] {finding.get('title', 'Finding')} — "
                    f"{finding.get('explanation', '')}"
                )[:1500]
            },
            "locations": [{"physicalLocation": physical or {"artifactLocation": {"uri": location_text or "unknown"}}}],
            "partialFingerprints": {
                "omonuxCyberFingerprint": str(finding.get("fingerprint") or fingerprint(finding))
            },
            "properties": {
                "severity": severity,
                "confidence": str(finding.get("confidence") or "possible"),
                "riskScore": int(finding.get("risk_score") or priority_score(finding)),
                "remediation": str(finding.get("remediation") or "")[:1000],
                "owasp": str(finding.get("owasp") or ""),
            },
        }
        results.append(result)
    payload: dict[str, Any] = {
        "version": "2.1.0",
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": tool_name,
                        "version": tool_version,
                        "informationUri": "https://github.com/agentforge/omonux-cyber",
                        "rules": list(rules.values()),
                    }
                },
                "results": results,
                "automationDetails": {"id": run_id} if run_id else {},
            }
        ],
    }
    return payload


def report_to_sarif(report: dict[str, Any]) -> dict[str, Any]:
    return findings_to_sarif(
        report.get("findings") or [],
        tool_version="2.0",
        run_id=str(report.get("id") or report.get("task_id") or ""),
    )


def report_export(report: dict[str, Any], fmt: str) -> dict[str, Any]:
    """Return an export envelope for one saved report: markdown, json, sarif."""
    fmt = (fmt or "markdown").lower()
    safe_title = re.sub(r"[^a-z0-9_-]+", "-", str(report.get("title") or "report").lower()).strip("-") or "report"
    if fmt in ("markdown", "md"):
        return {
            "format": "markdown",
            "filename": f"{safe_title}.md",
            "content_type": "text/markdown; charset=utf-8",
            "content": str(report.get("body") or ""),
        }
    if fmt == "json":
        import json

        export = {
            "schema": "omonux-cyber-report/2.0",
            "report": report,
        }
        return {
            "format": "json",
            "filename": f"{safe_title}.json",
            "content_type": "application/json",
            "content": json.dumps(export, indent=2, ensure_ascii=False, default=str),
        }
    if fmt == "sarif":
        import json

        return {
            "format": "sarif",
            "filename": f"{safe_title}.sarif.json",
            "content_type": "application/sarif+json",
            "content": json.dumps(report_to_sarif(report), indent=2, ensure_ascii=False, default=str),
        }
    raise ValueError("Unsupported export format. Use markdown, json or sarif.")
