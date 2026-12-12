"""BookmarkFlow FastAPI application entrypoint (D1 skeleton)."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .db import init_db
from .mcp_server import mcp
from .routers import analyze, bookmarks, content, health, import_export

# Create the MCP streamable app first; this lazily initializes
# mcp._session_manager, which we must start in this app's lifespan.
mcp_app = mcp.streamable_http_app()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    # StreamableHTTP session manager requires an active task group
    async with mcp._session_manager.run():
        yield


app = FastAPI(title="BookmarkFlow API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(bookmarks.router)
app.include_router(import_export.router)
app.include_router(content.router)
app.include_router(analyze.router)
app.include_router(health.router)

# MCP Server (Streamable HTTP) mounted in-process on /agent/mcp
# (the streamable app registers its own internal route at /mcp,
#  so the mount prefix must not itself be /mcp)
app.mount("/agent", mcp_app)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, reload=True)