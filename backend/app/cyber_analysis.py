"""Deterministic, defensive analysis engines for OMONUX CYBER.

Nothing in this module sends traffic to a target, executes a shell command or
modifies a remote system. It inspects text the owner provides (code, config,
dependency manifests, logs, indicators) or the local workspace's own security
posture, and returns structured findings that feed the task engine and reports.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
from collections import Counter
from typing import Any

from . import cyber_rulepacks

SEVERITY_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
SEVERITY_WEIGHT = {"critical": 12, "high": 8, "medium": 5, "low": 2, "info": 0}

MAX_FINDINGS = 80
MAX_INPUT_CHARS = 60_000


def max_severity(findings: list[dict[str, Any]]) -> str:
    best = "info"
    for finding in findings:
        sev = str(finding.get("severity") or "info").lower()
        if SEVERITY_ORDER.get(sev, 0) > SEVERITY_ORDER.get(best, 0):
            best = sev
    return best


def severity_counts(findings: list[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(str(f.get("severity") or "info").lower() for f in findings)
    return {level: counts.get(level, 0) for level in ("critical", "high", "medium", "low", "info")}


def _clip(text: Any, limit: int = 160) -> str:
    value = str(text or "").replace("\r", "").strip()
    return value if len(value) <= limit else value[: limit - 1] + "…"


_SECRET_VALUE_RE = re.compile(r'(?i)(["\'])([^"\'\n]{6,})(["\'])')
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{28,}\b")


def redact(text: Any, limit: int = 180) -> str:
    """Redact credential-looking material before storing or displaying evidence."""
    value = _clip(text, 4000)
    value = _SECRET_VALUE_RE.sub(
        lambda m: m.group(1) + m.group(2)[:3] + "…[redacted]" if len(m.group(2)) >= 10 else m.group(0),
        value,
    )
    value = _LONG_TOKEN_RE.sub(lambda m: m.group(0)[:4] + "…[redacted]", value)
    return _clip(value, limit)


def _finding(
    ident: str,
    title: str,
    severity: str,
    location: str,
    evidence: str,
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
        "location": location,
        "evidence": redact(evidence),
        "explanation": explanation,
        "remediation": remediation,
        "confidence": confidence,
        "owasp": owasp,
    }


# ---------------------------------------------------------------------------
# Static source-code review
# ---------------------------------------------------------------------------
_PLACEHOLDER_HINTS = (
    "example",
    "placeholder",
    "changeme",
    "change_me",
    "replace",
    "your_",
    "your-",
    "dummy",
    "sample",
    "xxxx",
    "test-only",
)

_CODE_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "code-private-key-block",
        "title": "Private key material committed in source",
        "severity": "critical",
        "pattern": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
        "explanation": "A private key block appears in the supplied source. Anyone with repository access can use it to impersonate the key owner.",
        "remediation": "Revoke and rotate the key immediately, remove it from Git history, and load keys from a secret manager at runtime.",
        "confidence": "certain",
        "owasp": "A07:2021",
        "secret": True,
    },
    {
        "id": "code-aws-access-key",
        "title": "AWS access key identifier in source",
        "severity": "critical",
        "pattern": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "explanation": "An AWS access key ID is embedded in source. Combined with a secret key it can grant cloud account access.",
        "remediation": "Disable the key pair in IAM, issue a new one through workload identity or environment secrets, and review CloudTrail.",
        "confidence": "certain",
        "owasp": "A07:2021",
        "secret": True,
    },
    {
        "id": "code-hardcoded-secret",
        "title": "Hardcoded credential or token",
        "severity": "high",
        "pattern": re.compile(
            r"(?i)\b(password|passwd|pwd|secret|api[_-]?key|access[_-]?key|auth[_-]?token|private[_-]?key|token)"
            r"\b\s*[:=]\s*([\"'])([^\"'\n]{6,})\2"
        ),
        "explanation": "A credential-like value is assigned directly in code. Hardcoded secrets leak through Git history, logs and screenshots.",
        "remediation": "Move the value into an environment variable or secret manager, rotate the credential, and scan history for prior exposure.",
        "confidence": "likely",
        "owasp": "A07:2021",
        "secret": True,
    },
    {
        "id": "code-eval",
        "title": "Dynamic code execution via eval/exec",
        "severity": "high",
        "pattern": re.compile(r"\b(?:eval|exec)\s*\("),
        "explanation": "Dynamic evaluation can turn untrusted input into arbitrary code execution.",
        "remediation": "Replace eval/exec with an explicit parser or allowlist of permitted values; never pass user-controlled strings.",
        "confidence": "possible",
        "owasp": "A03:2021",
    },
    {
        "id": "code-shell-true",
        "title": "Shell execution with shell=True or os.system",
        "severity": "high",
        "pattern": re.compile(r"(?:subprocess\.[A-Za-z_]+\([^)\n]*shell\s*=\s*True|os\.system\s*\(|os\.popen\s*\()"),
        "explanation": "Invoking a shell with constructed input risks command injection.",
        "remediation": "Pass an argv list with shell=False, avoid interpolating input, and validate arguments against an allowlist.",
        "confidence": "possible",
        "owasp": "A03:2021",
    },
    {
        "id": "code-sql-injection",
        "title": "SQL query built from a dynamic string",
        "severity": "high",
        "pattern": re.compile(
            r"(?i)(?:execute|executemany)\s*\(\s*(?:f[\"']|[\"'][^\"']*\b(?:select|insert|update|delete)\b[^\"']*[\"']\s*(?:\+|%|\.format))"
        ),
        "explanation": "A SQL statement is assembled with string interpolation. Untrusted values can alter query structure.",
        "remediation": "Use parameterized queries (placeholders) and restrict dynamic identifiers to an explicit allowlist.",
        "confidence": "likely",
        "owasp": "A03:2021",
    },
    {
        "id": "code-unsafe-deserialization",
        "title": "Unsafe deserialization (pickle)",
        "severity": "high",
        "pattern": re.compile(r"\b(?:pickle|marshal|shelve)\.loads?\s*\("),
        "explanation": "Deserializing untrusted pickle data can execute arbitrary code.",
        "remediation": "Use JSON or another data-only format, or verify an HMAC signature before loading trusted data.",
        "confidence": "possible",
        "owasp": "A08:2021",
    },
    {
        "id": "code-yaml-load",
        "title": "YAML loaded without a safe loader",
        "severity": "medium",
        "pattern": re.compile(r"\byaml\.load\s*\((?![^)\n]*SafeLoader)[^)\n]*\)"),
        "explanation": "The default YAML loader can construct arbitrary Python objects.",
        "remediation": "Use yaml.safe_load() or yaml.load(..., Loader=yaml.SafeLoader).",
        "confidence": "likely",
        "owasp": "A08:2021",
    },
    {
        "id": "code-tls-verify-disabled",
        "title": "TLS certificate verification disabled",
        "severity": "medium",
        "pattern": re.compile(r"(?:verify\s*=\s*False|rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED\s*=\s*['\"]?0)"),
        "explanation": "Disabling certificate verification exposes traffic to interception.",
        "remediation": "Enable verification and configure the correct CA bundle instead of disabling checks.",
        "confidence": "likely",
        "owasp": "A02:2021",
    },
    {
        "id": "code-debug-enabled",
        "title": "Debug mode enabled in code",
        "severity": "medium",
        "pattern": re.compile(r"(?i)\b(?:app\.run\s*\([^)]*debug\s*=\s*True|DEBUG\s*=\s*True)"),
        "explanation": "Debug mode can expose stack traces, interactive debuggers or configuration in production.",
        "remediation": "Default debug to false and enable it only through a local-only environment setting.",
        "confidence": "likely",
        "owasp": "A05:2021",
    },
    {
        "id": "code-cors-wildcard",
        "title": "Permissive CORS configuration",
        "severity": "medium",
        "pattern": re.compile(r"(?i)allow_origins\s*=\s*\[\s*[\"']\*[\"']\s*\]|Access-Control-Allow-Origin\s*[:=]\s*[\"']?\*"),
        "explanation": "A wildcard origin permits any website to read responses when combined with credentials.",
        "remediation": "List explicit trusted origins and keep credentials limited to those origins.",
        "confidence": "likely",
        "owasp": "A05:2021",
    },
    {
        "id": "code-weak-hash",
        "title": "Weak cryptographic hash algorithm",
        "severity": "low",
        "pattern": re.compile(r"(?i)\b(?:hashlib\.(?:md5|sha1)|createHash\(\s*[\"'](?:md5|sha1)[\"']\s*\))"),
        "explanation": "MD5 and SHA-1 are unsuitable for password storage or integrity checks against adversarial input.",
        "remediation": "Use Argon2id/bcrypt/scrypt for passwords and SHA-256+ for integrity.",
        "confidence": "likely",
        "owasp": "A02:2021",
    },
    {
        "id": "code-dangerous-html",
        "title": "Unsanitized HTML injection sink",
        "severity": "medium",
        "pattern": re.compile(r"(?:dangerouslySetInnerHTML|innerHTML\s*=|document\.write\s*\()"),
        "explanation": "Writing HTML from dynamic data can enable cross-site scripting.",
        "remediation": "Render text as text nodes or sanitize with a maintained allowlist sanitizer.",
        "confidence": "possible",
        "owasp": "A03:2021",
    },
    {
        "id": "code-plain-http",
        "title": "Unencrypted HTTP URL in source",
        "severity": "low",
        "pattern": re.compile(r"http://(?!localhost\b|127\.0\.0\.1\b|\[::1\]|0\.0\.0\.0)"),
        "explanation": "Plain HTTP destinations can be read or modified in transit.",
        "remediation": "Use HTTPS endpoints and enforce TLS at the client.",
        "confidence": "possible",
        "owasp": "A02:2021",
    },
)


def scan_code(text: str) -> dict[str, Any]:
    """Pattern-based static review of supplied source text (bounded, read-only)."""
    source = (text or "")[:MAX_INPUT_CHARS]
    extra_rules, pack_meta = cyber_rulepacks.get_code_rules()
    rules = list(_CODE_RULES) + list(extra_rules)
    findings: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    lines = source.splitlines()
    for line_no, line in enumerate(lines, start=1):
        for rule in rules:
            for match in rule["pattern"].finditer(line):
                key = (rule["id"], line_no)
                if key in seen:
                    continue
                seen.add(key)
                evidence = line.strip()
                if rule.get("secret"):
                    if rule["id"] == "code-hardcoded-secret":
                        value = match.group(3) if match.lastindex and match.lastindex >= 3 else ""
                        if any(hint in value.lower() for hint in _PLACEHOLDER_HINTS):
                            continue
                    evidence = redact(evidence, 160)
                if len(findings) >= MAX_FINDINGS:
                    break
                findings.append(
                    _finding(
                        rule["id"],
                        rule["title"],
                        rule["severity"],
                        f"line {line_no}",
                        evidence,
                        rule["explanation"],
                        rule["remediation"],
                        confidence=rule["confidence"],
                        owasp=rule.get("owasp", ""),
                    )
                )
        if len(findings) >= MAX_FINDINGS:
            break
    return {
        "findings": findings,
        "summary": (
            f"Static review inspected {len(lines)} line(s) and produced {len(findings)} finding(s)."
            if source.strip()
            else "No source text was supplied. Paste a code snippet (bounded to 60,000 characters) for static review."
        ),
        "details": {
            "lines_scanned": len(lines),
            "ruleset": "OMONUX CYBER defensive static ruleset v2 (+ rule packs)",
            "rules_evaluated": len(rules),
            "rulepacks": pack_meta,
            "note": "Pattern-based review reduces risk; it is not a compiler-grade SAST engine and does not prove absence of vulnerabilities.",
        },
    }


# ---------------------------------------------------------------------------
# Configuration review
# ---------------------------------------------------------------------------
_CONFIG_RULES: tuple[dict[str, Any], ...] = (
    {
        "id": "config-insecure-cookie",
        "title": "Session cookie may be sent over plain HTTP",
        "severity": "high",
        "pattern": re.compile(r"(?i)\bCOOKIE_SECURE\s*=\s*[\"']?false\b"),
        "explanation": "COOKIE_SECURE=false allows cookies to travel over unencrypted connections.",
        "remediation": "Set COOKIE_SECURE=true in production and redirect HTTP to HTTPS.",
        "owasp": "A05:2021",
    },
    {
        "id": "config-debug",
        "title": "Debug mode enabled in configuration",
        "severity": "high",
        "pattern": re.compile(r"(?i)\b(?:DEBUG|FLASK_DEBUG|FASTAPI_DEBUG)\s*=\s*[\"']?(?:true|1|yes)\b"),
        "explanation": "Debug settings can expose detailed errors and interactive consoles.",
        "remediation": "Disable debug mode in production and centralize error handling.",
        "owasp": "A05:2021",
    },
    {
        "id": "config-wildcard-cors",
        "title": "CORS allows any origin",
        "severity": "high",
        "pattern": re.compile(r"(?i)\bCORS_ORIGINS\s*=\s*[\"']?\*"),
        "explanation": "Wildcard CORS with credentials lets arbitrary sites read authenticated responses.",
        "remediation": "List exact trusted origins and never combine a wildcard with credentials.",
        "owasp": "A05:2021",
    },
    {
        "id": "config-placeholder-secret",
        "title": "Placeholder or weak application secret",
        "severity": "critical",
        "pattern": re.compile(
            r"(?i)\b(SESSION_SECRET|ADMIN_PASSWORD|SECRET_ENCRYPTION_KEY|JWT_SECRET)\s*=\s*[\"']?"
            r"(?:replace|changeme|change_me|password|secret|dev|test|example)[^\"'\n]*"
        ),
        "explanation": "A default or placeholder secret can be guessed and used to forge sessions or decrypt stored credentials.",
        "remediation": "Generate high-entropy secrets, store them only in the hosting provider's secret manager, and rotate the current value.",
        "owasp": "A07:2021",
        "secret": True,
    },
    {
        "id": "config-live-money-enabled",
        "title": "Live financial or billing switch enabled",
        "severity": "high",
        "pattern": re.compile(
            r"(?i)\b(?:BILLING_LIVE_ENABLED|LIVE_TRADING_ENABLED|BYBIT_LIVE_TRADING_ENABLED)\s*=\s*[\"']?true\b"
        ),
        "explanation": "A live-money feature flag is enabled. This is high risk without sandbox validation and an independent review.",
        "remediation": "Keep live switches false until sandbox testing, limits and a security review are complete.",
        "owasp": "A05:2021",
    },
    {
        "id": "config-db-tls-disabled",
        "title": "Database TLS disabled",
        "severity": "high",
        "pattern": re.compile(r"(?i)DATABASE_URL\s*=\s*[^\n]*sslmode=disable"),
        "explanation": "Database traffic would not be protected by TLS.",
        "remediation": "Require TLS (sslmode=require/verify-full) for database connections.",
        "owasp": "A02:2021",
    },
    {
        "id": "config-tls-verify-disabled",
        "title": "TLS verification disabled in configuration",
        "severity": "high",
        "pattern": re.compile(r"(?i)\b(?:VERIFY_SSL|REQUESTS_CA_BUNDLE_VERIFY)\s*=\s*[\"']?false\b"),
        "explanation": "Disabling TLS verification allows man-in-the-middle interception.",
        "remediation": "Enable certificate verification and configure a trusted CA bundle.",
        "owasp": "A02:2021",
    },
    {
        "id": "config-env-exposed",
        "title": "Secret-looking value present in configuration text",
        "severity": "high",
        "pattern": re.compile(r"(?i)\b(?:API_KEY|SECRET_KEY|ACCESS_TOKEN|PRIVATE_KEY|PASSWORD)\s*=\s*[A-Za-z0-9_\-./+=]{16,}"),
        "explanation": "A real-looking secret is present in the reviewed configuration text.",
        "remediation": "Remove it from the document, store it in a secret manager, and rotate it if it was ever shared.",
        "owasp": "A07:2021",
        "secret": True,
    },
)


def scan_config(text: str) -> dict[str, Any]:
    source = (text or "")[:MAX_INPUT_CHARS]
    findings: list[dict[str, Any]] = []
    seen: set[str] = set()
    for line_no, line in enumerate(source.splitlines(), start=1):
        stripped = line.strip()
        for rule in _CONFIG_RULES:
            if rule["id"] in seen and rule["id"] != "config-env-exposed":
                continue
            if rule["pattern"].search(line):
                if rule["id"] == "config-placeholder-secret" and any(
                    hint in stripped.lower() for hint in ("example", "sample", "dummy")
                ):
                    continue
                seen.add(rule["id"])
                evidence = redact(stripped, 160) if rule.get("secret") else _clip(stripped, 160)
                findings.append(
                    _finding(
                        rule["id"],
                        rule["title"],
                        rule["severity"],
                        f"line {line_no}",
                        evidence,
                        rule["explanation"],
                        rule["remediation"],
                        confidence="likely",
                        owasp=rule["owasp"],
                    )
                )
    if not source.strip():
        findings, details = workspace_posture()
    else:
        details = {
            "mode": "supplied configuration text",
            "note": "Only the text supplied was reviewed. Values were redacted before storage.",
        }
    return {
        "findings": findings,
        "summary": f"Configuration review produced {len(findings)} finding(s).",
        "details": details,
    }


def workspace_posture() -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Review the running workspace's own environment without revealing values."""
    findings: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []

    def add_check(name: str, ok: bool, detail: str, finding: dict[str, Any] | None = None) -> None:
        checks.append({"check": name, "status": "pass" if ok else "fail", "detail": detail})
        if finding and not ok:
            findings.append(finding)

    secret = os.getenv("SESSION_SECRET", "")
    add_check(
        "session_secret_strength",
        len(secret) >= 32 and not secret.startswith("REPLACE_"),
        "SESSION_SECRET is strong." if len(secret) >= 32 and not secret.startswith("REPLACE_") else "SESSION_SECRET is missing, short or a placeholder.",
        _finding(
            "config-session-secret",
            "Session secret is missing or weak",
            "critical",
            "environment",
            "SESSION_SECRET",
            "A weak session signing secret allows forged owner sessions.",
            "Set a random SESSION_SECRET of at least 32 characters in the hosting secret manager.",
            confidence="certain",
            owasp="A07:2021",
        ),
    )
    password = os.getenv("ADMIN_PASSWORD", "")
    add_check(
        "admin_password_strength",
        len(password) >= 14 and not password.startswith("REPLACE_"),
        "ADMIN_PASSWORD meets the length baseline." if len(password) >= 14 and not password.startswith("REPLACE_") else "ADMIN_PASSWORD is missing, short or a placeholder.",
        _finding(
            "config-admin-password",
            "Owner password is missing or weak",
            "critical",
            "environment",
            "ADMIN_PASSWORD",
            "The owner password protects the entire workspace.",
            "Use a unique password of at least 14 characters generated by a password manager.",
            confidence="certain",
            owasp="A07:2021",
        ),
    )
    cookie_secure = os.getenv("COOKIE_SECURE", "true").lower() == "true"
    add_check(
        "cookie_secure",
        cookie_secure,
        "COOKIE_SECURE is enabled." if cookie_secure else "COOKIE_SECURE is disabled.",
        _finding(
            "config-cookie-secure",
            "Secure cookies are disabled",
            "high",
            "environment",
            "COOKIE_SECURE=false",
            "Session cookies may be sent over plain HTTP.",
            "Set COOKIE_SECURE=true in production.",
            confidence="certain",
            owasp="A05:2021",
        ),
    )
    cors = os.getenv("CORS_ORIGINS", "http://localhost:5173")
    cors_ok = "*" not in [value.strip() for value in cors.split(",")]
    add_check(
        "cors_origins",
        cors_ok,
        "CORS_ORIGINS has explicit entries." if cors_ok else "CORS_ORIGINS includes a wildcard.",
        _finding(
            "config-cors-wildcard",
            "CORS allows any origin",
            "high",
            "environment",
            "CORS_ORIGINS=*",
            "Any site could read authenticated responses.",
            "List explicit trusted origins and restart the service.",
            confidence="certain",
            owasp="A05:2021",
        ),
    )
    for flag in ("LIVE_TRADING_ENABLED", "BYBIT_LIVE_TRADING_ENABLED", "BILLING_LIVE_ENABLED"):
        enabled = os.getenv(flag, "false").lower() == "true"
        add_check(
            f"flag_{flag.lower()}",
            not enabled,
            f"{flag} is disabled." if not enabled else f"{flag} is enabled.",
            _finding(
                f"config-{flag.lower()}",
                f"{flag} is enabled",
                "high",
                "environment",
                f"{flag}=true",
                "A live-money feature flag is enabled.",
                "Confirm sandbox testing, risk limits and an independent review before leaving this on.",
                confidence="certain",
                owasp="A05:2021",
            ),
        )
    encryption_key = os.getenv("SECRET_ENCRYPTION_KEY", "")
    add_check(
        "secret_encryption_key",
        bool(encryption_key.strip()),
        "SECRET_ENCRYPTION_KEY is configured." if encryption_key.strip() else "SECRET_ENCRYPTION_KEY is not configured.",
        _finding(
            "config-secret-encryption-key",
            "Secret encryption key is not configured",
            "high",
            "environment",
            "SECRET_ENCRYPTION_KEY",
            "Encrypted integration and provider credentials cannot be stored safely without a Fernet key.",
            "Generate a Fernet key and keep a secure offline backup of it.",
            confidence="certain",
            owasp="A02:2021",
        ),
    )
    return findings, {"mode": "local workspace environment", "checks": checks, "note": "Only presence, length and boolean flags were inspected. No secret values are returned."}


