"""Extensible defensive rule packs for OMONUX CYBER.

Built-in extended rules ship with the workspace. Additional JSON rule packs can
be supplied through ``CYBER_RULEPACK_DIR`` (one or more JSON files, each either
a list of rules or an object with a ``rules`` list). Rules are declarative
regular expressions only: no code execution and no network access.

Validation is intentionally strict (bounded pattern length, bounded rule count,
no backreferences or nested quantifiers) to reduce the risk of a pathological
custom pattern stalling analysis. Even so, custom packs should be reviewed by
the workspace owner before use.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

MAX_RULES_PER_PACK = 60
MAX_TOTAL_RULES = 150
MAX_PATTERN_LENGTH = 220
ALLOWED_SEVERITIES = ("critical", "high", "medium", "low", "info")
ALLOWED_CONFIDENCE = ("certain", "likely", "possible")
RULE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{2,47}$")
_NESTED_QUANTIFIER_RE = re.compile(r"\([^)]*[+*][^)]*\)[+*{]")
_BACKREF_RE = re.compile(r"\\[1-9]")

BUILTIN_PACK_ID = "omonux-extended-defensive"
BUILTIN_PACK_VERSION = "2.0"


def _rule(
    ident: str,
    title: str,
    severity: str,
    pattern: str,
    explanation: str,
    remediation: str,
    *,
    confidence: str = "likely",
    owasp: str = "",
) -> dict[str, Any]:
    return {
        "id": ident,
        "title": title,
        "severity": severity,
        "pattern": re.compile(pattern),
        "explanation": explanation,
        "remediation": remediation,
        "confidence": confidence,
        "owasp": owasp,
        "pack": BUILTIN_PACK_ID,
    }


BUILTIN_EXTRA_RULES: tuple[dict[str, Any], ...] = (
    _rule(
        "code-weak-token-random",
        "Security token generated with the non-cryptographic random module",
        "medium",
        r"(?i)\b(?:token|secret|password|reset_code|otp|session_id)\b[^=\n]*=\s*[^#\n]*\brandom\.(?:random|randint|choice|choices)\b",
        "Python's random module is predictable and unsuitable for security tokens.",
        "Use secrets.token_urlsafe(), secrets.token_hex() or os.urandom().",
        confidence="likely",
        owasp="A07:2021",
    ),
    _rule(
        "code-path-traversal-open",
        "File path derived directly from request or user input",
        "medium",
        r"\bopen\s*\(\s*(?:request\.[A-Za-z_]+|user_input|filename|filepath|user_path)\b",
        "Opening a caller-controlled path can allow directory traversal outside the intended directory.",
        "Resolve the path against a fixed base directory, reject '..', and verify the resolved path stays inside the base.",
        confidence="possible",
        owasp="A01:2021",
    ),
    _rule(
        "code-jwt-unverified",
        "JWT signature verification disabled",
        "critical",
        r"jwt\.(?:decode|verify)\s*\([^)\n]*(?:verify\s*=\s*False|algorithms\s*=\s*\[\s*[\"']none[\"'])",
        "Disabling JWT signature verification lets attackers forge tokens and impersonate users.",
        "Verify the signature with an explicit allowlist of algorithms and a strong key.",
        confidence="certain",
        owasp="A07:2021",
    ),
    _rule(
        "code-ssrf-fstring-url",
        "Outbound request URL built from an interpolated string",
        "medium",
        r"\b(?:requests|httpx|session|client)\.(?:get|post|put|delete|patch|request)\s*\(\s*f[\"']https?://",
        "Fetching an interpolated URL without validation can expose internal services (SSRF).",
        "Validate against an allowlist of hosts and block private/link-local address ranges before requesting.",
        confidence="possible",
        owasp="A10:2021",
    ),
    _rule(
        "code-ssti-render-template-string",
        "Template rendered from a dynamic string",
        "high",
        r"\brender_template_string\s*\(",
        "Server-side template rendering of dynamic strings can lead to template injection.",
        "Render fixed template files and pass user data only as context variables.",
        confidence="likely",
        owasp="A03:2021",
    ),
    _rule(
        "code-assert-authorization",
        "Authorization decision expressed with assert",
        "medium",
        r"\bassert\s+[^\n]*(?:is_admin|is_authenticated|has_permission|authorized|can_|role\s*==)",
        "Assert statements are stripped when Python runs with -O, removing the authorization check.",
        "Use an explicit if-check that raises an exception when authorization fails.",
        confidence="likely",
        owasp="A01:2021",
    ),
    _rule(
        "code-hardcoded-basic-auth",
        "Hardcoded credentials passed in an HTTP client call",
        "high",
        r"\b(?:requests|httpx)\.(?:get|post|put|delete|patch)\s*\([^)\n]*\bauth\s*=\s*\(\s*[\"'][^\"']+[\"']\s*,\s*[\"'][^\"']+[\"']",
        "Embedding username and password literals in source exposes credentials to anyone with repository access.",
        "Load credentials from environment variables or a secret manager and rotate the exposed value.",
        confidence="certain",
        owasp="A07:2021",
    ),
    _rule(
        "code-raw-sql-query",
        "Raw SQL executed from a built string",
        "medium",
        r"\.raw\s*\(\s*(?:f[\"']|[\"'][^\"']*\b(?:select|insert|update|delete)\b[^\"']*[\"']\s*(?:\+|%|\.format))",
        "Raw ORM queries built from string interpolation can bypass parameter binding and enable SQL injection.",
        "Use ORM parameter binding or a parameterized SQL query with placeholders.",
        confidence="likely",
        owasp="A03:2021",
    ),
    _rule(
        "code-insecure-tempfile",
        "Insecure temporary file creation with tempfile.mktemp",
        "medium",
        r"\btempfile\.mktemp\s*\(",
        "tempfile.mktemp is race-prone and deprecated because another process can claim the path.",
        "Use tempfile.NamedTemporaryFile, mkstemp or TemporaryDirectory instead.",
        confidence="certain",
        owasp="A01:2021",
    ),
)

def _validate_rule(raw: Any, pack_id: str, index: int) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"rule #{index + 1} must be an object")
    ident = str(raw.get("id") or "").strip().lower()
    if not ident:
        ident = f"custom-{index + 1}"
    if not ident.startswith("pack-"):
        ident = f"pack-{ident}"
    ident = ident[:47]
    if not RULE_ID_RE.match(ident):
        raise ValueError(f"rule #{index + 1} has an invalid id")
    pattern_text = raw.get("pattern")
    if not isinstance(pattern_text, str) or not pattern_text.strip():
        raise ValueError(f"rule {ident} requires a pattern")
    if len(pattern_text) > MAX_PATTERN_LENGTH:
        raise ValueError(f"rule {ident} pattern exceeds {MAX_PATTERN_LENGTH} characters")
    if _BACKREF_RE.search(pattern_text) or _NESTED_QUANTIFIER_RE.search(pattern_text):
        raise ValueError(f"rule {ident} uses a disallowed backreference or nested quantifier")
    try:
        pattern = re.compile(pattern_text)
    except re.error as exc:
        raise ValueError(f"rule {ident} has an invalid pattern: {exc}") from exc
    severity = str(raw.get("severity") or "medium").lower()
    if severity not in ALLOWED_SEVERITIES:
        raise ValueError(f"rule {ident} has an invalid severity")
    confidence = str(raw.get("confidence") or "likely").lower()
    if confidence not in ALLOWED_CONFIDENCE:
        raise ValueError(f"rule {ident} has an invalid confidence")
    title = str(raw.get("title") or ident).strip()[:140]
    explanation = str(raw.get("explanation") or "Custom defensive rule matched this line.")[:600]
    remediation = str(raw.get("remediation") or "Review the matched line and apply the secure alternative.")[:600]
    owasp = str(raw.get("owasp") or "")[:20]
    return {
        "id": ident,
        "title": title,
        "severity": severity,
        "pattern": pattern,
        "explanation": explanation,
        "remediation": remediation,
        "confidence": confidence,
        "owasp": owasp,
        "pack": pack_id,
    }


def _custom_dirs() -> list[Path]:
    raw = os.getenv("CYBER_RULEPACK_DIR", "").strip()
    if not raw:
        return []
    return [Path(part.strip()) for part in raw.split(os.pathsep) if part.strip()]


def load_custom_packs() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load validated custom packs. Returns (packs, errors); never raises."""
    packs: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    total_rules = 0
    for directory in _custom_dirs():
        try:
            if not directory.is_dir():
                errors.append({"source": str(directory), "error": "directory not found"})
                continue
            paths = sorted(directory.glob("*.json"))
        except OSError as exc:
            errors.append({"source": str(directory), "error": type(exc).__name__})
            continue
        for path in paths:
            try:
                raw = json.loads(path.read_text(encoding="utf-8")[:200_000])
            except Exception as exc:
                errors.append({"source": path.name, "error": f"invalid JSON ({type(exc).__name__})"})
                continue
            pack_id = str(raw.get("id") or path.stem) if isinstance(raw, dict) else path.stem
            pack_id = re.sub(r"[^a-z0-9_-]+", "-", pack_id.lower()).strip("-")[:40] or "custom"
            raw_rules = raw.get("rules") if isinstance(raw, dict) else raw
            if not isinstance(raw_rules, list) or not raw_rules:
                errors.append({"source": path.name, "error": "pack has no rules list"})
                continue
            if len(raw_rules) > MAX_RULES_PER_PACK:
                errors.append({"source": path.name, "error": f"pack exceeds {MAX_RULES_PER_PACK} rules"})
                continue
            compiled: list[dict[str, Any]] = []
            pack_errors: list[str] = []
            for index, item in enumerate(raw_rules):
                if total_rules + len(compiled) >= MAX_TOTAL_RULES:
                    pack_errors.append(f"rule limit {MAX_TOTAL_RULES} reached")
                    break
                try:
                    compiled.append(_validate_rule(item, pack_id, index))
                except ValueError as exc:
                    pack_errors.append(str(exc))
            if compiled:
                packs.append(
                    {
                        "id": pack_id,
                        "name": str((raw.get("name") if isinstance(raw, dict) else "") or pack_id)[:120],
                        "version": str((raw.get("version") if isinstance(raw, dict) else "") or "1")[:20],
                        "source": str(path),
                        "rules": compiled,
                        "errors": pack_errors,
                    }
                )
                total_rules += len(compiled)
            elif pack_errors:
                errors.append({"source": path.name, "error": "; ".join(pack_errors)[:300]})
    return packs, errors


