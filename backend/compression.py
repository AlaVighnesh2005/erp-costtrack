"""Close compression resources on every response path in pinned Starlette.

Starlette 0.37 creates a GzipFile even for small/already-encoded responses and
does not close it on those paths or on errors. Python 3.14 can then finalize its
BytesIO first and report an unraisable exception. Keep the existing compression
behavior and make ownership explicit instead of suppressing those warnings.
"""
from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware as StarletteGZipMiddleware, GZipResponder


class GZipMiddleware(StarletteGZipMiddleware):
    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or "gzip" not in Headers(scope=scope).get("Accept-Encoding", ""):
            await self.app(scope, receive, send)
            return
        responder = GZipResponder(self.app, self.minimum_size, compresslevel=self.compresslevel)
        try:
            await responder(scope, receive, send)
        finally:
            try:
                responder.gzip_file.close()
            finally:
                responder.gzip_buffer.close()