# ---------------------------------------------------------------------------
# Dependency analysis
# ---------------------------------------------------------------------------
def _parse_requirements(text: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-r"):
            continue
        line = line.split(" #")[0].strip()
        if line.startswith("-"):
            items.append({"name": line, "spec": line, "kind": "option"})
            continue
        match = re.match(r"^([A-Za-z0-9_.\-\[\]]+)\s*(.*)$", line)
        if match:
            items.append({"name": match.group(1), "spec": match.group(2).strip(), "kind": "requirement"})
    return items


def analyze_dependencies(text: str) -> dict[str, Any]:
    source = (text or "").strip()
    findings: list[dict[str, Any]] = []
    packages: list[dict[str, str]] = []
    manifest = "unknown"
    if source.startswith("{") or '"dependencies"' in source or '"devDependencies"' in source:
        manifest = "package.json"
        try:
            data = json.loads(source[:MAX_INPUT_CHARS])
            for section in ("dependencies", "devDependencies", "optionalDependencies"):
                group = data.get(section) or {}
                if isinstance(group, dict):
                    for name, version in group.items():
                        packages.append({"name": str(name), "spec": str(version), "kind": section})
        except (ValueError, TypeError):
            findings.append(
                _finding(
                    "dep-unparseable",
                    "Manifest is not valid JSON",
                    "info",
                    "manifest",
                    "package.json",
                    "The supplied text could not be parsed as JSON, so package versions were not analysed.",
                    "Paste a valid package.json snippet.",
                    confidence="certain",
                )
            )
    elif source:
        manifest = "requirements.txt"
        packages = _parse_requirements(source)
    else:
        manifest = "local workspace manifests"
        try:
            from pathlib import Path

            repo = Path(__file__).resolve().parents[2]
            req = repo / "backend" / "requirements.txt"
            pkg = repo / "apps" / "web" / "package.json"
            if req.exists():
                packages.extend(_parse_requirements(req.read_text(encoding="utf-8")[:MAX_INPUT_CHARS]))
            if pkg.exists():
                data = json.loads(pkg.read_text(encoding="utf-8")[:MAX_INPUT_CHARS])
                for section in ("dependencies", "devDependencies"):
                    for name, version in (data.get(section) or {}).items():
                        packages.append({"name": str(name), "spec": str(version), "kind": section})
        except Exception:
            packages = []

    seen: set[tuple[str, str]] = set()
    for pkg in packages:
        name, spec, kind = pkg["name"], pkg["spec"], pkg["kind"]
        key = (name.lower(), spec)
        if key in seen:
            continue
        seen.add(key)
        location = f"{manifest} · {name}"
        if kind == "option":
            if re.search(r"(?i)--extra-index-url|--trusted-host|--index-url\s+http://", spec):
                findings.append(
                    _finding(
                        "dep-insecure-index",
                        "Insecure or extra package index option",
                        "high",
                        location,
                        spec,
                        "Extra or plaintext package indexes can enable dependency confusion or tampering.",
                        "Use one HTTPS-controlled index and pin hashes where possible.",
                        confidence="likely",
                        owasp="A08:2021",
                    )
                )
            continue
        if "://" in spec or spec.startswith(("git+", "file:", "github:")):
            findings.append(
                _finding(
                    "dep-url-source",
                    "Dependency installed from a URL or repository",
                    "medium",
                    location,
                    f"{name} {spec}",
                    "URL/VCS dependencies bypass package registry review and may not be immutable.",
                    "Pin to a specific commit or released version from a trusted registry and verify provenance.",
                    confidence="likely",
                    owasp="A08:2021",
                )
            )
        elif spec.strip() in ("", "*", "latest", ">=0", ">=0.0.0"):
            findings.append(
                _finding(
                    "dep-unpinned",
                    "Dependency version is not pinned",
                    "medium",
                    location,
                    f"{name} {spec or '(no version)'}",
                    "An unpinned dependency can silently pull a breaking or compromised release.",
                    "Pin an exact version (== for pip, exact or lockfile-controlled range for npm) and commit the lockfile.",
                    confidence="certain",
                    owasp="A06:2021",
                )
            )
        elif manifest == "requirements.txt" and (spec.startswith(">=") or spec.startswith("~=")):
            findings.append(
                _finding(
                    "dep-range",
                    "Dependency uses an open version range",
                    "low",
                    location,
                    f"{name} {spec}",
                    "Range specifiers allow newer releases to be installed automatically.",
                    "Pin exact versions in a lockfile and update through reviewed dependency PRs.",
                    confidence="certain",
                    owasp="A06:2021",
                )
            )
    return {
        "findings": findings,
        "summary": f"Manifest review examined {len(packages)} package entr(ies) from {manifest} and produced {len(findings)} finding(s).",
        "details": {
            "manifest": manifest,
            "package_count": len(packages),
            "packages": packages[:120],
            "note": "Versions and pinning were reviewed locally. No online CVE lookup was performed; run pip-audit or npm audit in CI for advisory matching.",
        },
    }


# ---------------------------------------------------------------------------
# Incident triage
# ---------------------------------------------------------------------------
_IP_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_DOMAIN_RE = re.compile(r"\b(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\b", re.I)
_TIMESTAMP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b")
_SUSPICIOUS_RE = re.compile(
    r"(?i)failed|denied|unauthori[sz]ed|forbidden|invalid password|login fail|brute|scan|exploit|malware|"
    r"ransom|phish|beacon|exfil|powershell|base64|sql injection|traversal|privilege|persistence|lateral"
)


def analyze_incident(text: str) -> dict[str, Any]:
    source = (text or "")[:MAX_INPUT_CHARS]
    lines = [line.strip() for line in source.splitlines() if line.strip()]
    ips = sorted({ip for ip in _IP_RE.findall(source) if _valid_ip(ip)})
    domains = sorted({d.lower() for d in _DOMAIN_RE.findall(source) if not _IP_RE.match(d)})[:40]
    timestamps = _TIMESTAMP_RE.findall(source)[:60]
    suspicious = [line for line in lines if _SUSPICIOUS_RE.search(line)][:40]
    findings: list[dict[str, Any]] = []
    if len(suspicious) >= 3:
        findings.append(
            _finding(
                "incident-suspicious-lines",
                "Multiple suspicious log events detected",
                "medium",
                "provided log excerpt",
                f"{len(suspicious)} matching lines (first: {suspicious[0][:120]})",
                "Repeated authentication, authorization or scanning indicators may represent an attack attempt or misconfiguration.",
                "Preserve the full logs, correlate events by source IP and account, and verify whether any attempt succeeded.",
                confidence="possible",
                owasp="A09:2021",
            )
        )
    if any(re.search(r"(?i)login fail|failed password|invalid password|authentication fail", line) for line in lines):
        findings.append(
            _finding(
                "incident-auth-failures",
                "Authentication failures observed",
                "medium",
                "provided log excerpt",
                "Authentication failure events present",
                "Repeated failures may indicate credential stuffing or brute force.",
                "Rate-limit the source, review successful logins from the same source, and reset affected credentials.",
                confidence="possible",
                owasp="A07:2021",
            )
        )
    if any(re.search(r"(?i)success|accepted|authenticated", line) and re.search(r"(?i)after .*fail", line) for line in lines):
        findings.append(
            _finding(
                "incident-possible-compromise",
                "Failure followed by success pattern",
                "high",
                "provided log excerpt",
                "Possible authentication success after failures",
                "An attacker may have guessed credentials successfully.",
                "Treat the account as potentially compromised: revoke sessions, reset credentials and review actions taken.",
                confidence="possible",
                owasp="A07:2021",
            )
        )
    return {
        "findings": findings,
        "summary": f"Incident triage parsed {len(lines)} log line(s), {len(ips)} IP(s), {len(domains)} domain(s) and {len(timestamps)} timestamp(s).",
        "details": {
            "line_count": len(lines),
            "ips": ips[:40],
            "domains": domains,
            "timestamps": timestamps[:20],
            "suspicious_lines": [redact(line, 180) for line in suspicious[:15]],
            "triage_checklist": [
                "Preserve original logs and record the collection time.",
                "Scope the incident: affected accounts, hosts, and data.",
                "Determine whether any suspicious attempt succeeded.",
                "Contain affected sessions and rotate credentials.",
                "Document the timeline and notify stakeholders as required.",
            ],
            "note": "Heuristic triage of supplied log text only. No external enrichment or host access was performed.",
        },
    }


def _valid_ip(value: str) -> bool:
    try:
        return ipaddress.ip_address(value) is not None
    except ValueError:
        return False


# ---------------------------------------------------------------------------
# Threat intelligence & planning
# ---------------------------------------------------------------------------
_HASH_RE = re.compile(r"\b(?:[a-f0-9]{64}|[a-f0-9]{40}|[a-f0-9]{32})\b", re.I)
_CVE_RE = re.compile(r"\bCVE-\d{4}-\d{4,7}\b", re.I)


def analyze_threat_intel(text: str) -> dict[str, Any]:
    source = (text or "")[:MAX_INPUT_CHARS]
    indicators = {
        "ips": sorted({ip for ip in _IP_RE.findall(source) if _valid_ip(ip)})[:40],
        "domains": sorted({d.lower() for d in _DOMAIN_RE.findall(source) if not _IP_RE.match(d)})[:40],
        "hashes": sorted({h.lower() for h in _HASH_RE.findall(source)})[:40],
        "cves": sorted({c.upper() for c in _CVE_RE.findall(source)})[:40],
    }
    findings: list[dict[str, Any]] = []
    if indicators["cves"]:
        findings.append(
            _finding(
                "intel-cve-references",
                "CVE identifiers supplied for review",
                "info",
                "provided intelligence text",
                ", ".join(indicators["cves"][:6]),
                "CVE references should be matched against your actual asset inventory and vendor advisories.",
                "Confirm whether affected versions are deployed, then prioritize patch or mitigation by exposure.",
                confidence="possible",
                owasp="A06:2021",
            )
        )
    count = sum(len(v) for v in indicators.values())
    return {
        "findings": findings,
        "summary": f"Threat-intelligence review extracted {count} indicator(s) from the supplied text.",
        "details": {
            "indicators": indicators,
            "guidance": [
                "Validate indicators against trusted feeds before blocking; this workspace did not query external reputation services.",
                "Prefer blocking by behaviour and authentication controls over static IP lists.",
                "For suspected phishing, preserve headers and report to the relevant provider or CERT.",
            ],
        },
    }


def architecture_review(text: str) -> dict[str, Any]:
    controls = [
        ("Authentication", "Central identity, MFA/passkeys, session revocation and least-privilege roles."),
        ("Authorization", "Server-side ownership checks and deny-by-default tenant scoping on every object read/write."),
        ("Input handling", "Schema validation, output encoding, SSRF allowlists and parameterized queries."),
        ("Secrets", "Secret manager with rotation, no secrets in source, logs or frontend bundles."),
        ("Data protection", "TLS in transit, encryption at rest, retention limits and PII minimization."),
        ("Auditability", "Append-only audit events for auth, admin, billing and data access."),
        ("Resilience", "Rate limits, backups with restore drills, and tested incident response."),
        ("Dependencies", "Pinned lockfiles, SBOM, advisory scanning and reviewable update flow."),
    ]
    return {
        "findings": [],
        "summary": "Architecture review framework prepared. Use the checklist with your system description and answer each control explicitly.",
        "details": {
            "framework": "STRIDE-aligned control checklist",
            "controls": [{"control": name, "expectation": detail} for name, detail in controls],
            "note": "This checklist is a starting point; pair it with a diagram and data-flow review for the actual system.",
        },
    }


def monitoring_design(text: str) -> dict[str, Any]:
    plan = {
        "log_sources": [
            "Authentication service: success/failure, MFA challenge, lockout, source IP and user agent",
            "Application API: method, route, status, latency, actor, tenant and request id (never secrets)",
            "Admin and configuration changes: who changed which setting and when",
            "Database: slow queries, failed connections, privilege changes",
            "Infrastructure: container restarts, deploy events and egress anomalies",
        ],
        "detections": [
            {"name": "Credential attack", "signal": "Burst of authentication failures from one IP/account followed by a success", "severity": "high"},
            {"name": "Privilege abuse", "signal": "Owner/admin actions from a new device or unusual location", "severity": "high"},
            {"name": "Data exfiltration", "signal": "Unusual export volume or outbound transfer to an unknown destination", "severity": "high"},
            {"name": "Configuration drift", "signal": "Security flags toggled (debug, wildcard CORS, live billing/trading)", "severity": "medium"},
            {"name": "Dependency exposure", "signal": "New vulnerable package version detected in build", "severity": "medium"},
        ],
        "alert_routing": "Route high-severity detections to the owner with a runbook link; deduplicate and include a correlation id.",
        "retention": "Define retention per data class; redact secrets and personal data at ingestion; protect logs from tampering.",
    }
    return {
        "findings": [],
        "summary": "Monitoring and detection design drafted from the described environment.",
        "details": {"plan": plan, "note": "Implement log redaction before centralized shipping; never ship API keys or session tokens."},
    }


# ---------------------------------------------------------------------------
# Controlled security education / lab catalog
# ---------------------------------------------------------------------------
LAB_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "id": "lab-idor",
        "title": "IDOR in a local lab application",
        "category": "Web application",
        "difficulty": "beginner",
        "objective": "Identify missing object-level authorization in an intentionally vulnerable app and write the fix.",
        "environment": "Local Docker instance of OWASP Juice Shop or DVWA on an isolated network.",
        "methodology": [
            "Map objects and identifiers used by the app.",
            "Create two test accounts you own and compare object access.",
            "Document the request pair that proves missing authorization.",
            "Implement a server-side ownership check and add a regression test.",
        ],
        "defensive_lesson": "Authorization must be enforced server-side on every object lookup, not hidden in the UI.",
    },
    {
        "id": "lab-sqli",
        "title": "SQL injection fundamentals in a controlled lab",
        "category": "Web application",
        "difficulty": "beginner",
        "objective": "Understand how unsafely concatenated queries change SQL semantics, then remediate with parameterization.",
        "environment": "Local DVWA or PortSwigger Web Security Academy SQLi labs.",
        "methodology": [
            "Compare a parameterized query with a concatenated one in the lab source.",
            "Use the lab's own exercise to observe error and boolean behaviour.",
            "Rewrite the query with placeholders and verify the lab no longer accepts the probe.",
        ],
        "defensive_lesson": "Parameterized queries separate code from data; input filtering is only defense in depth.",
    },
    {
        "id": "lab-xss",
        "title": "Cross-site scripting and output encoding",
        "category": "Web application",
        "difficulty": "beginner",
        "objective": "Difference between reflected, stored and DOM XSS, and context-correct encoding.",
        "environment": "OWASP Juice Shop local instance and browser developer tools.",
        "methodology": [
            "Observe where user input is reflected in HTML, attributes and script contexts.",
            "Apply framework escaping or an allowlist sanitizer.",
            "Add Content-Security-Policy as defense in depth.",
        ],
        "defensive_lesson": "Encode for the exact output context and avoid unsanitized HTML sinks.",
    },
    {
        "id": "lab-ssrf",
        "title": "SSRF defense with destination allowlists",
        "category": "API security",
        "difficulty": "intermediate",
        "objective": "Learn why validating only the first URL is insufficient when redirects and DNS rebinding exist.",
        "environment": "Local mock web service and local-only metadata simulator; never point at real cloud metadata endpoints.",
        "methodology": [
            "Reproduce a redirect from an allowed host to a disallowed local destination in the lab.",
            "Implement per-hop validation, resolve-and-pin, and egress blocking.",
            "Write tests for redirect, alternate IP encodings and private ranges.",
        ],
        "defensive_lesson": "SSRF protection requires validating every hop and blocking private/link-local destinations at the network layer.",
    },
    {
        "id": "lab-auth-session",
        "title": "Session and authentication review",
        "category": "Authentication",
        "difficulty": "intermediate",
        "objective": "Evaluate cookie flags, session rotation, CSRF defenses and logout revocation in a local lab.",
        "environment": "A local development instance you control.",
        "methodology": [
            "Inspect Set-Cookie attributes and session lifetimes.",
            "Verify session rotation at login and revocation at logout.",
            "Test CSRF tokens for session binding and SameSite behavior.",
        ],
        "defensive_lesson": "Session security is a set of invariants, not a single cookie flag.",
    },
    {
        "id": "lab-recon-docker",
        "title": "Network reconnaissance in an isolated Docker network",
        "category": "Network",
        "difficulty": "beginner",
        "objective": "Practice structured discovery methodology against containers you own on a private bridge network.",
        "environment": "Docker Compose network with deliberately vulnerable services and no external routing.",
        "methodology": [
            "Record scope and rules of engagement before starting.",
            "Enumerate hosts and services at a conservative rate.",
            "Map findings to remediation and verify the fix.",
        ],
        "defensive_lesson": "Scope discipline and rate limiting are part of professional methodology.",
    },
    {
        "id": "lab-log-triage",
        "title": "Incident log triage tabletop",
        "category": "Blue team",
        "difficulty": "beginner",
        "objective": "Build a timeline from sample authentication and web logs and decide containment actions.",
        "environment": "Synthetic log dataset supplied by the workspace; no real hosts.",
        "methodology": [
            "Extract timestamps, source IPs, accounts and status codes.",
            "Identify failure-then-success patterns and scope affected accounts.",
            "Write containment, eradication and recovery steps.",
        ],
        "defensive_lesson": "Fast triage depends on centralized, redacted and time-synchronized logs.",
    },
    {
        "id": "lab-threat-model",
        "title": "Threat modeling with STRIDE",
        "category": "Architecture",
        "difficulty": "beginner",
        "objective": "Model a simple web application and enumerate threats per trust boundary.",
        "environment": "Whiteboard or text description of the AgentForge architecture.",
        "methodology": [
            "Draw components, data flows and trust boundaries.",
            "Apply STRIDE per boundary and record mitigations.",
            "Prioritize by impact and likelihood; add abuse cases to tests.",
        ],
        "defensive_lesson": "Threat modeling finds design flaws that scanners cannot.",
    },
)


