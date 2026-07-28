"""Synchronous findata API client (httpx). Methods mirror the /v1 endpoints and
return parsed JSON dicts (shapes match src/api/models.py). Handles auth, rate-limit
429s, and error envelopes.
"""
from __future__ import annotations

from typing import Any

import httpx


class FindataError(RuntimeError):
    """Non-2xx API response. `status` is the HTTP code, `detail` the API message."""

    def __init__(self, status: int, detail: str):
        super().__init__(f"[{status}] {detail}")
        self.status = status
        self.detail = detail


class FindataClient:
    def __init__(self, base_url: str = "https://api.findata.example", *, api_key: str,
                 timeout: float = 30.0, transport: httpx.BaseTransport | None = None):
        self._c = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport,
            headers={"X-API-Key": api_key, "User-Agent": "findata-sdk/0.1"},
        )

    # --- lifecycle ----------------------------------------------------------
    def close(self) -> None:
        self._c.close()

    def __enter__(self) -> FindataClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- core ---------------------------------------------------------------
    def _get(self, path: str, params: dict | None = None) -> dict[str, Any]:
        r = self._c.get(path, params=params)
        if r.is_success:
            return r.json()
        try:
            detail = r.json().get("detail", r.text)
        except Exception:  # noqa: BLE001 - non-JSON error body
            detail = r.text
        raise FindataError(r.status_code, detail)

    # --- discovery / screening ---------------------------------------------
    def catalog(self, category: str | None = None) -> dict[str, Any]:
        return self._get("/v1/catalog", {"category": category} if category else None)

    def rank(self, metric: str, *, desc: bool = True, limit: int = 50,
             offset: int = 0) -> dict[str, Any]:
        return self._get("/v1/rank", {"metric": metric, "desc": desc,
                                      "limit": limit, "offset": offset})

    def screen(self, filters: list[str], *, order_by: str | None = None, desc: bool = True,
               limit: int = 50, offset: int = 0) -> dict[str, Any]:
        params: dict[str, Any] = {"filter": filters, "desc": desc,
                                  "limit": limit, "offset": offset}
        if order_by:
            params["order_by"] = order_by
        return self._get("/v1/screen", params)

    def compare(self, symbols: list[str], metrics: list[str]) -> dict[str, Any]:
        return self._get("/v1/compare", {"symbols": ",".join(symbols),
                                        "metrics": ",".join(metrics)})

    # --- per-symbol ---------------------------------------------------------
    def metric(self, symbol: str, metric: str) -> dict[str, Any]:
        return self._get(f"/v1/metrics/{symbol}", {"metric": metric})

    def statements(self, symbol: str, *, statement: str = "income",
                   period: str = "quarterly") -> dict[str, Any]:
        return self._get(f"/v1/statements/{symbol}",
                         {"statement": statement, "period": period})

    def holders(self, symbol: str, *, limit: int = 25) -> dict[str, Any]:
        return self._get(f"/v1/holders/{symbol}", {"limit": limit})

    def eod(self, symbol: str, start: str, end: str) -> dict[str, Any]:
        return self._get(f"/v1/eod/{symbol}", {"from": start, "to": end})

    # --- account ------------------------------------------------------------
    def usage(self) -> dict[str, Any]:
        return self._get("/v1/usage")
