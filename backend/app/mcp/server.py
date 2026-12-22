"""MCP server: read-only tools by default, plus opt-in audited workspace tools.

By default, three tools browse the library (``list_sources``, ``list_folders``, ``list_children``)
and two look bookmarks up (``search_bookmarks``, ``get_bookmark``). Opt-in workspace organizing
tools are registered only when ``Settings.mcp_write_enabled`` is ``True``.
"""

import logging
from dataclasses import asdict
from typing import Any

from anyio import BrokenResourceError, ClosedResourceError
from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from starlette.concurrency import run_in_threadpool

from app.db import Database
from app.errors import ApiError
from app.mcp.workspace_tools import WORKSPACE_WRITE_INSTRUCTIONS, register_workspace_tools
from app.services import search
from app.services.library import folder_pages, ordered_nodes, resources, sources
from app.services.library.resources import ResourceDetail
from app.services.library.sources import SourceInfo
from app.services.web import cards, content_search, monitors, pages

INSTRUCTIONS = (
    "BookmarkFlow gives read-only access to the user's bookmarks. Call list_sources first to see "
    "which sources exist and to pick a source_id. list_folders then shows the folders of a source "
    "with their paths and bookmark counts, and list_children shows the folders and bookmarks "
    "inside one folder in stored order. search_bookmarks finds bookmarks by words in their "
    "title or address; get_bookmark returns one bookmark in full by its address or id."
)
STREAM_LOG = "mcp.server.streamable_http"
MAX_FOLDERS_SHOWN = 3
"""How many folder paths get_bookmark and search_bookmarks show for one bookmark."""
MAX_MCP_BODY_CHARS = 4000
MAX_MCP_INSIGHTS_LIMIT = 50

# The SDK sends a tool's docstring as its description exactly as written, indentation included.
# These functions sit inside ``build_mcp_server``, so their descriptions are separate strings.
LIST_SOURCES_DESCRIPTION = """\
List the imported bookmark sources: browser profiles and bookmark HTML files.

Call this first: it gives the source_id that list_folders takes.

Returns one object per source, in import order, with:
- id: the source id
- kind: chrome, edge, brave, chromium or html_file
- name: display name, such as "Chrome · 个人资料 1"
- item_count: number of bookmarks
- imported_at: UTC time of the last import, YYYY-MM-DDTHH:MM:SSZ
"""

LIST_FOLDERS_DESCRIPTION = """\
List bookmark folders, either of one source or of every source, in tree order.

Use it to browse by folder: every row carries the folder id and its full path (folder names
joined with " / ", for example "书签栏 / 开发"). Take source_id from list_sources.

Args:
    source_id: list only the folders of this source; omit it to list the folders of every
        source, in ascending source_id order.
    limit: how many folders to return, 1 to 500 (default 50); values above 500 are capped
        at 500, and zero or less returns an empty list.
    offset: how many folders to skip first (default 0); a negative offset counts as 0.

Pages are cut from the current library separately: walking several pages is not one fixed
revision if the library changes in between.

Returns folders in display order, parents before their children, each with:
- id: the folder id
- name: the folder's own name
- path: full path from the root folder of the source
- bookmark_count: bookmarks in the folder and in all its subfolders
- source_id, source_name: the source the folder belongs to
"""


LIST_CHILDREN_DESCRIPTION = """\
List one page of the children of a source folder, folders and bookmarks mixed.

Use it to walk a source mirror the way the browser stored it: every child carries its kind and
id, its parent, and the position it holds among its siblings. A bookmark also carries its
resource id, title and address; a folder has no resource fields. Take source_id from
list_sources and pass the folder id as parent_id, or omit parent_id for the source root.

Args:
    source_id: the source whose nodes to list.
    parent_id: the folder whose children to list; 0 (default) is the source root.
    limit: how many children to return, 1 to 500 (default 50).
    offset: how many children to skip (default 0).
    expected_revision: list only while the source is still at this revision; a changed source
        is an error.

Returns:
- items: one object per child, in stored order, with ref ({kind, id}), parent_id, position,
  title, resource_id, original_title, original_url, url, added_at and root_kind
- total, limit, offset: the count of all matching children and the page asked for
- order_fidelity: "original" or "legacy", how the source's order was recorded
- revision: the source snapshot revision, or null
"""


SEARCH_BOOKMARKS_DESCRIPTION = """\
Search the user's bookmarks by words that occur in a title or in an address.

Every word of the query must occur in the item; a word found in the title ranks above one found
only in the address. Use it for "find my bookmarks about X"; use get_bookmark once you know which
one you want.

Args:
    query: the words to look for, separated by spaces; empty lists the newest bookmarks first.
    limit: how many results to return, 1 to 50 (default 10).

Returns one object per bookmark, at most `limit` of them:
- id: the resource id
- title: the title, or the address while the bookmark has no title
- url: the address
- sources: names of the sources the bookmark comes from
- folders: up to three folder paths that hold it, such as "书签栏 / 开发"
- in_workspace: whether the user has filed it into the workspace
"""