def lab_guidance(text: str) -> dict[str, Any]:
    lowered = (text or "").lower()
    matches = [
        lab
        for lab in LAB_CATALOG
        if lab["id"].split("-", 1)[-1] in lowered
        or any(word in lowered for word in lab["title"].lower().split() if len(word) > 3)
        or lab["category"].lower() in lowered
    ]
    selected = matches if matches else []
    return {
        "findings": [],
        "summary": (
            f"Matched {len(selected)} controlled lab exercise(s). All exercises use intentionally vulnerable local environments you own."
            if selected
            else f"The lab catalog contains {len(LAB_CATALOG)} controlled exercises. Choose one to see methodology and safety notes."
        ),
        "details": {
            "labs": list(selected) if selected else list(LAB_CATALOG),
            "safety_policy": [
                "Only test systems you own or have written authorization to test.",
                "Use isolated local labs (for example OWASP Juice Shop, DVWA, PortSwigger Academy, or an isolated Docker network).",
                "OMONUX CYBER will not run arbitrary-target exploitation or active scanning from this chat.",
            ],
        },
    }


# ---------------------------------------------------------------------------
# Intent classification and deterministic planning
# ---------------------------------------------------------------------------
INTENTS = (
    "code_review",
    "config_review",
    "dependency_analysis",
    "architecture_review",
    "threat_intel",
    "incident_support",
    "monitoring_design",
    "lab_training",
    "general_question",
)


