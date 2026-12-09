import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from pathlib import Path
import sqlite3

import aiosqlite


class Database:
    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self.docs_dir = data_dir / "docs"
        self.path = data_dir / "app.db"
        self._write_lock = asyncio.Lock()

    def _secure_files(self):
        for suffix in ("", "-wal", "-shm"):
            target = Path(f"{self.path}{suffix}")
            with suppress(OSError):
                if target.exists():
                    target.chmod(0o600)

    async def initialize(self):
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.docs_dir.mkdir(mode=0o700, exist_ok=True)
        async with self.connect() as connection:
            await connection.execute("PRAGMA journal_mode=WAL")
            await connection.execute("PRAGMA synchronous=NORMAL")
            await connection.executescript(Path(__file__).with_name("schema.sql").read_text())
        self._secure_files()

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        async with aiosqlite.connect(self.path, timeout=15.0) as connection:
            connection.row_factory = aiosqlite.Row
            await connection.execute("PRAGMA foreign_keys=ON")
            await connection.execute("PRAGMA busy_timeout=15000")
            await connection.execute("PRAGMA synchronous=NORMAL")
            yield connection

    @asynccontextmanager
    async def write_connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialize in-process write transactions to prevent SQLite lock storms."""
        async with self._write_lock, self.connect() as connection:
            yield connection

    async def run_write(self, operation, *, retries: int = 5):
        """Run an async write callback with serialization, commit/rollback, and lock-contention retries."""
        for attempt in range(retries):
            try:
                async with self._write_lock, self.connect() as connection:
                    try:
                        result = await operation(connection)
                        if connection.in_transaction:
                            await connection.commit()
                        return result
                    except BaseException:
                        if connection.in_transaction:
                            with suppress(Exception):
                                await connection.rollback()
                        raise
            except sqlite3.OperationalError as error:
                if "locked" not in str(error).lower() or attempt == retries - 1:
                    raise
                await asyncio.sleep(0.08 * (attempt + 1))

    def document_dir(self, doc_id: str) -> Path:
        return self.docs_dir / doc_id
