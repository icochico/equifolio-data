"""The equifolio-data API, as the MCP server calls it.

Every request carries the caller's own API key. The server holds no data and
no privileges of its own: plan limits, history depth and the licensing gate
(`src/api/licensing.py`) apply exactly as they do to any API customer, so
nothing reaches an agent that the key could not fetch directly.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.mcpserver.exceptions import ToolError

DEFAULT_URL = "http://localhost:8010"


class EquifolioData:
    def __init__(
        self, base_url: str, api_key: str, *, transport: httpx.AsyncBaseTransport | None = None
    ):
        if not api_key:
            raise ValueError("an equifolio-data API key is required (EQUIFOLIO_DATA_API_KEY)")
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"X-API-Key": api_key, "User-Agent": "equifolio-data-mcp/0.1"},
            timeout=30.0,
            transport=transport,
        )

    @classmethod
    def from_env(cls) -> EquifolioData:
        return cls(
            os.environ.get("EQUIFOLIO_DATA_URL", DEFAULT_URL),
            os.environ.get("EQUIFOLIO_DATA_API_KEY", ""),
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(
        self, path: str, params: dict[str, Any] | list[tuple[str, Any]] | None = None
    ) -> Any:
        """GET `/v1{path}`; an API refusal becomes a tool error the agent can read."""
        if isinstance(params, dict):
            params = {k: v for k, v in params.items() if v is not None}
        try:
            r = await self._http.get(f"/v1{path}", params=params)
        except httpx.HTTPError as e:
            raise ToolError(f"equifolio-data is unreachable ({type(e).__name__})") from e
        if r.status_code == 200:
            return r.json()
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise ToolError(_explain(r.status_code, detail))


def _explain(status: int, detail: Any) -> str:
    if status == 401:
        return "The equifolio-data API key was rejected. Check EQUIFOLIO_DATA_API_KEY."
    if status == 403:
        return f"Not available on this API key: {detail}"
    if status == 404:
        return f"Not found: {detail}"
    if status == 429:
        return "This API key has used its daily request allowance. It resets at midnight UTC."
    return f"equifolio-data returned {status}: {detail}"
