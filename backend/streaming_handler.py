"""Lambda entry points for the streaming Function URL (task 3.3). Deploys separately from handler.py.

* ``stream_handler(event, write, context=None)``: for a RESPONSE_STREAM runtime. ``write(bytes)`` is
  called once per NDJSON line as events happen; the return value is ``{"statusCode", "headers"}`` for
  the response metadata. A ``write`` failure (client went away) closes the event stream; a result that
  was already saved stays saved and is re-delivered for the same requestId.
* ``handler(event, context=None)``: buffered Lambda response with the same NDJSON body. Used when the
  Function URL is not in streaming mode; the client then just sees the completed result.
"""
import json

import streaming_adapter


def _line(event: dict) -> bytes:
    return (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")


def stream_handler(event, write, context=None, start=None) -> dict:
    """`start(status, headers)` (optional) is called once before the first byte is written."""
    status, headers, events = streaming_adapter.handle(event)
    if start is not None:
        start(status, headers)
    if events is not None:
        try:
            for item in events:
                write(_line(item))
        finally:
            close = getattr(events, "close", None)
            if close is not None:
                close()
    return {"statusCode": status, "headers": headers}


def handler(event, context=None) -> dict:
    status, headers, events = streaming_adapter.handle(event)
    body = "" if events is None else "".join(_line(item).decode("utf-8") for item in events)
    return {"statusCode": status, "headers": headers, "body": body}
