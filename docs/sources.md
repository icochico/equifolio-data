# Data sources — ToS / redistribution log

Before adding a source, record its terms here. **Do not redistribute** data from
sources whose ToS forbid it (e.g. Yahoo Finance) in the paid product.

| Source | Datasets | Redistribution | Rate limit | Notes |
|---|---|---|---|---|
| SEC EDGAR | 10-K/Q, 8-K, DEF 14A, S-1, 13F, Form 4, 13D/G, XBRL companyfacts | Public domain | 10 req/s, descriptive User-Agent required | The foundation |
| FINRA | Short interest | Free, check terms | bi-monthly files | Settlement dates |
| Stooq | EOD OHLCV (US equities/ETFs) | ⚠️ verify terms | polite | Symbol universe from a static list first |
| ECB | FX reference rates | Free | daily | Daily fix |
| Crypto exchanges (CCXT) | OHLCV | per-exchange | per-exchange | Binance/Coinbase/Kraken |

## Not usable for the paid product (redistribution prohibited)
- **Yahoo Finance** — forward estimates, analyst targets, sentiment. The dashboard
  uses these directly; this platform must not resell them. Forward data waits for
  a licensed estimates feed.
