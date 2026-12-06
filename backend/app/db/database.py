from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite


class Database:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.docs_dir = data_dir / "docs"
        self.path = data_dir / "app.db"

    async def initialize(self):
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.docs_dir.mkdir(mode=0o700, exist_ok=True)
        async with self.connect() as connection:
            await connection.execute("PRAGMA journal_mode=WAL")
            await connection.executescript(Path(__file__).with_name("schema.sql").read_text())
        self.path.chmod(0o600)

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        async with aiosqlite.connect(self.path) as connection:
            connection.row_factory = aiosqlite.Row
            await connection.execute("PRAGMA foreign_keys=ON")
            await connection.execute("PRAGMA busy_timeout=5000")
            yield connection

    def document_dir(self, doc_id: str) -> Path:
        return self.docs_dir / doc_id
