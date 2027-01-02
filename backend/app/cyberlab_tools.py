"""OMONUX CyberLab tool registry.

This module is the single source of truth for what CyberLab is allowed to run.
The AI plans and explains; the deterministic controls in this file decide what
is permitted. Every tool declares:

* ``executor``      -- ``internal`` (pure Python, always available), ``cli``
                       (needs a local/Kali binary) or ``bridge`` (needs Kali).
* ``active_probe``  -- True when the tool sends packets that reach the target.
* ``destructive``   -- True when the tool could degrade the target. CyberLab
                       refuses destructive tools unless a target explicitly
                       allows exploitation.
* ``requires_authorization`` -- True when the target must be authorized first.

Tools that would import credential theft, spyware, remote device compromise,
unauthorized account access, destructive flooding or real-world identity bypass
from the legacy Ghostlink / Hydra12 projects are deliberately absent; see
``EXCLUDED_LEGACY_CAPABILITIES`` for the audited list and the safe replacement.
"""
from __future__ import annotations

import os
import shutil
from dataclasses import asdict, dataclass, field
from typing import Any

from .cyberlab_schema import new_id, stamp

EXECUTOR_INTERNAL = "internal"
EXECUTOR_CLI = "cli"
EXECUTOR_BRIDGE = "bridge"

CATEGORY_RECON = "reconnaissance"
CATEGORY_WEB = "web-application"
CATEGORY_API = "api-security"
CATEGORY_NETWORK = "network"
CATEGORY_CLOUD = "cloud"
CATEGORY_AUTH = "authentication"
CATEGORY_INTEL = "threat-intelligence"
CATEGORY_LAB = "laboratory"