def classify_intent(text: str) -> tuple[str, float]:
    lowered = (text or "").lower()
    code_like = bool(re.search(r"```|\bdef \w+\(|\bfunction \w+\(|\bimport \w+|\bfrom \w+ import |\bclass \w+", text or ""))
    if re.search(r"\b(incident|breach|compromis|ransomware|forensic|suspicious (?:login|activity)|unauthori[sz]ed access|log excerpt|logs?)\b", lowered):
        return "incident_support", 0.85
    if re.search(r"\b(dependenc|requirements\.txt|package\.json|lockfile|pip-audit|npm audit|supply[ -]chain|outdated package|library version)\b", lowered):
        return "dependency_analysis", 0.85
    if re.search(r"\b(config|configuration|\.env|environment variable|hardening|misconfigur|security header|nginx|settings review|posture)\b", lowered):
        if not (code_like and re.search(r"\b(review|audit|vulnerab|static)\b", lowered) and "config" not in lowered):
            return "config_review", 0.82
    if code_like or re.search(r"\b(code review|review (?:this|my) code|source[ -]code|static analysis|sast|audit (?:this|my) (?:code|repo|function)|vulnerabilit\w* in (?:this|the) code)\b", lowered):
        return "code_review", 0.88
    if re.search(r"\b(architecture|threat model|stride|design review|trust boundar)\b", lowered):
        return "architecture_review", 0.8
    if re.search(r"\b(threat intel|indicator|ioc|malware|phishing domain|reputation|cve-\d|apt group)\b", lowered):
        return "threat_intel", 0.8
    if re.search(r"\b(monitor\w*|siem|alerting|detection rule|observability|log strategy|logging plan)\b", lowered):
        return "monitoring_design", 0.8
    if re.search(r"\b(ctf|capture the flag|lab|juice shop|dvwa|portswigger|hackthebox|tryhackme|pentest|penetration test|exploit|attack surface|methodology|red team|ethical hack|vulnerability reproduc|training exercise)\b", lowered):
        return "lab_training", 0.78
    if re.search(r"\b(review|audit|analy[sz]e|assess|check|scan|inspect)\b", lowered) and code_like:
        return "code_review", 0.7
    return "general_question", 0.5


