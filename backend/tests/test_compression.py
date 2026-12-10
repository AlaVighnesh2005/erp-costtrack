"""Compression lifecycle and wire-format checks without database/network I/O."""
import asyncio
import gzip
import pytest
from backend import compression


@pytest.mark.parametrize("mode", ["small", "large", "encoded", "stream", "error"])
def test_compression_always_closes_resources_and_preserves_response(monkeypatch, mode):
    responders = []
    original = compression.GZipResponder
    def record(*args, **kwargs):
        responder = original(*args, **kwargs)
        responders.append(responder)
        return responder
    monkeypatch.setattr(compression, "GZipResponder", record)
    body = b"small" if mode == "small" else b"payload" * 1000
    messages = []

    async def application(scope, receive, send):
        if mode == "error":
            raise RuntimeError("Original application failure")
        headers = [(b"content-encoding", b"custom")] if mode == "encoded" else []
        await send({"type": "http.response.start", "status": 200, "headers": headers})
        await send({"type": "http.response.body", "body": body, "more_body": mode == "stream"})
        if mode == "stream":
            await send({"type": "http.response.body", "body": b"end", "more_body": False})

    async def receive(): return {"type": "http.request", "body": b""}
    async def send(message): messages.append(message)
    call = compression.GZipMiddleware(application, minimum_size=1000)(
        {"type": "http", "headers": [(b"accept-encoding", b"gzip")]}, receive, send)
    if mode == "error":
        with pytest.raises(RuntimeError, match="Original application failure"):
            asyncio.run(call)
    else:
        asyncio.run(call)
        encoded = b"".join(message.get("body", b"") for message in messages)
        if mode in ("large", "stream"):
            assert gzip.decompress(encoded) == body + (b"end" if mode == "stream" else b"")
        else:
            assert encoded == body
    assert len(responders) == 1
    assert responders[0].gzip_file.closed and responders[0].gzip_buffer.closed
