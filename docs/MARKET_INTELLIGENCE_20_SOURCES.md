# 20-source market intelligence

AgentForge now has a read-only provider catalogue and a failover quote path. It is deliberately separate from broker execution.

## Provider catalogue

Crypto exchange feeds: Binance, Bybit, Coinbase Exchange, Kraken, OKX, Gate.io, KuCoin, Bitget.
Crypto aggregators: CoinGecko, CoinCap, CoinPaprika, CoinLore, CryptoCompare, CoinMarketCap.
Forex / reference / macro: Finnhub, Twelve Data, Alpha Vantage, Frankfurter (daily reference rates), ECB Data, FRED.

## What is actually active

The first release includes quote adapters for Binance, Bybit, Coinbase, Kraken, OKX, Gate.io, KuCoin, Bitget, CoinGecko, CoinCap, CoinPaprika, CoinLore, Finnhub, Twelve Data, Alpha Vantage and Frankfurter. CryptoCompare, CoinMarketCap, ECB and FRED are catalogued but not queried by the failover route yet. Keyed adapters are skipped until their environment key exists. Frankfurter is a daily reference-rate source, not a live executable FX feed.

Use GET /api/v1/market-intelligence/providers to see configuration and circuit-breaker state. GET /api/v1/market-intelligence/quote/BTCUSDT tries eligible providers in order and moves to the next source after timeout, invalid data, rate limit or provider error. It applies an in-memory cooldown with exponential backoff to failing sources. GET /api/v1/market-intelligence/strength/BTCUSDT?timeframe=30m computes trend, momentum, RSI, realized volatility and relative volume from completed candles.

## Important limits and safety

Twenty names do not mean twenty simultaneous independent feeds, unlimited requests, or guaranteed uptime. Provider plans, API keys, geographic availability, symbol coverage, rate limits, terms and market hours still apply. Several exchanges may share infrastructure or market liquidity and are not fully independent. Aggregators may reuse exchange data.

Quotes are display/research observations only. They are not executable broker bid/ask prices. Forex daily reference data and macro indicators must not be substituted for a broker tick. No provider is allowed to place, modify or close orders. If no valid fresh source responds, the route fails closed; callers must not infer a price or authorize a trade.
