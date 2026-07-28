"""findata API client SDK.

    from findata import FindataClient
    with FindataClient("https://api.example.com", api_key="ak_...") as fd:
        print(fd.rank("roe", limit=10))
        print(fd.compare(["AAPL", "MSFT"], ["net_margin", "roe"]))
"""
from findata.client import FindataClient, FindataError

__all__ = ["FindataClient", "FindataError"]
__version__ = "0.1.0"
