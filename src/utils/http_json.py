"""Bounded JSON responses from external HTTP services."""
import json
from time import monotonic

from requests import Response, TooManyRedirects


def reject_redirect(response: Response, **_kwargs) -> None:
    """Close redirect responses before Requests reads their body for Response.next."""
    if 300 <= response.status_code < 400:
        response.close()
        raise TooManyRedirects("HTTP redirect blocked. Use the final endpoint directly.", response=response)


def read_json_object(response: Response, *, max_bytes: int, deadline: float) -> dict:
    """Read a streamed JSON object, including the size after HTTP decompression."""
    body = bytearray()
    for chunk in response.iter_content(chunk_size=64 * 1024):
        if monotonic() >= deadline:
            raise TimeoutError("JSON response timed out")
        if len(body) + len(chunk) > max_bytes:
            raise ValueError("JSON response exceeds the size limit")
        body.extend(chunk)
    if monotonic() >= deadline:
        raise TimeoutError("JSON response timed out")
    data = json.loads(body)
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON object")
    return data