@dataclass(frozen=True)
class ToolSpec:
    slug: str
    name: str
    category: str
    description: str
    executor: str
    command_template: str = ""
    requires_target: bool = True
    requires_authorization: bool = False
    active_probe: bool = False
    destructive: bool = False
    needs_kali: bool = False
    default_timeout_seconds: int = 120
    max_timeout_seconds: int = 900
    owasp_controls: tuple[str, ...] = ()
    binary: str = ""
    arguments: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    def public(self, availability: dict[str, Any] | None = None) -> dict[str, Any]:
        data = asdict(self)
        data["owasp_controls"] = list(self.owasp_controls)
        data["arguments"] = list(self.arguments)
        data["tags"] = list(self.tags)
        if availability is not None:
            data["availability"] = availability
        return data


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
TOOLS: tuple[ToolSpec, ...] = (
    # --- Reconnaissance -----------------------------------------------------
    ToolSpec(
        slug="dns-recon",
        name="DNS Reconnaissance",
        category=CATEGORY_RECON,
        description="Resolve A/AAAA/MX/NS/TXT/CAA records for an authorized domain and record the mail-auth posture.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=False,
        owasp_controls=(),
        tags=("passive", "dns", "domain"),
    ),
    ToolSpec(
        slug="tls-certificate-analysis",
        name="TLS Certificate Analysis",
        category=CATEGORY_RECON,
        description="Inspect the presented certificate chain: issuer, validity window, protocol and cipher negotiated.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A02:2021", "A05:2021"),
        tags=("tls", "certificate", "https"),
    ),
    ToolSpec(
        slug="http-security-headers",
        name="HTTP Security Header Analysis",
        category=CATEGORY_WEB,
        description="Fetch one page and evaluate CSP, HSTS, X-Frame-Options, X-Content-Type-Options, Referrer-Policy and Permissions-Policy.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A05:2021",),
        tags=("headers", "baseline"),
    ),
    ToolSpec(
        slug="whatweb",
        name="WhatWeb Fingerprinting",
        category=CATEGORY_RECON,
        description="Identify web technologies, frameworks and server versions from response headers and markup.",
        executor=EXECUTOR_CLI,
        command_template="whatweb --no-errors --max-threads=2 --timeout=10 {target}",
        binary="whatweb",
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A05:2021",),
        tags=("fingerprint", "technology"),
    ),
    ToolSpec(
        slug="subfinder",
        name="Subfinder Asset Discovery",
        category=CATEGORY_RECON,
        description="Passive subdomain enumeration from certificate transparency and public sources. No packets reach the target.",
        executor=EXECUTOR_BRIDGE,
        command_template="subfinder -silent -d {domain} -timeout 60",
        binary="subfinder",
        requires_authorization=True,
        active_probe=False,
        needs_kali=True,
        owasp_controls=(),
        tags=("passive", "subdomain", "asset-discovery"),
    ),
    ToolSpec(
        slug="httpx-inventory",
        name="httpx HTTP Service Inventory",
        category=CATEGORY_RECON,
        description="Probe a host list for live HTTP services and record status codes, titles and technologies.",
        executor=EXECUTOR_BRIDGE,
        command_template="httpx -silent -follow-redirects -status-code -title -tech-detect -timeout 8 -rate-limit 50 {input}",
        binary="httpx",
        requires_authorization=True,
        active_probe=True,
        needs_kali=True,
        owasp_controls=(),
        tags=("inventory", "http", "service-discovery"),
    ),
    ToolSpec(
        slug="nmap-authorized-inventory",
        name="Nmap Authorized Inventory",
        category=CATEGORY_NETWORK,
        description="TCP SYN/connect service inventory against authorized hosts. Version detection only; no aggressive timing or flood.",
        executor=EXECUTOR_CLI,
        command_template="nmap -Pn -sT -T3 --top-ports 100 -sV --version-light --open -oX - {target}",
        binary="nmap",
        requires_authorization=True,
        active_probe=True,
        default_timeout_seconds=300,
        max_timeout_seconds=1800,
        owasp_controls=("A05:2021",),
        tags=("network", "ports", "inventory"),
    ),
    # --- Web application ----------------------------------------------------
    ToolSpec(
        slug="nikto-approved-assessment",
        name="Nikto Approved Web Assessment",
        category=CATEGORY_WEB,
        description="Server misconfiguration and dangerous-file assessment at a conservative rate.",
        executor=EXECUTOR_CLI,
        command_template="nikto -h {target} -C all -maxtime 300 -nointeractive -Format json -o {output}",
        binary="nikto",
        requires_authorization=True,
        active_probe=True,
        default_timeout_seconds=360,
        max_timeout_seconds=1800,
        owasp_controls=("A01:2021", "A05:2021"),
        tags=("web", "misconfiguration"),
    ),
    ToolSpec(
        slug="nuclei-templates",
        name="Nuclei Authorized Templates",
        category=CATEGORY_WEB,
        description="Run curated, non-destructive exposure and misconfiguration templates against an authorized target.",
        executor=EXECUTOR_BRIDGE,
        command_template="nuclei -u {target} -severity low,medium,high,critical -rate-limit 20 -concurrency 5 -timeout 10 -exclude-tags intrusive,dos -jsonl -o {output}",
        binary="nuclei",
        requires_authorization=True,
        active_probe=True,
        needs_kali=True,
        default_timeout_seconds=300,
        max_timeout_seconds=1800,
        owasp_controls=("A01:2021", "A02:2021", "A05:2021", "A06:2021"),
        tags=("vulnerability", "templates", "scanner"),
    ),
    ToolSpec(
        slug="owasp-zap-baseline",
        name="OWASP ZAP Baseline Scan",
        category=CATEGORY_WEB,
        description="Controlled passive-plus-active baseline scan. Active rules only; no fuzzing, no denial-of-service tags.",
        executor=EXECUTOR_BRIDGE,
        command_template="zap-baseline.py -t {target} -J {output} -I -r {output}.html -config 'scanner.sparkoptions.defaultfailexception=false'",
        binary="zap.sh",
        requires_authorization=True,
        active_probe=True,
        needs_kali=True,
        default_timeout_seconds=600,
        max_timeout_seconds=3600,
        owasp_controls=("A01:2021", "A03:2021", "A05:2021", "A06:2021"),
        tags=("web", "dast", "zap"),
    ),
    ToolSpec(
        slug="directory-exposure-sweep",
        name="Directory Exposure Sweep",
        category=CATEGORY_WEB,
        description="Request a small, curated list of sensitive paths and report only confirmed non-404 exposures.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        default_timeout_seconds=180,
        owasp_controls=("A01:2021", "A05:2021"),
        tags=("web", "exposure", "paths"),
    ),
    ToolSpec(
        slug="cookie-flag-audit",
        name="Cookie Flag Audit",
        category=CATEGORY_WEB,
        description="Evaluate Set-Cookie attributes for Secure, HttpOnly, SameSite and expiry hygiene.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A02:2021", "A05:2021"),
        tags=("cookies", "session"),
    ),
    # --- API security -------------------------------------------------------
    ToolSpec(
        slug="api-auth-testing",
        name="API Authentication Testing",
        category=CATEGORY_API,
        description="Confirm that protected endpoints actually reject missing, malformed and expired credentials.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A01:2021", "A07:2021"),
        tags=("api", "authentication", "authorization"),
    ),
    ToolSpec(
        slug="api-authorization-testing",
        name="API Authorization Testing",
        category=CATEGORY_API,
        description="Compare responses across identity levels to detect broken object-level authorization.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A01:2021",),
        tags=("api", "authorization", "broken-object-level"),
    ),
    ToolSpec(
        slug="cors-misconfiguration",
        name="CORS Misconfiguration Check",
        category=CATEGORY_API,
        description="Send crafted Origin headers and detect reflected wildcards or credential-bearing permissive CORS.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A05:2021",),
        tags=("api", "cors", "origin"),
    ),
    ToolSpec(
        slug="openapi-exposure",
        name="OpenAPI / Schema Exposure",
        category=CATEGORY_API,
        description="Detect publicly reachable API schema documents and debug endpoints that leak internals.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A01:2021", "A05:2021"),
        tags=("api", "schema", "exposure"),
    ),
    # --- Network ------------------------------------------------------------
    ToolSpec(
        slug="network-service-inventory",
        name="Network Service Inventory",
        category=CATEGORY_NETWORK,
        description="Passive and low-rate inventory of authorized hosts and their exposed services.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A05:2021",),
        tags=("network", "inventory"),
    ),
    # --- Cloud --------------------------------------------------------------
    ToolSpec(
        slug="cloud-exposure-scan",
        name="Cloud Exposure Scan",
        category=CATEGORY_CLOUD,
        description="Detect publicly reachable cloud metadata endpoints, bucket listings and exposed storage endpoints.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A01:2021", "A05:2021"),
        tags=("cloud", "exposure", "metadata"),
    ),
    ToolSpec(
        slug="secret-exposure-scan",
        name="Secret Exposure Scan",
        category=CATEGORY_CLOUD,
        description="Scan authorized repository content for leaked credentials using curated regular expressions.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=False,
        owasp_controls=("A02:2021", "A05:2021"),
        tags=("secrets", "credentials", "defensive"),
    ),
    # --- Authentication -----------------------------------------------------
    ToolSpec(
        slug="authentication-posture",
        name="Authentication Posture Review",
        category=CATEGORY_AUTH,
        description="Assess login flow hygiene: rate limiting, generic errors, session fixation and credential in URL.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=True,
        owasp_controls=("A04:2021", "A07:2021"),
        tags=("authentication", "session"),
    ),
    # --- Threat intelligence ------------------------------------------------
    ToolSpec(
        slug="url-reputation",
        name="URL Reputation and Phishing Detection",
        category=CATEGORY_INTEL,
        description="Score a URL for phishing indicators: homographs, punycode, IP literals, excessive subdomains, suspicious TLDs.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=False,
        active_probe=False,
        owasp_controls=("A07:2021",),
        tags=("phishing", "url", "reputation"),
    ),
    ToolSpec(
        slug="dependency-vulnerability-check",
        name="Dependency and Configuration Vulnerability Check",
        category=CATEGORY_CLOUD,
        description="Parse a dependency manifest and flag known-vulnerable version ranges and insecure configuration keys.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=False,
        active_probe=False,
        owasp_controls=("A06:2021", "A08:2021"),
        tags=("dependencies", "supply-chain", "configuration"),
    ),
    # --- Laboratory ---------------------------------------------------------
    ToolSpec(
        slug="facial-authentication-evaluation",
        name="Facial Authentication Evaluation",
        category=CATEGORY_LAB,
        description="Run synthetic-identity presentation-attack, liveness and replay-resistance trials and measure FAR/FRR/EER.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=False,
        active_probe=False,
        owasp_controls=("A07:2021",),
        tags=("laboratory", "biometrics", "synthetic"),
    ),
    ToolSpec(
        slug="exploit-reproduction-lab",
        name="Exploit Reproduction (Isolated Lab)",
        category=CATEGORY_LAB,
        description="Reproduce a confirmed finding safely inside the isolated lab. Never runs against production targets.",
        executor=EXECUTOR_INTERNAL,
        requires_authorization=True,
        active_probe=False,
        destructive=False,
        owasp_controls=("A03:2021",),
        tags=("laboratory", "reproduction", "isolated"),
    ),
)

