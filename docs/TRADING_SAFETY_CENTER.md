# AgentForge Trading Safety Center

The Operator includes a read-only Trading Safety Center that summarizes the existing trading controls. It does not create orders, change settings, start workers, clear emergency stops, or grant live-trading authority.

## Data sources

The panel reads these existing endpoints:

- `GET /api/v1/trading/auto/status` — paper engine state and configured risk limits.
- `GET /api/v1/trading/safety/status` — emergency-stop latch.
- `GET /api/v1/trading/spot-testnet/status` — Spot Testnet mode and configured order/notional caps.
- `GET /api/v1/trading/spot-testnet/auto/status` — autonomous Testnet worker state and its fixed limits.

The UI intentionally displays partial results when one endpoint is unavailable. An unavailable emergency-stop state is shown as unknown/fail-closed, never as clear.

## Safety boundaries

- Existing paper trading, Testnet order execution, risk sizing, confirmation, and emergency-stop logic remain unchanged.
- The panel is read-only. It contains no start, stop, reset, enable, disable, preview, or submit actions.
- It does not display exchange balances, API keys, secrets, or account identifiers.
- A healthy status is not evidence of profitability or guaranteed execution.
- Autonomous Testnet mode remains separately opt-in and disabled unless the owner has explicitly enabled it through the existing flow.
- The Hummingbot/Condor integration remains read-only until a private API runtime is configured and verified.

## Manual verification

1. Open Operator.
2. Refresh Trading Safety Center.
3. Confirm paper mode, emergency-stop state, Spot Testnet mode, and autonomous worker state are displayed.
4. Confirm that a failed endpoint appears as unavailable and does not produce a green/clear safety status.
5. Confirm the panel has no trading or settings mutation controls.