def deterministic_plan(intent: str, objective: str) -> dict[str, Any]:
    catalog: dict[str, dict[str, Any]] = {
        "code_review": {
            "title": "Static source-code security review",
            "summary": "Review supplied source text with a defensive pattern ruleset.",
            "approach": "Inspect code patterns associated with credential exposure, injection, unsafe deserialization and TLS weaknesses, then explain each finding with a remediation.",
            "steps": [
                {"title": "Normalize and bound supplied source", "tool": "input-normalizer"},
                {"title": "Run defensive static ruleset", "tool": "static-code-review"},
                {"title": "Redact evidence and generate report", "tool": "report-writer"},
            ],
            "tools": ["static-code-review", "report-writer"],
        },
        "config_review": {
            "title": "Configuration security review",
            "summary": "Review configuration text or the workspace's local posture flags without reading secret values.",
            "approach": "Check cookie security, debug flags, CORS, secret placeholders, TLS and live-money flags; report only status, never secret values.",
            "steps": [
                {"title": "Select supplied configuration or local posture", "tool": "input-normalizer"},
                {"title": "Evaluate defensive configuration checks", "tool": "config-posture-review"},
                {"title": "Generate remediation report", "tool": "report-writer"},
            ],
            "tools": ["config-posture-review", "report-writer"],
        },
        "dependency_analysis": {
            "title": "Dependency and supply-chain review",
            "summary": "Inspect dependency manifest pinning, ranges, URL sources and repository options.",
            "approach": "Parse requirement or package manifest text and flag unpinned, ranged, URL-based or insecure-index dependencies; recommend audit commands for CVE matching.",
            "steps": [
                {"title": "Parse dependency manifest", "tool": "dependency-manifest-review"},
                {"title": "Evaluate pinning and provenance", "tool": "dependency-manifest-review"},
                {"title": "Generate report", "tool": "report-writer"},
            ],
            "tools": ["dependency-manifest-review", "report-writer"],
        },
        "architecture_review": {
            "title": "Security architecture review",
            "summary": "Prepare a control checklist and remediation priorities.",
            "approach": "Assess authentication, authorization, input handling, secrets, data protection, auditability and resilience using the supplied description.",
            "steps": [
                {"title": "Map stated architecture to control checklist", "tool": "architecture-checklist"},
                {"title": "Generate prioritized report", "tool": "report-writer"},
            ],
            "tools": ["architecture-checklist", "report-writer"],
        },
        "threat_intel": {
            "title": "Threat-intelligence and indicator review",
            "summary": "Extract indicators and provide safe validation guidance.",
            "approach": "Extract IPs, domains, hashes and CVE references, then explain validation and prioritization without querying external systems.",
            "steps": [
                {"title": "Extract indicators from supplied text", "tool": "threat-intel-enrichment"},
                {"title": "Generate guidance report", "tool": "report-writer"},
            ],
            "tools": ["threat-intel-enrichment", "report-writer"],
        },
        "incident_support": {
            "title": "Incident investigation support",
            "summary": "Triage supplied log excerpts and produce a timeline and checklist.",
            "approach": "Extract timestamps, addresses and suspicious events; flag possible failure-then-success patterns and propose containment steps.",
            "steps": [
                {"title": "Parse log excerpt indicators", "tool": "incident-log-triage"},
                {"title": "Identify suspicious sequences", "tool": "incident-log-triage"},
                {"title": "Generate triage report", "tool": "report-writer"},
            ],
            "tools": ["incident-log-triage", "report-writer"],
        },
        "monitoring_design": {
            "title": "Security monitoring design",
            "summary": "Draft log sources, detections and alert routing.",
            "approach": "Propose redacted log sources, high-value detections and response routing suitable for a small operational team.",
            "steps": [
                {"title": "Draft monitoring plan", "tool": "monitoring-plan"},
                {"title": "Generate report", "tool": "report-writer"},
            ],
            "tools": ["monitoring-plan", "report-writer"],
        },
        "lab_training": {
            "title": "Controlled security lab guidance",
            "summary": "Select authorized, isolated lab exercises and methodology.",
            "approach": "Recommend local intentionally vulnerable environments, methodology and defensive lessons; no real target is contacted.",
            "steps": [
                {"title": "Match controlled lab exercise", "tool": "lab-guidance"},
                {"title": "Generate learning report", "tool": "report-writer"},
            ],
            "tools": ["lab-guidance", "report-writer"],
        },
        "general_question": {
            "title": "Cybersecurity guidance",
            "summary": "Answer the security question and identify supported next actions.",
            "approach": "Respond directly and, where useful, suggest a concrete analysis task.",
            "steps": [],
            "tools": [],
        },
    }
    plan = dict(catalog.get(intent, catalog["general_question"]))
    plan["intent"] = intent
    plan["objective_preview"] = _clip(objective, 200)
    return plan


