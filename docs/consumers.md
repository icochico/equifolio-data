# Consumers

## stock-comparison-api (first customer)

Migrates these off Yahoo/FMP onto this platform once the endpoints exist:

| Need | This platform serves | Endpoint |
|---|---|---|
| EOD prices | eod_bars | /v1/eod/{symbol} |
| Standardized statements | financials_std | /v1/statements/{symbol} |
| Derived ratios / valuation | metrics / metric_values | /v1/metrics/{symbol} |
| Shares outstanding | shares_outstanding | /v1/metrics/{symbol}/snapshot |
| Dividends / splits | corporate_actions | /v1/actions/{symbol} |
| Institutional holdings | institutional_holdings | /v1/holders/{symbol} |
| Short interest | short_interest | /v1/short-interest/{symbol} |

Keeps sourcing **externally** (this platform can't legally serve them from free
data): forward estimates, analyst price targets, LLM-derived peers, social
sentiment.
