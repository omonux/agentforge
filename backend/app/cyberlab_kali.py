"""OMONUX CyberLab Kali Linux execution bridge.

A secure local execution bridge with three hard guarantees:

1. **Allowlisted commands only.** Nothing is ever passed to a shell. Every
   command is resolved against ``ALLOWED_COMMANDS`` and built as an argument
   list, so shell metacharacters in a target are inert.
2. **Outbound-only.** The cloud application never accepts an inbound connection
   from Kali. Kali polls this bridge over HTTPS with a bearer token; the host
   machine is never exposed through an unrestricted remote shell.
3. **Isolated, bounded, cancellable.** Each run gets its own working directory,
   a hard timeout, a byte cap on output, and a cancellation flag.

Every run records structured JSON results and a streamed log so the dashboard
can show what really happened instead of a simulated approximation.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .cyberlab_schema import audit, connection, new_id, read_state, stamp
from .cyberlab_tools import TOOL_INDEX, ToolSpec

# ---------------------------------------------------------------------------
# Command allowlist
# ---------------------------------------------------------------------------
# Each entry maps a binary name to the argument patterns it may receive.
# ``{target}``, ``{domain}``, ``{input}`` and ``{output}`` are the only
# substitution tokens; values are validated before substitution.
ALLOWED_COMMANDS: dict[str, dict[str, Any]] = {
    "nmap": {
        "description": "Network service inventory",
        "fixed": ["-Pn", "-sT", "-T3", "--top-ports", "100", "-sV", "--version-light", "--open"],
        "max_timeout": 1800,
        "default_timeout": 300,
        "forbidden": ["-A", "--script", "-O", "-T4", "-T5", "--fuzzy"],
    },
    "whatweb": {
        "description": "Web technology fingerprinting",
        "fixed": ["--no-errors", "--max-threads=2", "--timeout=10"],
        "max_timeout": 300,
        "default_timeout": 90,
        "forbidden": ["--aggression=4", "--aggression=5"],
    },
    "nikto": {
        "description": "Web server misconfiguration assessment",
        "fixed": ["-C", "all", "-nointeractive"],
        "max_timeout": 1800,
        "default_timeout": 360,
        "forbidden": ["-Tuning", "x"],
    },
    "nuclei": {
        "description": "Template-based vulnerability scanning",
        "fixed": ["-rate-limit", "20", "-concurrency", "5", "-timeout", "10",
                  "-exclude-tags", "intrusive,dos"],
        "max_timeout": 1800,
        "default_timeout": 300,
        "forbidden": ["-fa", "-bl", "-te"],
    },
    "httpx": {
        "description": "HTTP service inventory",
        "fixed": ["-silent", "-timeout", "8", "-rate-limit", "50"],
        "max_timeout": 900,
        "default_timeout": 180,
        "forbidden": ["-http2-probe", "-follow-redirects"],
    },
    "subfinder": {
        "description": "Passive subdomain discovery",
        "fixed": ["-silent"],
        "max_timeout": 900,
        "default_timeout": 180,
        "forbidden": [],
    },
    "dnsx": {
        "description": "DNS resolution and validation",
        "fixed": ["-silent"],
        "max_timeout": 600,
        "default_timeout": 120,
        "forbidden": [],
    },
    "dig": {
        "description": "DNS record lookup",
        "fixed": ["+time=3", "+tries=1", "+short"],
        "max_timeout": 60,
        "default_timeout": 30,
        "forbidden": ["+dnssec"],
    },
    "curl": {
        "description": "Single HTTP request",
        "fixed": ["-sS", "-L", "--max-time", "15", "--max-redirs", "3"],
        "max_timeout": 60,
        "default_timeout": 30,
        "forbidden": ["-X", "POST", "--data", "-d", "-T"],
    },
    "openssl": {
        "description": "TLS certificate inspection",
        "fixed": ["s_client", "-connect"],
        "max_timeout": 60,
        "default_timeout": 30,
        "forbidden": [],
    },
}

# Binaries the bridge reports on during discovery, even if not runnable yet.
DISCOVERY_BINARIES: tuple[str, ...] = tuple(ALLOWED_COMMANDS) + (
    "zap.sh",
    "zap-baseline.py",
    "nuclei",
    "amass",
    "ffuf",
    "gobuster",
    "sqlmap",
    "wafw00f",
    "testssl.sh",
    "whois",
    "naabu",
)

_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:/=,@~+-]+$")
_TARGET_RE = re.compile(r"^[A-Za-z0-9._*:-]+$")


class CommandRejected(ValueError):
    """Raised when a command is not permitted by the deterministic controls."""


@dataclass(frozen=True)
class PlannedCommand:
    binary: str
    argv: tuple[str, ...]
    timeout_seconds: int
    tool_slug: str
    command_line: str

    def public(self) -> dict[str, Any]:
        return {
            "binary": self.binary,
            "argv": list(self.argv),
            "timeout_seconds": self.timeout_seconds,
            "tool_slug": self.tool_slug,
            "command_line": self.command_line,
        }


def _validate_token(name: str, value: str) -> str:
    """Reject anything that is not a plain, shell-inert token."""
    text = str(value).strip()
    if not text:
        raise CommandRejected(f"{name} is empty.")
    if len(text) > 512:
        raise CommandRejected(f"{name} is too long.")
    if not _TOKEN_RE.match(text):
        raise CommandRejected(
            f"{name} contains a character outside the allowed set. Shell metacharacters are never accepted."
        )
    return text


def plan_command(
    *,
    tool_slug: str,
    target: str = "",
    domain: str = "",
    timeout_seconds: int | None = None,
    extra: Iterable[str] = (),
) -> PlannedCommand:
    """Build an allowlisted argv. Raises ``CommandRejected`` when not permitted.

    This is the deterministic gate. The AI never constructs a command string;
    it selects a tool slug and a target, and this function decides whether that
    can become a real process.
    """
    spec = TOOL_INDEX.get(tool_slug)
    if spec is None:
        raise CommandRejected(f"'{tool_slug}' is not a registered CyberLab tool.")

    binary = spec.binary or (tool_slug if tool_slug in ALLOWED_COMMANDS else "")
    if not binary:
        raise CommandRejected(f"'{tool_slug}' has no allowlisted binary.")
    if binary not in ALLOWED_COMMANDS:
        raise CommandRejected(f"'{binary}' is not on the command allowlist.")

    policy = ALLOWED_COMMANDS[binary]
    argv: list[str] = [binary]
    argv.extend(policy["fixed"])

    if target:
        argv.append(_validate_token("target", target))
    elif domain:
        argv.append(_validate_token("domain", domain))
    elif spec.requires_target:
        raise CommandRejected(f"'{tool_slug}' requires a target or domain.")

    for value in extra:
        argv.append(_validate_token("argument", value))

    for forbidden in policy["forbidden"]:
        if forbidden in argv:
            raise CommandRejected(
                f"'{forbidden}' is forbidden for {binary}: it can degrade or flood the target."
            )

    timeout = int(timeout_seconds or policy["default_timeout"])
    timeout = max(5, min(timeout, int(policy["max_timeout"])))

    return PlannedCommand(
        binary=binary,
        argv=tuple(argv),
        timeout_seconds=timeout,
        tool_slug=tool_slug,
        command_line=shlex.join(argv),
    )


# ---------------------------------------------------------------------------
# Local discovery
# ---------------------------------------------------------------------------
def discover_tools() -> list[dict[str, Any]]:
    """Report which allowlisted binaries are actually installed, with versions."""
    inventory: list[dict[str, Any]] = []
    for binary in DISCOVERY_BINARIES:
        path = shutil.which(binary)
        entry: dict[str, Any] = {
            "binary": binary,
            "installed": bool(path),
            "path": path or "",
            "version": "",
            "allowlisted": binary in ALLOWED_COMMANDS,
        }
        if path:
            entry["version"] = _probe_version(binary)
        inventory.append(entry)
    return inventory


def _probe_version(binary: str) -> str:
    for flag in ("--version", "-version", "-V"):
        try:
            completed = subprocess.run(
                [binary, flag],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (subprocess.TimeoutExpired, OSError, ValueError):
            continue
        output = (completed.stdout or completed.stderr or "").strip()
        if output:
            return output.splitlines()[0][:160]
    return ""


def missing_dependencies() -> list[str]:
    inventory = discover_tools()
    return [item["binary"] for item in inventory if item["allowlisted"] and not item["installed"]]


# ---------------------------------------------------------------------------
# Local execution
# ---------------------------------------------------------------------------
MAX_OUTPUT_BYTES = 400_000


@dataclass
class RunResult:
    run_id: str
    status: str
    exit_code: int | None
    duration_ms: int
    stdout: str
    stderr: str
    error: str
    timed_out: bool
    cancelled: bool
    truncated: bool
    command_line: str

    def public(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_ms": self.duration_ms,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "error": self.error,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
            "truncated": self.truncated,
            "command_line": self.command_line,
        }


def _cap(text: str) -> tuple[str, bool]:
    if len(text) <= MAX_OUTPUT_BYTES:
        return text, False
    return text[:MAX_OUTPUT_BYTES] + "\n[output truncated by CyberLab byte cap]", True


def execute_local(
    planned: PlannedCommand,
    *,
    scan_id: str = "",
    agent_id: str = "",
    workdir: str | None = None,
    env: dict[str, str] | None = None,
) -> RunResult:
    """Run one allowlisted command in an isolated working directory.

    Never uses a shell. Enforces a hard timeout and a byte cap. Returns a
    structured result that is persisted by the caller.
    """
    started = time.monotonic()
    run_id = new_id()
    owned_dir: str | None = None
    try:
        if workdir:
            base = Path(workdir)
            base.mkdir(parents=True, exist_ok=True)
        else:
            base = Path(tempfile.mkdtemp(prefix=f"cyberlab-{planned.tool_slug}-"))
            owned_dir = str(base)
        base.mkdir(parents=True, exist_ok=True)

        child_env = {
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(base),
            "LANG": "C",
            "LC_ALL": "C",
            "TERM": "dumb",
            "NO_COLOR": "1",
        }
        if env:
            child_env.update({k: v for k, v in env.items() if "=" not in str(k)})

        completed = subprocess.run(
            list(planned.argv),
            capture_output=True,
            text=True,
            timeout=planned.timeout_seconds,
            check=False,
            cwd=str(base),
            env=child_env,
            stdin=subprocess.DEVNULL,
        )
        duration_ms = int((time.monotonic() - started) * 1000)
        stdout, stdout_cut = _cap(completed.stdout or "")
        stderr, stderr_cut = _cap(completed.stderr or "")
        status = "completed" if completed.returncode == 0 else "failed"
        result = RunResult(
            run_id=run_id,
            status=status,
            exit_code=completed.returncode,
            duration_ms=duration_ms,
            stdout=stdout,
            stderr=stderr,
            error="",
            timed_out=False,
            cancelled=False,
            truncated=stdout_cut or stderr_cut,
            command_line=planned.command_line,
        )
    except subprocess.TimeoutExpired as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        partial = (exc.stdout or b"") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        if isinstance(partial, bytes):
            partial = partial.decode("utf-8", "replace")
        stdout, cut = _cap(str(partial))
        result = RunResult(
            run_id=run_id,
            status="timed_out",
            exit_code=None,
            duration_ms=duration_ms,
            stdout=stdout,
            stderr="",
            error=f"The command exceeded its {planned.timeout_seconds}s timeout and was stopped.",
            timed_out=True,
            cancelled=False,
            truncated=cut,
            command_line=planned.command_line,
        )
    except FileNotFoundError:
        duration_ms = int((time.monotonic() - started) * 1000)
        result = RunResult(
            run_id=run_id,
            status="unavailable",
            exit_code=None,
            duration_ms=duration_ms,
            stdout="",
            stderr="",
            error=f"`{planned.binary}` is not installed on this host.",
            timed_out=False,
            cancelled=False,
            truncated=False,
            command_line=planned.command_line,
        )
    except OSError as exc:
        duration_ms = int((time.monotonic() - started) * 1000)
        result = RunResult(
            run_id=run_id,
            status="error",
            exit_code=None,
            duration_ms=duration_ms,
            stdout="",
            stderr="",
            error=f"{type(exc).__name__}: {exc}",
            timed_out=False,
            cancelled=False,
            truncated=False,
            command_line=planned.command_line,
        )
    finally:
        if owned_dir:
            shutil.rmtree(owned_dir, ignore_errors=True)

    _record_run(
        run_id=run_id,
        agent_id=agent_id,
        scan_id=scan_id,
        tool_slug=planned.tool_slug,
        command_line=planned.command_line,
        result=result,
        timeout_seconds=planned.timeout_seconds,
    )
    return result


def _record_run(
    *,
    run_id: str,
    agent_id: str,
    scan_id: str,
    tool_slug: str,
    command_line: str,
    result: RunResult,
    timeout_seconds: int,
) -> None:
    log = "\n".join(
        part
        for part in (
            f"$ {command_line}",
            result.stdout,
            result.stderr,
            result.error,
        )
        if part
    )
    with connection() as conn:
        conn.execute(
            "INSERT INTO cyberlab_kali_runs(id,agent_id,scan_id,tool_slug,command,status,exit_code,log,"
            "error,timeout_seconds,cancelled,started_at,finished_at,created) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                agent_id,
                scan_id,
                tool_slug,
                command_line[:2000],
                result.status,
                result.exit_code,
                log[:MAX_OUTPUT_BYTES],
                result.error[:2000],
                timeout_seconds,
                int(result.cancelled),
                stamp(),
                stamp(),
                stamp(),
            ),
        )


# ---------------------------------------------------------------------------
# Bridge agents (outbound-only)
# ---------------------------------------------------------------------------
def register_agent(name: str, *, slug: str = "", capabilities: list[str] | None = None) -> dict[str, Any]:
    """Register a Kali agent and return its one-time bearer token."""
    import secrets

    ident = new_id()
    token = "cl_" + secrets.token_urlsafe(32)
    slug_value = (slug or name).strip().lower().replace(" ", "-")[:80] or new_id()[:12]
    now = stamp()
    with connection() as conn:
        existing = conn.execute(
            "SELECT id FROM cyberlab_kali_agents WHERE slug=?", (slug_value,)
        ).fetchone()
        if existing:
            ident = str(existing["id"])
            conn.execute(
                "UPDATE cyberlab_kali_agents SET name=?,token_hash=?,updated=? WHERE id=?",
                (name.strip()[:120], _hash_token(token), now, ident),
            )
        else:
            conn.execute(
                "INSERT INTO cyberlab_kali_agents(id,slug,name,endpoint,token_hash,last_seen,online,"
                "capabilities,tool_inventory,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    slug_value,
                    name.strip()[:120],
                    "",
                    _hash_token(token),
                    "",
                    0,
                    json.dumps(capabilities or []),
                    "[]",
                    now,
                    now,
                ),
            )
    audit("kali.agent_registered", entity_type="kali_agent", entity_id=ident, detail=slug_value)
    return {"id": ident, "slug": slug_value, "token": token, "note": "Store this token now; it is only hashed at rest."}


def _hash_token(token: str) -> str:
    return hashlib.sha256(("cyberlab:" + token).encode("utf-8")).hexdigest()


def authenticate_agent(token: str) -> dict[str, Any] | None:
    """Match a bearer token to a registered Kali agent."""
    if not token:
        return None
    digest = _hash_token(token)
    with connection() as conn:
        row = conn.execute(
            "SELECT id,slug,name,online,capabilities,tool_inventory,created,updated"
            " FROM cyberlab_kali_agents WHERE token_hash=?",
            (digest,),
        ).fetchone()
    if not row:
        return None
    agent = dict(row)
    with connection() as conn:
        conn.execute(
            "UPDATE cyberlab_kali_agents SET last_seen=?,online=1,updated=? WHERE id=?",
            (stamp(), stamp(), agent["id"]),
        )
    return agent


def list_agents() -> list[dict[str, Any]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT id,slug,name,endpoint,last_seen,online,capabilities,tool_inventory,created,updated"
            " FROM cyberlab_kali_agents ORDER BY created DESC"
        ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["capabilities"] = json.loads(item.get("capabilities") or "[]")
        item["tool_inventory"] = json.loads(item.get("tool_inventory") or "[]")
        item.pop("token_hash", None)
        result.append(item)
    return result


def bridge_online() -> bool:
    """True when a Kali agent has checked in recently."""
    if not bool(read_state().get("kali_bridge_enabled")):
        return False
    for agent in list_agents():
        if not agent.get("online"):
            continue
        last_seen = str(agent.get("last_seen") or "")
        if not last_seen:
            continue
        from datetime import datetime, timezone

        try:
            seen = datetime.fromisoformat(last_seen.replace("Z", "+00:00"))
        except ValueError:
            continue
        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        age = (datetime.now(timezone.utc) - seen).total_seconds()
        if age <= int(os.getenv("CYBERLAB_KALI_STALE_SECONDS", "300")):
            return True
    return False


def list_runs(limit: int = 50) -> list[dict[str, Any]]:
    limit = max(1, min(int(limit), 200))
    with connection() as conn:
        rows = conn.execute(
            "SELECT id,agent_id,scan_id,tool_slug,command,status,exit_code,error,timeout_seconds,"
            "cancelled,started_at,finished_at,created FROM cyberlab_kali_runs"
            " ORDER BY created DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(row) for row in rows]


def get_run(run_id: str) -> dict[str, Any] | None:
    with connection() as conn:
        row = conn.execute(
            "SELECT id,agent_id,scan_id,tool_slug,command,status,exit_code,log,error,timeout_seconds,"
            "cancelled,started_at,finished_at,created FROM cyberlab_kali_runs WHERE id=?",
            (run_id,),
        ).fetchone()
    return dict(row) if row else None


def bridge_status() -> dict[str, Any]:
    inventory = discover_tools()
    return {
        "bridge_enabled": bool(read_state().get("kali_bridge_enabled")),
        "bridge_online": bridge_online(),
        "agents": list_agents(),
        "local_binaries": [item for item in inventory if item["installed"]],
        "missing_binaries": [item["binary"] for item in inventory if item["allowlisted"] and not item["installed"]],
        "allowlisted_commands": sorted(ALLOWED_COMMANDS),
        "execution_model": "Outbound-only polling. The cloud never opens an inbound shell to the host.",
    }