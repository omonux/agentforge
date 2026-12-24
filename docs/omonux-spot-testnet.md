# OMONUX Spot Testnet Execution

The Spot testnet workspace is a separate, manually confirmed test path. It is not the live trading engine and it does not run automatically.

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

Every route remains behind the application's owner-session authentication and CSRF protection for writes.

## Controls

- Spot USDT pairs only.
- Binance signed account and order requests stay on Spot Testnet.
- Bybit requests use `category=spot` and `isLeverage=0`; actual non-borrowed availability comes from `spotMaxTradeAmount` / `spotMaxTradeQty` on the Spot borrow-check endpoint.
- LIMIT IOC orders use a 0.5% price guard against the current book.
- Exact per-order confirmation phrase, 60-second preview expiry and single-use preview claim.
- Shared emergency stop is checked before preview, confirmation and immediately before exchange submission; missing safety state fails closed.
- $25 USDT per-order notional cap and $100 USDT combined UTC-day notional cap across both exchanges.
- Exchange client IDs are saved before submission. Uncertain outcomes are marked unknown and must be reconciled; previews are never replayed.
- Reconciliation reads the exchange order record and never places or changes an order.

## Important limitations

- No unattended scheduler or AI-triggered order placement.
- No live/mainnet execution.
- IOC orders can partially fill or expire unfilled.
- This first Spot workflow does not attach a guaranteed stop-loss or take-profit. Spot exits need their own separately reviewed workflow.
- A passing CI suite proves local code behavior and request shape, not connectivity to an owner's exchange account. A deliberate testnet preview and confirmation are still required to prove an actual testnet order.
