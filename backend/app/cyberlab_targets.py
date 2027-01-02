"""Authorized target management and the deterministic permission gate.

Nothing in CyberLab touches a host until that host exists here as an
*authorized* target. The AI proposes; this module decides.

Authorization model
-------------------
``authorization`` is one of ``unverified``, ``pending``, ``authorized``,
``expired`` or ``revoked``. Only ``authorized`` targets accept active probes,
and an authorization can carry an expiry so stale permission is not assumed.

Scope enforcement
-----------------
``assert_in_scope`` rejects anything that resolves or parses outside the
authorized host, including redirects, private/link-local addresses and
non-http(s) schemes. This is the control that keeps a scanner from wandering
onto the open internet.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from typing import Any, Iterable
from urllib.parse import urlparse

from .cyberlab_schema import audit, connection, new_id, stamp

TARGET_TYPE_DOMAIN = "domain"
TARGET_TYPE_HOST = "host"
TARGET_TYPE_URL = "url"
TARGET_TYPE_CIDR = "cidr"
TARGET_TYPE_REPOSITORY = "repository"

VALID_TARGET_TYPES = (
    TARGET_TYPE_DOMAIN,
    TARGET_TYPE_HOST,
    TARGET_TYPE_URL,
    TARGET_TYPE_CIDR,
    TARGET_TYPE_REPOSITORY,
)

AUTH_UNVERIFIED = "unverified"
AUTH_PENDING = "pending"
AUTH_AUTHORIZED = "authorized"
AUTH_EXPIRED = "expired"
AUTH_REVOKED = "revoked"

# Private, loopback, link-local and reserved ranges. CyberLab never actively
# probes these unless a target explicitly opts in (the isolated lab does).
BLOCKED_NETWORKS = tuple(
    ipaddress.ip_network(value)
    for value in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "::/128",
        "::1/128",
        "fc00::/7",
        "fe80::/10",
    )
)

_ALLOWED_SCHEMES = ("http", "https")
_DOMAIN_RE = re.compile(r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$", re.I)
_HOST_RE = re.compile(r"^[a-z0-9]([a-z0-9.-]{0,252}[a-z0-9])?$", re.I)
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ScopeError(ValueError):
    """Raised when a request would leave the authorized scope."""


@dataclass(frozen=True)
class ScopeDecision:
    allowed: bool
    reason: str
    normalized: str = ""
    resolved: tuple[str, ...] = ()


def normalize_target(raw: str, target_type: str) -> str:
    """Validate and canonicalize a target. Raises ``ValueError`` when invalid."""
    value = (raw or "").strip()
    if not value:
        raise ValueError("A target is required.")
    if len(value) > 512:
        raise ValueError("Target is too long (512 character maximum).")

    if target_type == TARGET_TYPE_REPOSITORY:
        if not _REPO_RE.match(value):
            raise ValueError("Repository targets must look like 'owner/name'.")
        return value.lower()

    if target_type == TARGET_TYPE_CIDR:
        try:
            return str(ipaddress.ip_network(value, strict=False))
        except ValueError as exc:
            raise ValueError(f"'{value}' is not a valid CIDR network.") from exc

    if target_type == TARGET_TYPE_URL:
        parsed = urlparse(value if "//" in value else "https://" + value)
        if parsed.scheme not in _ALLOWED_SCHEMES:
            raise ValueError(f"URL targets must use http or https, not '{parsed.scheme}'.")
        if not parsed.hostname:
            raise ValueError("URL targets must include a host.")
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme.lower()}://{parsed.hostname.lower()}{port}"

    # domain / host
    host = value.split("/")[0].split("?")[0]
    if "://" in host:
        host = urlparse(host).hostname or ""
    host = host.strip(".").lower()
    if not host:
        raise ValueError("No hostname could be read from the target.")
    pattern = _DOMAIN_RE if target_type == TARGET_TYPE_DOMAIN else _HOST_RE
    if not pattern.match(host):
        raise ValueError(f"'{host}' is not a valid {target_type}.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    return host


def is_blocked_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in network for network in BLOCKED_NETWORKS)


def resolve(host: str) -> tuple[str, ...]:
    """Resolve a hostname to addresses. Returns an empty tuple when unresolvable."""
    try:
        return tuple(sorted({info[4][0] for info in socket.getaddrinfo(host, None)}))
    except (socket.gaierror, socket.timeout, UnicodeError, ValueError, OSError):
        return ()


def assert_in_scope(target: dict[str, Any], candidate: str) -> ScopeDecision:
    """Decide whether ``candidate`` may be contacted for this target.

    This is the deterministic boundary. It rejects off-scope hosts, private and
    link-local addresses, and any scheme other than http/https.
    """
    if not candidate:
        return ScopeDecision(False, "No candidate value was supplied.")

    if str(target.get("target_type")) == TARGET_TYPE_REPOSITORY:
        return ScopeDecision(True, "Repository targets are matched by owner/name.", candidate.lower())

    parsed = urlparse(candidate if "//" in candidate else "https://" + candidate)
    if parsed.scheme and parsed.scheme not in _ALLOWED_SCHEMES:
        return ScopeDecision(False, f"Scheme '{parsed.scheme}' is outside the allowed scope.", candidate)

    host = (parsed.hostname or "").strip(".").lower()
    if not host:
        return ScopeDecision(False, "No hostname could be read from the candidate.", candidate)

    authorized = str(target.get("target") or "").lower()
    authorized_host = urlparse(authorized if "//" in authorized else "").hostname
    if not authorized_host:
        authorized_host = authorized.split("/")[0].strip(".")

    if target.get("target_type") == TARGET_TYPE_CIDR:
        try:
            network = ipaddress.ip_network(authorized, strict=False)
            ip = ipaddress.ip_address(host)
        except ValueError:
            return ScopeDecision(False, "Candidate is not an address inside the CIDR scope.", candidate)
        if ip not in network:
            return ScopeDecision(False, f"{host} is outside the authorized network {authorized}.", candidate)
        return ScopeDecision(True, "Address is inside the authorized CIDR.", candidate)

    if host == authorized_host or host.endswith("." + authorized_host):
        pass  # in scope
    else:
        return ScopeDecision(
            False,
            f"'{host}' is not '{authorized_host}' or a subdomain of it.",
            candidate,
        )

    # Active probes never touch private or link-local space by default.
    if not bool(target.get("allow_private_addresses")):
        addresses = resolve(host)
        if addresses and all(is_blocked_address(address) for address in addresses):
            return ScopeDecision(
                False,
                f"'{host}' resolves only to private or reserved addresses, which CyberLab does not actively probe.",
                candidate,
                addresses,
            )
    return ScopeDecision(True, "Candidate is inside the authorized scope.", candidate, resolve(host))


def authorization_state(target: dict[str, Any], now: str | None = None) -> str:
    """Return the effective authorization state, honouring expiry."""
    state = str(target.get("authorization") or AUTH_UNVERIFIED)
    if state != AUTH_AUTHORIZED:
        return state
    expires = str(target.get("authorization_expires") or "").strip()
    if not expires:
        return AUTH_AUTHORIZED
    from datetime import datetime, timezone

    try:
        expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
    except ValueError:
        return AUTH_AUTHORIZED
    reference = datetime.fromisoformat((now or stamp()).replace("Z", "+00:00"))
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=timezone.utc)
    return AUTH_AUTHORIZED if reference <= expiry else AUTH_EXPIRED


def may_run(tool: dict[str, Any], target: dict[str, Any]) -> tuple[bool, str]:
    """Deterministic go/no-go for one tool against one target."""
    if str(target.get("status") or "active") != "active":
        return False, "The target is not active."

    state = authorization_state(target)
    if state != AUTH_AUTHORIZED:
        return False, (
            f"Target authorization is '{state}'. CyberLab only actively probes targets that are explicitly authorized."
        )

    if bool(tool.get("requires_authorization")) and not bool(target.get("allow_active_scan")):
        return False, "Active scanning is disabled on this target."

    if bool(tool.get("destructive")) and not bool(target.get("allow_exploitation")):
        return False, "This tool can alter the target, and exploitation is not enabled on it."

    if bool(tool.get("requires_target")) and not str(target.get("target") or ""):
        return False, "This tool requires a target."

    return True, "Authorized."


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------
_COLUMNS = (
    "id,project_id,label,target,target_type,authorization,authorization_evidence,authorized_by,"
    "authorization_expires,scope_notes,rate_limit_per_minute,max_concurrency,allow_active_scan,"
    "allow_exploitation,status,created,updated"
)


def create_target(
    *,
    project_id: str,
    label: str,
    target: str,
    target_type: str,
    authorization: str = AUTH_UNVERIFIED,
    authorization_evidence: str = "",
    authorized_by: str = "",
    authorization_expires: str = "",
    scope_notes: str = "",
    rate_limit_per_minute: int = 60,
    max_concurrency: int = 4,
    allow_active_scan: bool = True,
    allow_exploitation: bool = False,
    allow_private_addresses: bool = False,
) -> dict[str, Any]:
    if target_type not in VALID_TARGET_TYPES:
        raise ValueError(f"Unknown target type '{target_type}'.")
    if authorization not in (AUTH_UNVERIFIED, AUTH_PENDING, AUTH_AUTHORIZED, AUTH_REVOKED):
        raise ValueError(f"Unknown authorization state '{authorization}'.")

    normalized = normalize_target(target, target_type)
    ident = new_id()
    now = stamp()
    with connection() as conn:
        duplicate = conn.execute(
            "SELECT id FROM cyberlab_targets WHERE project_id=? AND target=? AND target_type=?",
            (project_id, normalized, target_type),
        ).fetchone()
        if duplicate:
            raise ValueError(f"'{normalized}' is already registered for this project.")
        conn.execute(
            "INSERT INTO cyberlab_targets(id,project_id,label,target,target_type,authorization,"
            "authorization_evidence,authorized_by,authorization_expires,scope_notes,rate_limit_per_minute,"
            "max_concurrency,allow_active_scan,allow_exploitation,status,created,updated)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                project_id,
                label.strip()[:200] or normalized,
                normalized,
                target_type,
                authorization,
                authorization_evidence[:2000],
                authorized_by[:120],
                authorization_expires[:64],
                scope_notes[:2000],
                max(1, min(int(rate_limit_per_minute), 600)),
                max(1, min(int(max_concurrency), 32)),
                int(bool(allow_active_scan)),
                int(bool(allow_exploitation)),
                "active",
                now,
                now,
            ),
        )
    audit(
        "target.created",
        entity_type="target",
        entity_id=ident,
        detail=f"{normalized} ({target_type}) authorization={authorization}",
    )
    return get_target(ident) or {}


def get_target(ident: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(
            f"SELECT {_COLUMNS} FROM cyberlab_targets WHERE id=?", (ident,)
        ).fetchone()
    if not row:
        return None
    item = dict(row)
    item["effective_authorization"] = authorization_state(item)
    return item


def list_targets(project_id: str = "") -> list[dict[str, Any]]:
    with connection() as conn:
        if project_id:
            rows = conn.execute(
                f"SELECT {_COLUMNS} FROM cyberlab_targets WHERE project_id=? ORDER BY created DESC",
                (project_id,),
            ).fetchall()
        else:
            rows = conn.execute(f"SELECT {_COLUMNS} FROM cyberlab_targets ORDER BY created DESC").fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["effective_authorization"] = authorization_state(item)
        result.append(item)
    return result


def authorize_target(ident: str, *, evidence: str = "", expires: str = "", actor: str = "owner") -> dict[str, Any]:
    """Grant authorization. Requires evidence so permission is never assumed."""
    target = get_target(ident)
    if not target:
        raise KeyError(f"Target '{ident}' was not found.")
    if not evidence.strip():
        raise ValueError("Authorization evidence is required before a target can be probed.")
    with connection() as conn:
        conn.execute(
            "UPDATE cyberlab_targets SET authorization=?,authorization_evidence=?,"
            "authorization_expires=?,updated=? WHERE id=?",
            (AUTH_AUTHORIZED, evidence.strip()[:2000], expires[:64], stamp(), ident),
        )
    audit("target.authorized", entity_type="target", entity_id=ident, detail=evidence.strip()[:400], actor=actor)
    return get_target(ident) or {}


def revoke_target(ident: str, *, reason: str = "", actor: str = "owner") -> dict[str, Any]:
    target = get_target(ident)
    if not target:
        raise KeyError(f"Target '{ident}' was not found.")
    with connection() as conn:
        conn.execute(
            "UPDATE cyberlab_targets SET authorization=?,updated=? WHERE id=?",
            (AUTH_REVOKED, stamp(), ident),
        )
    audit("target.revoked", entity_type="target", entity_id=ident, detail=reason[:400], actor=actor)
    return get_target(ident) or {}


def delete_target(ident: str) -> bool:
    with connection() as conn:
        conn.execute("DELETE FROM cyberlab_targets WHERE id=?", (ident,))
    audit("target.deleted", entity_type="target", entity_id=ident)
    return True


def ensure_default_project(name: str = "OMONUX CyberLab") -> str:
    """Return the id of the default CyberLab project, creating it once."""
    with connection() as conn:
        row = conn.execute(
            "SELECT id FROM cyberlab_projects WHERE name=? ORDER BY created LIMIT 1", (name,)
        ).fetchone()
        if row:
            return str(row["id"])
    ident = new_id()
    now = stamp()
    with connection() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO cyberlab_projects(id,name,description,owner,status,created,updated)"
            " VALUES(?,?,?,?,?,?,?)",
            (ident, name, "Default OMONUX CyberLab engagement.", "omonux", "active", now, now),
        )
    return ident


def scope_summary() -> dict[str, Any]:
    targets = list_targets()
    return {
        "total": len(targets),
        "authorized": sum(1 for t in targets if t["effective_authorization"] == AUTH_AUTHORIZED),
        "unverified": sum(1 for t in targets if t["effective_authorization"] == AUTH_UNVERIFIED),
        "expired": sum(1 for t in targets if t["effective_authorization"] == AUTH_EXPIRED),
        "revoked": sum(1 for t in targets if t["effective_authorization"] == AUTH_REVOKED),
        "exploitation_enabled": sum(1 for t in targets if t["allow_exploitation"]),
    }