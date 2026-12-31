"""Read-only AgentForge adapter for the Hummingbot API used by Condor.

This module intentionally exposes no order, bot-control, credential-management,
or portfolio-mutation operations. Condor's agent process is separate from the
Hummingbot API; this endpoint reports only the API connection and labels the
Condor runtime as unverified until a supported agent-status interface exists.
"""
import os
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter

router = APIRouter(prefix="/api/v1/condor", tags=["condor-integration"])


def _safe_version(payload):
    if not isinstance(payload, dict):
        return None
    value = payload.get("version")
    return str(value)[:40] if value is not None else None


@router.get("/status")
async def condor_integration_status():
    base_url = os.getenv("HUMMINGBOT_API_BASE_URL", "").strip().rstrip("/")
    username = os.getenv("HUMMINGBOT_API_USERNAME", "")
    password = os.getenv("HUMMINGBOT_API_PASSWORD", "")
    workspace_url = os.getenv("CONDOR_WORKSPACE_URL", "").strip()

    if not base_url or not username or not password:
        return {
            "configured": False,
            "hummingbot_api": {"status": "not_configured"},
            "condor_runtime": {
                "status": "not_verified",
                "workspace_configured": bool(workspace_url),
            },
            "capabilities": ["read_status"],
        }

    parsed = urlsplit(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return {
            "configured": True,
            "hummingbot_api": {"status": "invalid_configuration"},
            "condor_runtime": {"status": "not_verified"},
            "capabilities": ["read_status"],
        }

    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(5.0, connect=3.0),
            auth=(username, password),
            follow_redirects=False,
        ) as client:
            root = await client.get(base_url + "/")
            if root.status_code >= 400:
                status = "authentication_failed" if root.status_code == 401 else "api_error"
                return {
                    "configured": True,
                    "hummingbot_api": {"status": status, "http_status": root.status_code},
                    "condor_runtime": {"status": "not_verified"},
                    "capabilities": ["read_status"],
                }
            root_payload = root.json() if "json" in root.headers.get("content-type", "") else {}

            accounts_response = await client.get(base_url + "/accounts/")
            if accounts_response.status_code == 401:
                api_status = "authentication_failed"
                accounts = []
            elif accounts_response.status_code >= 400:
                api_status = "api_error"
                accounts = []
            else:
                accounts_payload = accounts_response.json()
                accounts = accounts_payload if isinstance(accounts_payload, list) else []
                api_status = "online"

            connectors = []
            connectors_response = await client.get(base_url + "/connectors/")
            if connectors_response.status_code < 400:
                connector_payload = connectors_response.json()
                connectors = connector_payload if isinstance(connector_payload, list) else []

            return {
                "configured": True,
                "hummingbot_api": {
                    "status": api_status,
                    "version": _safe_version(root_payload),
                    "accounts_count": len(accounts),
                    "connectors_count": len(connectors),
                },
                "condor_runtime": {
                    "status": "not_verified",
                    "workspace_configured": bool(workspace_url),
                },
                "capabilities": ["read_status", "list_account_count", "list_connector_count"],
            }
    except (httpx.TimeoutException, httpx.ConnectError):
        api_status = "timeout" if "Timeout" in type(__import__("sys").exc_info()[1]).__name__ else "unavailable"
    except (httpx.RequestError, ValueError):
        api_status = "unavailable"

    return {
        "configured": True,
        "hummingbot_api": {"status": api_status},
        "condor_runtime": {"status": "not_verified"},
        "capabilities": ["read_status"],
    }
