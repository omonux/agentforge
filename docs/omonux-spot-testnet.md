# OMONUX Spot Testnet Execution

The Spot Testnet workspace is isolated from the live trading engine. Manual orders require exact confirmation. An optional autonomous Binance Testnet worker is available but remains disabled by default and cannot start until readiness checks pass and the shared emergency stop is inactive.

## Supported environments

- Binance Spot Testnet: `https://testnet.binance.vision`
- Bybit V5 Spot Testnet: `https://api-testnet.bybit.com`

The backend reads only the encrypted testnet credential names already supported by Connect API:

- `binance_api_key` and `binance_api_secret`
- `bybit_api_key` and `bybit_api_secret`

It does not read the `*_live_*` credentials and does not construct a mainnet URL.

## API

- `GET /api/v1/trading/spot-testnet/status`
- `GET /api/v1/trading/spot-testnet/orders`
- `POST /api/v1/trading/spot-testnet/preview`
- `POST /api/v1/trading/spot-testnet/confirm`
- `GET /api/v1/trading/spot-testnet/orders/{preview_id}/reconcile`
- `GET /api/v1/trading/spot-testnet/auto/status`
- `POST /api/v1/trading/spot-testnet/auto/enable`
- `POST /api/v1/trading/spot-testnet/auto/disable`

Every route remains behind the application's owner-session authentication and CSRF protection for writes.

## Controls

- Spot USDT pairs only.
- Binance signed account and order requests stay on Spot Testnet.
- Bybit requests use `category=spot` and `isLeverage=0`; actual non-borrowed availability comes from `spotMaxTradeAmount` / `spotMaxTradeQty` on the Spot borrow-check endpoint.
- LIMIT IOC orders use a 0.5% price guard against the current book.
- Exact per-order confirmation phrase, 60-second preview expiry and single-use preview claim.
- Shared emergency stop is checked before preview, confirmation, immediately before exchange submission and on every autonomous cycle; missing safety state fails closed.
- Autonomous mode is disabled by default and requires the exact owner phrase `ENABLE BINANCE TESTNET AUTOTRADE` plus a fully passing Binance readiness diagnostic.
- Autonomous AI selects BUY, SELL or HOLD only; deterministic code fixes the $10 stake, 85 minimum confidence, 30-minute cooldown and two-trades-per-day limit. Existing $25/order and $100/day caps still apply.
- A database lease prevents concurrent worker instances from running the same cycle. Uncertain submissions block later cycles until reconciled.
- $25 USDT per-order notional cap and $100 USDT combined UTC-day notional cap across both exchanges.
- Exchange client IDs are saved before submission. Uncertain outcomes are marked unknown and must be reconciled; previews are never replayed.
- Reconciliation reads the exchange order record and never places or changes an order.

## Important limitations

- Autonomous execution is Binance BTCUSDT Spot Testnet only; Bybit remains manual-confirmation only.
- No live/mainnet execution.
- IOC orders can partially fill or expire unfilled.
- This first Spot workflow does not attach a guaranteed stop-loss or take-profit. Spot exits need their own separately reviewed workflow.
- A passing CI suite proves local code behavior and request shape, not connectivity to an owner's exchange account. A deliberate testnet preview and confirmation are still required to prove an actual testnet order.
