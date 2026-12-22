"""20-source read-only market intelligence with bounded failover.

Exchange prices are market observations, never executable quotes. Forex reference
rates and macro indicators are labelled separately and cannot silently substitute
for live broker prices.
"""
from __future__ import annotations

import math
import os
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/api/v1/market-intelligence", tags=["market-intelligence"])
TIMEOUT = httpx.Timeout(5.0, connect=2.0)
COOLDOWN_SECONDS = 60
_FAILURES: dict[str, tuple[int, float, str]] = {}
_PROVIDER_ORDER = (
    "binance", "bybit", "coinbase", "kraken", "okx", "gateio", "kucoin", "bitget",
    "coingecko", "coincap", "coinpaprika", "coinlore", "cryptocompare",
    "coinmarketcap", "finnhub", "twelvedata", "alphavantage", "frankfurter",
    "ecb", "fred",
)

# capabilities are deliberately explicit: reference/macro data never masquerades
# as tick-level FX quotes. Keyed services remain optional.
PROVIDERS = [
    {"id":"binance","name":"Binance Spot","class":"exchange","markets":["crypto"],"capabilities":["last_price","ohlcv"],"key_env":None,"adapter":True},
    {"id":"bybit","name":"Bybit Spot","class":"exchange","markets":["crypto"],"capabilities":["last_price","ohlcv","volume","order_book"],"key_env":None,"adapter":True},
    {"id":"coinbase","name":"Coinbase Exchange","class":"exchange","markets":["crypto"],"capabilities":["last_price","ohlcv"],"key_env":None,"adapter":True},
    {"id":"kraken","name":"Kraken","class":"exchange","markets":["crypto"],"capabilities":["last_price"],"key_env":None,"adapter":True},
    {"id":"okx","name":"OKX","class":"exchange","markets":["crypto"],"capabilities":["last_price","ohlcv","volume","order_book"],"key_env":None,"adapter":True},
    {"id":"gateio","name":"Gate.io","class":"exchange","markets":["crypto"],"capabilities":["last_price"],"key_env":None,"adapter":True},
    {"id":"kucoin","name":"KuCoin","class":"exchange","markets":["crypto"],"capabilities":["last_price"],"key_env":None,"adapter":True},
    {"id":"bitget","name":"Bitget","class":"exchange","markets":["crypto"],"capabilities":["last_price"],"key_env":None,"adapter":True},
    {"id":"coingecko","name":"CoinGecko","class":"aggregator","markets":["crypto"],"capabilities":["aggregated_price"],"key_env":None,"adapter":True},
    {"id":"coincap","name":"CoinCap","class":"aggregator","markets":["crypto"],"capabilities":["aggregated_price","market_cap","volume"],"key_env":None,"adapter":True},
    {"id":"coinpaprika","name":"CoinPaprika","class":"aggregator","markets":["crypto"],"capabilities":["aggregated_price","market_cap","volume"],"key_env":None,"adapter":True},
    {"id":"coinlore","name":"CoinLore","class":"aggregator","markets":["crypto"],"capabilities":["aggregated_price","market_cap","volume"],"key_env":None,"adapter":True},
    {"id":"cryptocompare","name":"CryptoCompare","class":"aggregator","markets":["crypto"],"capabilities":["aggregated_price"],"key_env":"CRYPTOCOMPARE_API_KEY","adapter":False},
    {"id":"coinmarketcap","name":"CoinMarketCap","class":"aggregator","markets":["crypto"],"capabilities":["aggregated_price","market_cap","volume"],"key_env":"COINMARKETCAP_API_KEY","adapter":False},
    {"id":"finnhub","name":"Finnhub","class":"market_data","markets":["forex"],"capabilities":["forex_rate"],"key_env":"FINNHUB_API_KEY","adapter":True},
    {"id":"twelvedata","name":"Twelve Data","class":"market_data","markets":["forex","crypto"],"capabilities":["forex_rate"],"key_env":"TWELVEDATA_API_KEY","adapter":True},
    {"id":"alphavantage","name":"Alpha Vantage","class":"market_data","markets":["forex","crypto"],"capabilities":["forex_reference"],"key_env":"ALPHAVANTAGE_API_KEY","adapter":True},
    {"id":"frankfurter","name":"Frankfurter / ECB reference","class":"reference","markets":["forex"],"capabilities":["daily_reference_fx"],"key_env":None,"adapter":True},
    {"id":"ecb","name":"European Central Bank Data","class":"reference","markets":["forex","macro"],"capabilities":["daily_reference_fx","macro"],"key_env":None,"adapter":False},
    {"id":"fred","name":"FRED","class":"macro","markets":["macro"],"capabilities":["economic_indicators"],"key_env":"FRED_API_KEY","adapter":False},
]
_PROVIDER = {p["id"]: p for p in PROVIDERS}


