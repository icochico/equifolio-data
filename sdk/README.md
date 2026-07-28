# findata-sdk

Python client for the findata API.

```bash
pip install ./sdk        # or: pip install findata-sdk (once published)
```

```python
from findata import FindataClient, FindataError

with FindataClient("https://api.example.com", api_key="ak_...") as fd:
    fd.rank("roe", limit=10)                       # top 10 by return on equity
    fd.screen(["roe:gte:15", "net_margin:gte:20"], order_by="roe")
    fd.compare(["AAPL", "MSFT"], ["net_margin", "roe"])
    fd.metric("AAPL", "net_margin")                # time series
    fd.statements("AAPL", period="quarterly")
    fd.usage()                                     # plan + remaining quota

    try:
        fd.rank("not_a_metric")
    except FindataError as e:
        print(e.status, e.detail)                  # 400 unknown metric ...
```

Response shapes match the server's OpenAPI schema (`/openapi.json`), so `/docs`
and any generated client stay in sync. Rate-limit exhaustion raises
`FindataError` with status `429`.
