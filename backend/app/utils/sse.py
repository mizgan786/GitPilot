"""Server-Sent Events framing compatible with the frontend's ``lib/stream-chat.ts`` parser.

That parser splits on blank lines, reads ``event:`` / ``data:`` lines and runs
``JSON.parse`` on the data, so every payload here is JSON (a string payload is a
JSON string, e.g. ``"[DONE]"``). ``json.dumps`` never emits raw newlines, so each
event is exactly one ``data:`` line.
"""

from __future__ import annotations

import json
from typing import Any

SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",  # tell nginx-style proxies not to buffer
}


def format_sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