def _market(symbol: str) -> tuple[str, str, str]:
    value = symbol.strip().upper().replace("/", "").replace("-", "").replace("_", "")
    currencies = {"USD","EUR","GBP","JPY","CHF","CAD","AUD","NZD","CNY","HKD","SGD","SEK","NOK","MXN","ZAR","TRY","PLN"}
    if len(value) == 6 and value[:3] in currencies and value[3:] in currencies:
        return "forex", value[:3], value[3:]
    if value.endswith("USDT") and len(value) > 4:
        return "crypto", value[:-4], "USDT"
    if value.endswith("USD") and len(value) > 3:
        return "crypto", value[:-3], "USD"
    raise ValueError("Use a crypto pair such as BTCUSDT or a six-letter FX pair such as EURUSD.")


def provider_status() -> list[dict[str, Any]]:
    now = time.monotonic()
    result = []
    for item in PROVIDERS:
        failures, until, last_error = _FAILURES.get(item["id"], (0, 0.0, ""))
        required = item["key_env"]
        configured = not required or bool(os.getenv(required, "").strip())
        result.append({
            **item,
            "configured": configured,
            "state": ("not_configured" if not configured else
                      "cooldown" if until > now else
                      "adapter_ready" if item["adapter"] else "catalog_only"),
            "consecutive_failures": failures,
            "retry_in_seconds": max(0, round(until - now)),
            "last_error": last_error or None,
        })
    return result


async def _json(url: str, params: dict[str, Any] | None = None,
                headers: dict[str, str] | None = None) -> Any:
    async with httpx.AsyncClient(timeout=TIMEOUT, follow_redirects=False) as client:
        response = await client.get(url, params=params, headers=headers)
        response.raise_for_status()
        return response.json()


def _positive(value: Any) -> float:
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("Provider returned a non-positive or invalid price")
    return number


