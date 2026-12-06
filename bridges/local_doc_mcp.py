"""Optional read-only MCP access to the local Paper Doc2X library."""

from contextlib import asynccontextmanager
from pathlib import Path
import sys

import aiosqlite
from mcp.server.fastmcp import FastMCP

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.config import data_path
from backend.app.db.models import block_record, document_record

server = FastMCP("paper-doc2x-library")


@asynccontextmanager
async def library():
    database = data_path() / "app.db"
    if not database.is_file():
        raise ValueError("Open Paper Doc2X to initialize the local library.")
    async with aiosqlite.connect(database.as_uri() + "?mode=ro", uri=True) as connection:
        connection.row_factory = aiosqlite.Row
        await connection.execute("PRAGMA busy_timeout=5000")
        yield connection


@server.tool()
async def list_papers() -> list[dict]:
    """List local paper IDs, metadata, and parse status."""
    async with library() as connection:
        rows = await connection.execute_fetchall(
            "SELECT id, title, filename, page_count, status, meta_json FROM documents ORDER BY created_at DESC"
        )
    return [document_record(row) for row in rows]


@server.tool()
async def get_page_blocks(doc_id: str, page_no: int) -> list[dict]:
    """Read the original, translated, and formula-guarded blocks of one local page."""
    if page_no < 1:
        raise ValueError("Page numbers start at 1.")
    async with library() as connection:
        rows = await connection.execute_fetchall(
            """SELECT * FROM blocks WHERE doc_id = ? AND page_no = ?
               AND block_type != 'header_footer' ORDER BY order_idx""", (doc_id, page_no)
        )
    return [block_record(row) for row in rows]


if __name__ == "__main__":
    server.run(transport="stdio")