TOOL_INDEX: dict[str, ToolSpec] = {tool.slug: tool for tool in TOOLS}

# ---------------------------------------------------------------------------
# Audited exclusions from the legacy projects
# ---------------------------------------------------------------------------
EXCLUDED_LEGACY_CAPABILITIES: tuple[dict[str, str], ...] = (
    {
        "legacy": "Ghostlink credential capture (server.py creds/upload/snap endpoints)",
        "why": "Collects usernames, passwords, files and camera frames from real visitors.",
        "replacement": "url-reputation and phishing-detection heuristics score a URL without contacting a victim.",
    },
    {
        "legacy": "Ghostlink remote shell / command queue (server.py cmd, shell_* endpoints)",
        "why": "An unrestricted remote shell on the visitor device is too much surface for a scanner.",
        "replacement": "The Kali bridge runs only allowlisted commands with timeouts and cancellation.",
    },
    {
        "legacy": "Hydra12 SlowlorisAgent and FloodAgent (agents/stress.py)",
        "why": "Holds sockets open and floods requests; can degrade or bring down a target.",
        "replacement": "Rate-limited, concurrency-capped probes. No denial-of-service tags are ever sent to Nuclei or ZAP.",
    },
    {
        "legacy": "Hydra12 AccountFloodAgent and AbuseAgent (agents/exploit.py)",
        "why": "Creates bulk accounts and hammers expensive endpoints, mutating real data.",
        "replacement": "Read-only assessments. Write operations require an explicit exploitation allowlist on the target.",
    },
    {
        "legacy": "Hydra12 zero_phish / phish payload JS (credential and session-token theft)",
        "why": "Steals live session tokens from real users.",
        "replacement": "Authentication-posture review inspects the login flow's defences instead of defeating them.",
    },
    {
        "legacy": "rbc-attack cpanel_brute.py password brute force",
        "why": "Unbounded credential guessing can lock accounts and hide in logs.",
        "replacement": "Authentication-posture review checks whether rate limiting exists, without exhausting it.",
    },
    {
        "legacy": "Facial identity verification bypass against real services",
        "why": "Defeating a real person's access control has real-world consequences.",
        "replacement": "The laboratory uses synthetic identities only and never touches a real verification service.",
    },
)