async def _provider_quote(provider: str, base: str, quote: str) -> float:
    pair = base + quote
    if provider == "binance":
        data = await _json("https://api.binance.com/api/v3/ticker/price", {"symbol": pair})
        return _positive(data["price"])
    if provider == "bybit":
        data = await _json("https://api.bybit.com/v5/market/tickers", {"category":"spot","symbol":pair})
        if data.get("retCode") != 0: raise ValueError("Bybit rejected the query")
        return _positive(data["result"]["list"][0]["lastPrice"])
    if provider == "coinbase":
        product_quote = "USD" if quote == "USDT" else quote
        data = await _json(f"https://api.exchange.coinbase.com/products/{base}-{product_quote}/ticker")
        return _positive(data["price"])
    if provider == "kraken":
        aliases = {"BTC":"XBT"}
        data = await _json("https://api.kraken.com/0/public/Ticker", {"pair":aliases.get(base,base)+quote})
        if data.get("error"): raise ValueError("Kraken returned an API error")
        row = next(iter(data["result"].values()))
        return _positive(row["c"][0])
    if provider == "okx":
        data = await _json("https://www.okx.com/api/v5/market/ticker", {"instId":base+"-"+quote})
        if data.get("code") != "0": raise ValueError("OKX rejected the query")
        return _positive(data["data"][0]["last"])
    if provider == "gateio":
        data = await _json("https://api.gateio.ws/api/v4/spot/tickers", {"currency_pair":base+"_"+quote})
        return _positive(data[0]["last"])
    if provider == "kucoin":
        data = await _json("https://api.kucoin.com/api/v1/market/orderbook/level1", {"symbol":base+"-"+quote})
        if data.get("code") != "200000": raise ValueError("KuCoin rejected the query")
        return _positive(data["data"]["price"])
    if provider == "bitget":
        data = await _json("https://api.bitget.com/api/v2/spot/market/tickers", {"symbol":pair})
        if data.get("code") != "00000": raise ValueError("Bitget rejected the query")
        return _positive(data["data"][0]["lastPr"])
    if provider == "coingecko":
        headers = {}
        key = os.getenv("COINGECKO_API_KEY", "").strip()
        if key: headers["x-cg-demo-api-key"] = key
        ids = {"BTC":"bitcoin","ETH":"ethereum","SOL":"solana","XRP":"ripple","BNB":"binancecoin"}
        if base not in ids: raise ValueError("CoinGecko asset mapping unavailable")
        vs = "usd" if quote in ("USD","USDT") else quote.lower()
        data = await _json("https://api.coingecko.com/api/v3/simple/price", {"ids":ids[base],"vs_currencies":vs}, headers)
        return _positive(data[ids[base]][vs])
    if provider == "coincap":
        ids = {"BTC":"bitcoin","ETH":"ethereum","SOL":"solana","XRP":"xrp","BNB":"binance-coin"}
        if base not in ids: raise ValueError("CoinCap asset mapping unavailable")
        data = await _json("https://api.coincap.io/v2/assets/"+ids[base])
        price = _positive(data["data"]["priceUsd"])
        return price if quote in ("USD","USDT") else (_ for _ in ()).throw(ValueError("CoinCap adapter supports USD quote only"))
    if provider == "coinpaprika":
        ids = {"BTC":"btc-bitcoin","ETH":"eth-ethereum","SOL":"sol-solana","XRP":"xrp-xrp","BNB":"bnb-binance-coin"}
        if base not in ids or quote not in ("USD","USDT"): raise ValueError("CoinPaprika pair unavailable")
        data = await _json("https://api.coinpaprika.com/v1/tickers/"+ids[base])
        return _positive(data["quotes"]["USD"]["price"])
    if provider == "coinlore":
        ids = {"BTC":"90","ETH":"80","XRP":"58","BNB":"2710","SOL":"48543"}
        if base not in ids or quote not in ("USD","USDT"): raise ValueError("CoinLore pair unavailable")
        data = await _json("https://api.coinlore.net/api/ticker/", {"id":ids[base]})
        return _positive(data[0]["price_usd"])
    if provider == "finnhub":
        key = os.getenv("FINNHUB_API_KEY", "").strip()
        if not key: raise ValueError("FINNHUB_API_KEY is not configured")
        data = await _json("https://finnhub.io/api/v1/forex/rate", {"base":base,"to":quote,"token":key})
        return _positive(data["quote"])
    if provider == "twelvedata":
        key = os.getenv("TWELVEDATA_API_KEY", "").strip()
        if not key: raise ValueError("TWELVEDATA_API_KEY is not configured")
        data = await _json("https://api.twelvedata.com/price", {"symbol":base+"/"+quote,"apikey":key})
        if "status" in data and data["status"] == "error": raise ValueError("Twelve Data returned an API error")
        return _positive(data["price"])
    if provider == "alphavantage":
        key = os.getenv("ALPHAVANTAGE_API_KEY", "").strip()
        if not key: raise ValueError("ALPHAVANTAGE_API_KEY is not configured")
        data = await _json("https://www.alphavantage.co/query", {"function":"CURRENCY_EXCHANGE_RATE","from_currency":base,"to_currency":quote,"apikey":key})
        return _positive(data["Realtime Currency Exchange Rate"]["5. Exchange Rate"])
    if provider == "frankfurter":
        data = await _json(f"https://api.frankfurter.dev/v1/latest", {"from":base,"to":quote})
        return _positive(data["rates"][quote])
    raise ValueError("This source is catalogued but does not provide this quote type")


def _record_failure(provider: str, error: Exception) -> None:
    old = _FAILURES.get(provider, (0, 0.0, ""))
    failures = min(old[0] + 1, 8)
    # Back off more for repeated failures; the next provider is tried immediately.
    delay = min(COOLDOWN_SECONDS * (2 ** (failures - 1)), 900)
    _FAILURES[provider] = (failures, time.monotonic() + delay, type(error).__name__)


async def get_market_quote(symbol: str) -> dict[str, Any]:
    market, base, quote = _market(symbol)
    eligible = [p for p in _PROVIDER_ORDER if market in _PROVIDER[p]["markets"] and _PROVIDER[p]["adapter"]]
    attempted: list[str] = []
    skipped: list[str] = []
    now = time.monotonic()
    for provider in eligible:
        config = _PROVIDER[provider]
        if config["key_env"] and not os.getenv(config["key_env"], "").strip():
            skipped.append(provider)
            continue
        failures, until, _ = _FAILURES.get(provider, (0, 0.0, ""))
        if until > now:
            skipped.append(provider)
            continue
        attempted.append(provider)
        try:
            price = await _provider_quote(provider, base, quote)
            _FAILURES.pop(provider, None)
            return {
                "symbol": symbol.strip().upper(), "market": market, "base": base, "quote": quote,
                "price": price, "source": provider, "source_name": config["name"],
                "observed_at": datetime.now(timezone.utc).isoformat(),
                "quote_basis": ("USD reference proxy; requested quote was USDT" if quote == "USDT" and (config["class"] == "aggregator" or provider == "coinbase") else quote),
                "data_type": ("daily_reference_rate" if provider == "frankfurter" else "provider_price_snapshot"),
                "attempted_sources": attempted, "skipped_sources": skipped,
                "failover_used": len(attempted) > 1,
                "notice": ("Daily reference FX rate; not an intraday broker quote." if provider == "frankfurter" else "Read-only market observation. Not a broker bid/ask quote, executable price, or trade authorization."),
            }
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError, ZeroDivisionError) as exc:
            _record_failure(provider, exc)
            continue
        except Exception as exc:
            _record_failure(provider, exc)
            continue
    raise RuntimeError("No eligible market-data source returned a valid quote. Trading must remain blocked.")


