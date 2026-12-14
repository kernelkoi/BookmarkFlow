"""MCP server: read-only tools over the service layer, the same one the REST API uses.

Three tools browse the library (``list_sources``, ``list_folders``, ``list_children``) and two
look bookmarks up (``search_bookmarks``, ``get_bookmark``). Nothing here writes.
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
from app.services import search
from app.services.library import ordered_nodes, resources, sources
from app.services.library.resources import ResourceDetail
from app.services.library.sources import FolderNode, SourceInfo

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
        source, in source order.
    limit: at most this many folders (1 to 500); omit to list them all.
    offset: skip this many folders first (default 0), for paging a large library.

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
    mcp = FastMCP("BookmarkFlow", instructions=INSTRUCTIONS)

    @mcp.tool(description=LIST_SOURCES_DESCRIPTION)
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

    @mcp.tool(description=LIST_FOLDERS_DESCRIPTION)
    async def list_folders(
        source_id: int | None = None,
        limit: int | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        try:
            rows = await run_in_threadpool(_folder_rows, db, source_id)
        except ApiError as exc:
            raise ToolError(f"{exc.message} 先调用 list_sources 查看可用的来源 id。") from exc
        start = max(0, offset)
        if limit is None:
            return rows[start:]
        return rows[start : start + max(0, min(500, limit))]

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

    @mcp.tool(description=SEARCH_BOOKMARKS_DESCRIPTION)
    async def search_bookmarks(query: str, limit: int = 10) -> list[dict[str, Any]]:
        wanted = max(1, min(50, limit))
        return await run_in_threadpool(_search_rows, db, query, wanted)

    @mcp.tool(description=GET_BOOKMARK_DESCRIPTION)
    async def get_bookmark(url_or_id: str) -> dict[str, Any]:
        found = await run_in_threadpool(resources.find_resource, db, url_or_id)
        return {"error": "not found"} if found is None else _bookmark(found)

    return mcp


def quiet_session_end() -> None:
    """Install ``StreamCloseFilter`` on the SDK's stream logger, once per process."""
    logger = logging.getLogger(STREAM_LOG)
    if not any(isinstance(found, StreamCloseFilter) for found in logger.filters):
        logger.addFilter(StreamCloseFilter())


def _folder_rows(db: Database, source_id: int | None) -> list[dict[str, Any]]:
    """Folders of the source ``source_id``, or of every source, flattened from their trees.

    An unknown ``source_id`` raises ``source_not_found``.
    """
    wanted = sources.list_sources(db) if source_id is None else [sources.get_source(db, source_id)]
    listed: list[tuple[SourceInfo, FolderNode]] = []
    for source in wanted:
        nodes: list[FolderNode] = []
        _flatten(sources.get_source_tree(db, source.id), nodes)
        listed.extend((source, node) for node in nodes)
    paths = sources.get_folder_paths(db, [node.id for _, node in listed])
    return [
        {
            "id": node.id,
            "name": node.name,
            "path": paths.get(node.id, node.name),
            "bookmark_count": node.total,
            "source_id": source.id,
            "source_name": source.name,
        }
        for source, node in listed
    ]


def _flatten(nodes: list[FolderNode], out: list[FolderNode]) -> None:
    """Append ``nodes`` to ``out`` depth first: a folder, then its own subfolders."""
    for node in nodes:
        out.append(node)
        _flatten(node.children, out)


def _search_rows(db: Database, query: str, limit: int) -> list[dict[str, Any]]:
    """Bookmarks matching ``query``, each with the sources and folders it comes from.

    The details of the whole page are fetched in one batch, so a search does not run one
    detail query per hit (F09).
    """
    page = search.search_resources(db, query, limit=limit)
    details = resources.get_resource_details(db, [row.id for row in page.items])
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
