# Condor integration with AgentForge / OMONUX Trading

## Status

This document records the staged integration design. Condor is a separately installed application and execution stack, not an importable Python library. Do not vendor its full repository into the AgentForge backend or run its installer inside the Render web container.

Official project: https://github.com/hummingbot/condor  
Official installation guide: https://condor.hummingbot.org/getting-started/installing

## Target architecture

- AgentForge remains the owner-facing control plane and source of truth for existing OMONUX tasks, risk policy, audit events and emergency-stop state.
- Condor runs as a separate service on a dedicated Linux host or isolated machine.
- Condor's Hummingbot API is its execution service. Keep its API, database and MQTT ports private; do not expose port 8000, 5432, 1883 or 18083 to the public internet.
- Use Tailscale for private connectivity between the Condor host and any remote AgentForge integration worker.
- The AgentForge Operator should initially receive read-only Condor/Hummingbot status capabilities. Any later agent start/stop or order-related actions must use a strict server-side allowlist, be separately audited, and pass through the OMONUX risk manager.
- Never let an LLM call Hummingbot order endpoints directly or override the AgentForge emergency stop.

## Rollout stages

### Stage 0 — isolated installation and verification

1. Install Condor using the official deployment instructions on a separate Linux host with Docker available for Hummingbot API.
2. Use Telegram mode for a remote/server install; enable Tailscale.
3. Configure a dedicated Hummingbot API account with Binance Spot Testnet credentials only, if the connector's testnet behavior is verified for the selected release.
4. Do not add live exchange keys. Do not configure perpetuals, leverage, DEX wallets, withdrawals or transfers.
5. Run the Condor doctor checks and verify API authentication over the private network.
6. Start with agent dry-runs and review logs, prompts, tool calls and risk limits.

### Stage 1 — AgentForge read-only Operator adapter

Required configuration is held only in the hosting provider's encrypted environment:

- `CONDOR_WORKSPACE_URL`: private or authenticated Condor workspace URL for owner navigation only.
- `HUMMINGBOT_API_BASE_URL`: private Hummingbot API URL reachable from the backend.
- `HUMMINGBOT_API_USERNAME` and `HUMMINGBOT_API_PASSWORD`: dedicated API credentials, stored as encrypted secrets.

Implemented first read-only Operator capability (`GET /api/v1/condor/status`):
- Check Hummingbot API reachability and HTTP Basic authentication.
- Return only the API version and counts of configured accounts/connectors; do not return account names, credential values, balances or portfolio data.
- Apply a short request timeout and return sanitized status categories.
- Show Condor agent runtime as `not_verified`; the Hummingbot API status is not proof that the separate Condor Telegram/agent process is running.

The Operator panel is present but requires `HUMMINGBOT_API_BASE_URL`, `HUMMINGBOT_API_USERNAME` and `HUMMINGBOT_API_PASSWORD` in the backend environment before it can connect. `CONDOR_WORKSPACE_URL` is only tracked as a configuration-presence flag; no unauthenticated dashboard is embedded.

### Stage 2 — controlled coordination

Only after the read-only adapter is tested:
- Add explicit Operator tools to inspect Condor agent definitions and session summaries through a documented, authenticated interface.
- Permit pause/stop operations only after confirming the exact agent/session identifier.
- Permit dry-run agent ticks first.
- Keep all execution actions blocked by default until a separate review proves that Condor and AgentForge enforce the same Spot-only limits, per-order/daily caps, emergency stop, idempotency and audit requirements.
- No direct live-order capability is part of this integration.

## OMONUX safety invariants

The existing AgentForge safeguards remain authoritative:
- Paper/testnet first; no live-trading enablement through this integration.
- Spot only; no leverage or derivatives.
- Existing order and daily exposure caps are not increased.
- Emergency stop always blocks new execution.
- Operator cannot enable live trading, alter risk limits, add credentials, or approve its own trade.
- Unknown exchange order outcomes are reconciled before any retry.
- Credentials and signed request data must never appear in logs, task results or LLM context.

## Acceptance criteria before calling the integration complete

- Condor and Hummingbot API are deployed separately and reachable over Tailscale only.
- API authentication and service identity are verified.
- AgentForge has a read-only adapter with strict timeouts, safe error handling and no secret leakage.
- Operator exposes only the approved read-only tools at first.
- Unit and integration tests cover unavailable service, bad credentials, timeout, malformed responses and secret redaction.
- Testnet/dry-run evidence confirms that no live order can be submitted through AgentForge.
- CI passes and the owner reviews the PR before merge/deployment.

## Important deployment note

The official Condor guide recommends at least 4 GB RAM / 2 vCPU and 10 GB storage, with 8 GB RAM / 4 vCPU recommended. A small application container may not be suitable for hosting Condor plus Hummingbot API. Keep the trading stack separate from the AgentForge web service.