def calculate_strength(candles: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute transparent trend, momentum, volume and volatility from closed OHLCV."""
    if len(candles) < 30:
        raise ValueError("At least 30 completed candles are required")
    closes = [float(c["close"]) for c in candles]
    highs = [float(c["high"]) for c in candles]
    lows = [float(c["low"]) for c in candles]
    volumes = [float(c.get("volume", 0)) for c in candles]
    if any(not math.isfinite(x) or x <= 0 for x in closes + highs + lows) or any(not math.isfinite(x) or x < 0 for x in volumes):
        raise ValueError("Invalid OHLCV input")
    def ema(period: int) -> float:
        alpha = 2 / (period + 1)
        value = closes[0]
        for item in closes[1:]: value = alpha * item + (1-alpha) * value
        return value
    changes = [closes[i] / closes[i-1] - 1 for i in range(1, len(closes))]
    gains = sum(max(x,0) for x in changes[-14:])
    losses = sum(abs(min(x,0)) for x in changes[-14:])
    rsi = 100 if losses == 0 and gains else 50 if losses == 0 else 100 - 100/(1+gains/losses)
    mean = sum(changes[-20:]) / 20
    variance = sum((x-mean)**2 for x in changes[-20:]) / 20
    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ratio = volumes[-1] / avg_volume if avg_volume > 0 else None
    trend = "BULLISH" if ema(9) > ema(21) else "BEARISH" if ema(9) < ema(21) else "NEUTRAL"
    momentum = "POSITIVE" if changes[-1] > 0 else "NEGATIVE" if changes[-1] < 0 else "FLAT"
    return {
        "trend": trend, "momentum": momentum, "rsi_14": round(rsi, 2),
        "last_candle_change_pct": round(changes[-1]*100, 4),
        "realized_volatility_20_candles_pct": round(math.sqrt(variance)*100, 4),
        "last_volume_vs_20_candle_average": round(volume_ratio, 3) if volume_ratio is not None else None,
        "latest_close": closes[-1], "evidence_candles": len(candles),
        "notice": "Descriptive indicators from completed candles; not a forecast or order signal.",
    }


@router.get("/providers")
def list_providers():
    states = provider_status()
    return {"provider_count": len(states), "providers": states,
            "note": "A listed provider is not necessarily connected. Keyed providers require credentials; catalog-only providers are not called."}


@router.get("/quote/{symbol}")
async def quote(symbol: str):
    try:
        return await get_market_quote(symbol)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(503, str(exc))


@router.get("/strength/{symbol}")
async def strength(symbol: str, timeframe: str = "30m", limit: int = 120):
    from .omonux_engine import validate_symbol, INTERVALS
    from .omonux_exchange_market_data import fetch_market_candles, fetch_coinbase_research_candles
    try:
        market, _, _ = _market(symbol)
        if market != "crypto":
            raise ValueError("This endpoint currently computes OHLCV strength for crypto symbols only.")
        if timeframe not in INTERVALS:
            raise ValueError("Unsupported timeframe.")
        market_symbol = validate_symbol(symbol.upper())
        candles = None
        source = None
        for venue in ("binance", "bybit"):
            try:
                candles = await fetch_market_candles(venue, market_symbol, timeframe, max(30,min(limit,500)))
                source = venue
                break
            except Exception:
                continue
        if candles is None:
            product, candles = await fetch_coinbase_research_candles(market_symbol, timeframe, max(30,min(limit,500)))
            source = "coinbase:" + product
        return {"symbol":symbol.upper(),"timeframe":timeframe,"data_source":source,**calculate_strength(candles)}
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception:
        raise HTTPException(503, "No reliable closed-candle data is available; no signal was authorized.")