GET_BOOKMARK_DESCRIPTION = """\
Look one bookmark up in full, by its address or by its id.

Args:
    url_or_id: the bookmark's address, or the numeric id returned by search_bookmarks.

Returns the bookmark, or {"error": "not found"} when nothing matches:
- id, title, url
- sources: names of the sources it comes from
- folders: up to three folder paths that hold it
- in_workspace: whether the user has filed it into the workspace
- added_at: when it was bookmarked (UTC, YYYY-MM-DDTHH:MM:SSZ), or null
"""


GET_PAGE_SNAPSHOT_DESCRIPTION = """\
Read the cached web page snapshot and health status for one bookmark resource (read-only).

Never triggers outbound network fetches and never returns server configuration.
Returns {"error": "not found"} when no active cached page exists for the resource.
"""

GET_KNOWLEDGE_CARDS_DESCRIPTION = """\
List verified knowledge cards cached for one bookmark resource's active snapshot (read-only).

Each card includes its method (e.g. offline_excerpt), summary, tags, and verbatim evidence quotes.
"""

SEARCH_PAGE_CONTENT_DESCRIPTION = """\
Search cached web page titles and bodies by keyword (read-only, never triggers fetches).

Args:
    query: keyword to search for.
    limit: maximum hits to return, 1 to 50 (default 10).

Returns matching snippets together with each bookmark's original sources.
"""

LIST_MONITOR_UPDATES_DESCRIPTION = """\
List active monitor tasks and recent change events (read-only, never triggers checks).

Args:
    task_id: optional monitor task id to filter events.
    limit: maximum tasks/events to return, 1 to 50 (default 20).
"""


