"""HTTP API (FastAPI): REST + SSE over a `ServeEngine` (design §12, card C16)."""
from tle.api.app import create_app

__all__ = ["create_app"]
