# equifolio-data MCP server

Gives AI agents (Claude Desktop, Claude Code, any MCP client) read-only access to
equifolio-data: company fundamentals computed from SEC filings.

**Prototype status:** local, stdio only, one API key per server process.

## How it works

The server holds no data. Each tool makes one or two calls to the equifolio-data
API with **the caller's own API key**, then trims the answer for an agent:
- every figure keeps its period and filing date;
- licensing terms (`use_restriction`, `source`) pass through verbatim.

Because it uses the caller's key, the plan's daily quota, its history depth and
the licensing gate in `src/api/licensing.py` apply exactly as they do to any API
customer. Only issue it customer-plan keys (`free`, `pro`), never `internal`
ones: an internal key is exempt from the redistribution gate.

## Tools

| Tool | What it answers |
|---|---|
| `find_company` | Ticker from a company or fund name |
| `company_profile` | Sector, industry, CEO, description; trailing-year figures vs the year before |
| `financial_statements` | Income, balance sheet or cash flow as filed, per period |
| `list_metrics` | The metric ids the other tools accept |
| `compare_companies` | Latest metrics side by side |
| `metric_history` | One metric over time |
| `explain_metric` | Formula and the filed facts behind a figure, with filing links |
| `screen_stocks` | Companies meeting every condition (`roe:gte:20`, …) |
| `find_peers` | Same SEC industry, closest in size |
| `company_guidance` | Filed outlook and its restatements, with the source sentence |
| `sec_filings` | Recent 8-K material events |
| `insider_activity` | Form 4 buying and selling by month |
| `market_feed` | Market-wide feeds: insider buys, deals, dilution, guidance changes, earnings releases, activist stakes |
| `api_usage` | Plan and requests left today |

All tools are annotated read-only.

## Run it locally

```bash
cd mcp
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/pytest -q
```

Mint a customer-plan key on the running stack:

```bash
docker compose exec -T api python -m src.cli create-api-key --plan pro --email you@example.com
```

Put it in `mcp/.env` (gitignored):

```
EQUIFOLIO_DATA_URL=http://localhost:8010
EQUIFOLIO_DATA_API_KEY=ak_...
```

### Claude Code

```bash
claude mcp add equifolio-data \
  -e EQUIFOLIO_DATA_URL=http://localhost:8010 \
  -e EQUIFOLIO_DATA_API_KEY=ak_... \
  -- /absolute/path/to/equifolio-data/mcp/.venv/bin/python -m equifolio_data_mcp
```

### Claude Desktop

In `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "equifolio-data": {
      "command": "/absolute/path/to/equifolio-data/mcp/.venv/bin/python",
      "args": ["-m", "equifolio_data_mcp"],
      "env": {
        "EQUIFOLIO_DATA_URL": "http://localhost:8010",
        "EQUIFOLIO_DATA_API_KEY": "ak_..."
      }
    }
  }
}
```

## Before it is hosted

- **Transport and auth:** a remote server needs streamable HTTP, with the key
  taken per request (an `X-API-Key` header, or OAuth) instead of one key from
  the environment.
- **Rate limits:** agents call tools in loops. Watch quota use per key, and
  consider counting a tool call that fans out to several API requests as one.
- **Terms:** the Terms of Service need to cover agent access, and say that
  results are research data, not advice.