def execute_intent(intent: str, text: str) -> dict[str, Any]:
    """Run the deterministic engine for one intent. Never performs network or shell I/O."""
    if intent == "code_review":
        return scan_code(text)
    if intent == "config_review":
        return scan_config(text)
    if intent == "dependency_analysis":
        return analyze_dependencies(text)
    if intent == "incident_support":
        return analyze_incident(text)
    if intent == "threat_intel":
        return analyze_threat_intel(text)
    if intent == "architecture_review":
        return architecture_review(text)
    if intent == "monitoring_design":
        return monitoring_design(text)
    if intent == "lab_training":
        return lab_guidance(text)
    return {"findings": [], "summary": "No deterministic analysis was required for this request.", "details": {}}


def build_report(
    *,
    intent: str,
    objective: str,
    plan: dict[str, Any],
    findings: list[dict[str, Any]],
    details: dict[str, Any],
    summary: str,
    provider: str = "",
    generated_at: str = "",
) -> dict[str, Any]:
    severity = max_severity(findings)
    counts = severity_counts(findings)
    title = str(plan.get("title") or "OMONUX CYBER report")
    playbook_id = plan.get("playbook_id") or ""
    lines = [
        f"# {title}",
        "",
        f"- Generated: {generated_at}",
        f"- Intent: {intent}",
        f"- Overall severity: {severity.upper()}",
        f"- Findings: {len(findings)} (critical {counts['critical']}, high {counts['high']}, medium {counts['medium']}, low {counts['low']})",
        f"- Analysis engine: {provider or 'deterministic local engine'}",
    ]
    if playbook_id:
        lines.append(f"- Playbook: {playbook_id}")
    if isinstance(plan.get("agents"), list) and plan.get("agents"):
        lines.append("- Specialist agents: " + ", ".join(str(a) for a in plan["agents"]))
    lines.extend(
        [
            "",
            "## Objective",
            "",
            redact(objective, 2000),
            "",
            "## Approach",
            "",
            str(plan.get("approach") or ""),
            "",
            "## Summary",
            "",
            summary,
            "",
        ]
    )
    coverage = details.get("coverage") if isinstance(details, dict) else None
    if isinstance(coverage, dict):
        lines.extend(
            [
                "## Coverage",
                "",
                f"- Stages completed: {coverage.get('stages_completed', 0)}/{coverage.get('stages_planned', 0)} (failed {coverage.get('stages_failed', 0)})",
                f"- Evidence size: {coverage.get('input_chars', 0)} character(s), {coverage.get('input_lines', 0)} line(s)",
                f"- Rules evaluated: {coverage.get('rules_evaluated', 0)}",
                f"- Findings: {coverage.get('findings_raw', 0)} raw → {coverage.get('findings_reported', 0)} unique ({coverage.get('findings_deduplicated', 0)} deduplicated)",
            ]
        )
        limitations = coverage.get("limitations")
        if isinstance(limitations, list):
            for item in limitations:
                lines.append(f"- Limitation: {item}")
        lines.append("")
    events = details.get("agent_events") if isinstance(details, dict) else None
    if isinstance(events, list) and events:
        lines.extend(["## Agent transcript", ""])
        for event in events[:20]:
            lines.append(
                f"- {event.get('seq', '')}. **{event.get('agent', 'agent')}** ({event.get('role', 'specialist')}) — "
                f"{event.get('action', '')} [{event.get('status', 'completed')}]: {event.get('detail', '')}"
            )
        lines.append("")
    lines.extend(["## Findings", ""])
    if not findings:
        lines.append("No findings were produced by the executed checks. This does not prove the absence of vulnerabilities.")
    for index, finding in enumerate(findings, start=1):
        lines.extend(
            [
                f"### {index}. [{finding.get('severity', 'info').upper()}] {finding.get('title', 'Finding')}",
                "",
                f"- Location: {finding.get('location', 'n/a')}",
                f"- Confidence: {finding.get('confidence', 'possible')}",
            ]
        )
        if finding.get("risk_score") is not None:
            lines.append(f"- Risk score: {finding.get('risk_score')}/100")
        if finding.get("fingerprint"):
            lines.append(f"- Fingerprint: `{finding.get('fingerprint')}`")
        lines.extend(
            [
                f"- Evidence: `{str(finding.get('evidence', '')).replace('`', '')}`",
                f"- Explanation: {finding.get('explanation', '')}",
                f"- Remediation: {finding.get('remediation', '')}",
            ]
        )
        if finding.get("owasp"):
            lines.append(f"- OWASP Top 10: {finding['owasp']}")
        lines.append("")
    notes = details.get("note") if isinstance(details, dict) else None
    if notes:
        lines.extend(["## Scope and limitations", "", str(notes), ""])
    if isinstance(details, dict):
        checks = details.get("checks")
        if isinstance(checks, list) and checks:
            lines.extend(["## Configuration checks", ""])
            for check in checks:
                lines.append(f"- {str(check.get('check', '')).replace('_', ' ')}: {str(check.get('status', '')).upper()} — {check.get('detail', '')}")
            lines.append("")
        labs = details.get("labs")
        if isinstance(labs, list) and labs:
            lines.extend(["## Lab exercises", ""])
            for lab in labs:
                lines.extend(
                    [
                        f"### {lab.get('title')}",
                        "",
                        f"- Category: {lab.get('category')} · Difficulty: {lab.get('difficulty')}",
                        f"- Environment: {lab.get('environment')}",
                        f"- Objective: {lab.get('objective')}",
                        "- Methodology: " + "; ".join(lab.get("methodology") or []),
                        f"- Defensive lesson: {lab.get('defensive_lesson')}",
                        "",
                    ]
                )
    lines.extend(
        [
            "## Limitations",
            "",
            "OMONUX CYBER performed local, defensive analysis only. It did not scan, probe or modify any external system. Pattern-based checks are not a substitute for manual review or an authorized penetration test.",
            "",
        ]
    )
    return {
        "title": title,
        "severity": severity,
        "counts": counts,
        "summary": summary,
        "body": "\n".join(lines),
    }