class StreamCloseFilter(logging.Filter):
    """Keep the log clean when a session ends.

    Ending a session closes its event stream while the SDK's writer task is still waiting on it,
    and the SDK reports that as an error with a traceback on every disconnect of a client. Only
    that one record is dropped; other errors of the stream still reach the log.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        closing = record.exc_info is not None and record.exc_info[0] in (
            BrokenResourceError,
            ClosedResourceError,
        )
        return not (record.funcName == "standalone_sse_writer" and closing)


def build_mcp_server(db: Database) -> FastMCP:
    """Create the MCP server that reads ``db`` and register its tools.

    Each tool is an ``async`` function that hands the blocking service call to a worker thread:
    this version of the MCP SDK runs a synchronous tool on the event loop, which would hold up
    every other request for as long as the database is read.
    """
    quiet_session_end()
    instructions = (
        INSTRUCTIONS + WORKSPACE_WRITE_INSTRUCTIONS
        if db.settings.mcp_write_enabled
        else INSTRUCTIONS
    )
    mcp = FastMCP("BookmarkFlow", instructions=instructions)

    @mcp.tool(
        description=LIST_SOURCES_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def list_sources() -> list[dict[str, Any]]:
        found: list[SourceInfo] = await run_in_threadpool(sources.list_sources, db)
        return [
            {
                "id": source.id,
                "kind": source.kind,
                "name": source.name,
                "item_count": source.item_count,
                "imported_at": source.imported_at,
            }
            for source in found
        ]

    @mcp.tool(
        description=LIST_FOLDERS_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def list_folders(
        source_id: int | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        try:
            page = await run_in_threadpool(
                folder_pages.list_folder_page, db, source_id, limit, offset
            )
        except ApiError as exc:
            raise ToolError(f"{exc.message} 先调用 list_sources 查看可用的来源 id。") from exc
        return [asdict(folder) for folder in page]

    @mcp.tool(
        description=LIST_CHILDREN_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def list_children(
        source_id: int,
        parent_id: int = 0,
        limit: int = 50,
        offset: int = 0,
        expected_revision: int | None = None,
    ) -> dict[str, Any]:
        try:
            page = await run_in_threadpool(
                ordered_nodes.list_children,
                db,
                ordered_nodes.NodeScope(kind="source", source_id=source_id),
                parent_id,
                limit=limit,
                offset=offset,
                expected_revision=expected_revision,
            )
        except ApiError as exc:
            raise ToolError(exc.message) from exc
        return asdict(page)

    # Task B2b: add search_bookmarks(query, limit=10) and get_bookmark(url_or_id) here, following
    # the same two steps as above (service call in a thread, then plain dicts).

    @mcp.tool(
        description=SEARCH_BOOKMARKS_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def search_bookmarks(query: str, limit: int = 10) -> list[dict[str, Any]]:
        wanted = max(1, min(50, limit))
        return await run_in_threadpool(_search_rows, db, query, wanted)

    @mcp.tool(
        description=GET_BOOKMARK_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def get_bookmark(url_or_id: str) -> dict[str, Any]:
        found = await run_in_threadpool(resources.find_resource, db, url_or_id)
        return {"error": "not found"} if found is None else _bookmark(found)

    if db.settings.insights_enabled:
        _register_insights_tools(mcp, db)
    if db.settings.mcp_write_enabled:
        register_workspace_tools(mcp, db)

    return mcp


def _register_insights_tools(mcp: FastMCP, db: Database) -> None:
    """Register read-only competition-mode tools (never triggers fetches, never exposes config)."""

    @mcp.tool(
        description=GET_PAGE_SNAPSHOT_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def get_page_snapshot(resource_id: int) -> dict[str, Any]:
        try:
            view = await run_in_threadpool(pages.get_resource_page, db, resource_id)
        except ApiError as exc:
            raise ToolError(exc.message) from exc
        if view is None:
            return {"error": "not found"}
        snap_payload: dict[str, Any] | None = None
        if view.snapshot is not None:
            body = view.snapshot.body
            truncated = len(body) > MAX_MCP_BODY_CHARS
            snap_payload = {
                "id": view.snapshot.id,
                "url": view.snapshot.url,
                "title": view.snapshot.title,
                "body": body[:MAX_MCP_BODY_CHARS],
                "body_truncated": truncated,
                "captured_at": view.snapshot.captured_at,
                "link_count": len(view.snapshot.links),
            }
        return {
            "resource_id": view.resource_id,
            "url": view.url,
            "health_state": view.health_state,
            "checked_at": view.checked_at,
            "success_at": view.success_at,
            "failures": view.failures,
            "missing_count": view.missing_count,
            "status": view.status,
            "error": view.error,
            "snapshot": snap_payload,
        }

    @mcp.tool(
        description=GET_KNOWLEDGE_CARDS_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def get_knowledge_cards(resource_id: int) -> list[dict[str, Any]]:
        try:
            items = await run_in_threadpool(cards.list_resource_cards, db, resource_id)
        except ApiError as exc:
            raise ToolError(exc.message) from exc
        return [asdict(item) for item in items]

    @mcp.tool(
        description=SEARCH_PAGE_CONTENT_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def search_page_content(query: str, limit: int = 10) -> dict[str, Any]:
        wanted = max(1, min(MAX_MCP_INSIGHTS_LIMIT, limit))
        try:
            res = await run_in_threadpool(
                content_search.search_page_content, db, query, limit=wanted
            )
        except ApiError as exc:
            raise ToolError(exc.message) from exc
        return asdict(res)

    @mcp.tool(
        description=LIST_MONITOR_UPDATES_DESCRIPTION,
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def list_monitor_updates(
        task_id: int | None = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        wanted = max(1, min(MAX_MCP_INSIGHTS_LIMIT, limit))
        try:
            tasks = await run_in_threadpool(monitors.list_monitor_tasks, db, limit=wanted)
            events = await run_in_threadpool(
                monitors.list_monitor_events, db, task_id=task_id, limit=wanted
            )
        except ApiError as exc:
            raise ToolError(exc.message) from exc
        return {
            "tasks": [asdict(task) for task in tasks],
            "events": [asdict(event) for event in events],
        }


def quiet_session_end() -> None:
    """Install ``StreamCloseFilter`` on the SDK's stream logger, once per process."""
    logger = logging.getLogger(STREAM_LOG)
    if not any(isinstance(found, StreamCloseFilter) for found in logger.filters):
        logger.addFilter(StreamCloseFilter())


def _search_rows(db: Database, query: str, limit: int) -> list[dict[str, Any]]:
    """Bookmarks matching ``query``, each with the sources and folders it comes from.

    Hits and their details are read in one snapshot, so a bookmark committed between the
    two reads cannot appear as a hit with stale or missing details. The details of the
    whole page are fetched in one batch, so a search does not run one detail query per hit
    (F09).
    """
    with db.read_snapshot() as conn:
        page = search.search_resource_page(conn, query, [], [], limit, 0)
        details = resources.read_resource_details(conn, [row.id for row in page.items])
    return [_bookmark(details[row.id]) for row in page.items if row.id in details]


def _bookmark(detail: ResourceDetail) -> dict[str, Any]:
    """One bookmark as the tools return it; its times are the earliest the sources recorded."""
    times = sorted(item.added_at for item in detail.occurrences if item.added_at)
    return {
        "id": detail.id,
        "title": detail.title or detail.url,
        "url": detail.url,
        "sources": _unique(item.source_name for item in detail.occurrences),
        "folders": _unique(item.folder_path for item in detail.occurrences)[:MAX_FOLDERS_SHOWN],
        "in_workspace": detail.in_workspace,
        "added_at": times[0] if times else None,
    }


def _unique(values: Any) -> list[str]:
    """The values in order, each kept once, blanks left out."""
    seen: dict[str, None] = {}
    for value in values:
        if value:
            seen.setdefault(value, None)
    return list(seen)