# ---------------------------------------------------------------------------
# Availability
# ---------------------------------------------------------------------------
def _binary_available(binary: str) -> bool:
    if not binary:
        return True
    return shutil.which(binary) is not None


def availability(tool: ToolSpec, kali_online: bool = False) -> dict[str, Any]:
    """Report whether this tool can really run right now. Never claims success."""
    if tool.executor == EXECUTOR_INTERNAL:
        return {"status": "available", "reason": "Implemented in the AgentForge backend; runs without external binaries."}
    if tool.executor == EXECUTOR_CLI:
        if _binary_available(tool.binary):
            return {"status": "available", "reason": f"`{tool.binary}` was found on this host."}
        return {
            "status": "unavailable",
            "reason": f"`{tool.binary}` is not installed on the AgentForge host. Install it, or route this tool through the Kali bridge.",
        }
    if tool.executor == EXECUTOR_BRIDGE:
        if kali_online:
            return {"status": "available", "reason": "The Kali execution bridge is online and can run this tool."}
        if _binary_available(tool.binary):
            return {"status": "available", "reason": f"`{tool.binary}` is installed locally; the Kali bridge is optional."}
        return {
            "status": "unavailable",
            "reason": f"Requires the Kali execution bridge or a local `{tool.binary}` install. Neither is connected.",
        }
    return {"status": "unavailable", "reason": "Unknown executor."}