def get_code_rules() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return all additional code rules plus safe metadata for coverage reporting."""
    custom, errors = load_custom_packs()
    rules = list(BUILTIN_EXTRA_RULES)
    for pack in custom:
        rules.extend(pack["rules"])
    pack_errors = [
        {"source": pack["id"], "error": error}
        for pack in custom
        for error in (pack.get("errors") or [])
    ]
    meta = {
        "builtin_pack": {"id": BUILTIN_PACK_ID, "version": BUILTIN_PACK_VERSION, "rules": len(BUILTIN_EXTRA_RULES)},
        "custom_packs": [
            {
                "id": p["id"],
                "name": p["name"],
                "version": p["version"],
                "rules": len(p["rules"]),
                "errors": list(p.get("errors") or []),
            }
            for p in custom
        ],
        "custom_errors": [*errors, *pack_errors],
        "total_extra_rules": len(rules),
    }
    return rules, meta


def list_rulepacks() -> dict[str, Any]:
    custom, errors = load_custom_packs()
    return {
        "packs": [
            {
                "id": BUILTIN_PACK_ID,
                "name": "OMONUX extended defensive rules",
                "version": BUILTIN_PACK_VERSION,
                "kind": "builtin",
                "rules": [
                    {
                        "id": rule["id"],
                        "title": rule["title"],
                        "severity": rule["severity"],
                        "confidence": rule["confidence"],
                        "owasp": rule["owasp"],
                    }
                    for rule in BUILTIN_EXTRA_RULES
                ],
                "rule_count": len(BUILTIN_EXTRA_RULES),
                "errors": [],
            },
            *[
                {
                    "id": pack["id"],
                    "name": pack["name"],
                    "version": pack["version"],
                    "kind": "custom",
                    "source": pack["source"],
                    "rules": [
                        {
                            "id": rule["id"],
                            "title": rule["title"],
                            "severity": rule["severity"],
                            "confidence": rule["confidence"],
                            "owasp": rule["owasp"],
                        }
                        for rule in pack["rules"]
                    ],
                    "rule_count": len(pack["rules"]),
                    "errors": pack["errors"],
                }
                for pack in custom
            ],
        ],
        "custom_dir": os.getenv("CYBER_RULEPACK_DIR", ""),
        "errors": errors,
        "env_format_note": "Set CYBER_RULEPACK_DIR to a directory of JSON rule pack files. Rules are declarative regex checks only.",
    }