def registry(kali_online: bool = False) -> list[dict[str, Any]]:
    return [tool.public(availability(tool, kali_online)) for tool in TOOLS]


def get(slug: str) -> ToolSpec | None:
    return TOOL_INDEX.get(slug)


def categories() -> list[dict[str, Any]]:
    grouped: dict[str, list[str]] = {}
    for tool in TOOLS:
        grouped.setdefault(tool.category, []).append(tool.slug)
    return [{"category": key, "count": len(value), "tools": value} for key, value in sorted(grouped.items())]


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------
def seed_tools() -> int:
    """Insert any registry entry that is missing. Existing rows are preserved."""
    from .cyberlab_schema import connection

    inserted = 0
    with connection() as conn:
        for tool in TOOLS:
            existing = conn.execute(
                "SELECT id FROM cyberlab_tools WHERE slug=?", (tool.slug,)
            ).fetchone()
            if existing:
                continue
            conn.execute(
                "INSERT INTO cyberlab_tools(id,slug,name,category,description,executor,command_template,"
                "requires_target,requires_authorization,active_probe,destructive,needs_kali,"
                "default_timeout_seconds,max_timeout_seconds,owasp_controls,created,updated)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id(),
                    tool.slug,
                    tool.name,
                    tool.category,
                    tool.description,
                    tool.executor,
                    tool.command_template,
                    int(tool.requires_target),
                    int(tool.requires_authorization),
                    int(tool.active_probe),
                    int(tool.destructive),
                    int(tool.needs_kali),
                    tool.default_timeout_seconds,
                    tool.max_timeout_seconds,
                    ",".join(tool.owasp_controls),
                    stamp(),
                    stamp(),
                ),
            )
            inserted += 1
    return inserted


def list_tools() -> list[dict[str, Any]]:
    from .cyberlab_schema import connection

    with connection() as conn:
        rows = conn.execute(
            "SELECT id,slug,name,category,description,executor,command_template,requires_target,"
            "requires_authorization,active_probe,destructive,needs_kali,default_timeout_seconds,"
            "max_timeout_seconds,owasp_controls FROM cyberlab_tools ORDER BY category,slug"
        ).fetchall()
    kali_online = False
    try:
        from .cyberlab_schema import read_state

        kali_online = bool(read_state().get("kali_bridge_enabled"))
    except Exception:
        kali_online = False
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["owasp_controls"] = [c for c in str(item.get("owasp_controls") or "").split(",") if c]
        spec = TOOL_INDEX.get(item["slug"])
        item["availability"] = availability(spec, kali_online) if spec else {"status": "unknown", "reason": "Not in the code registry."}
        result.append(item)
    return result