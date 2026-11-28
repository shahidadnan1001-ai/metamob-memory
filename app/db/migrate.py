"""Apply SQL migrations in order as the superuser, then set metamob_app's password
from APP_DATABASE_URL. Usage: python -m app.db.migrate [--reset]"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from urllib.parse import urlparse

import asyncpg

from app.config import settings

MIGRATIONS = Path(__file__).parent / "migrations"


async def main(reset: bool = False) -> None:
    conn = await asyncpg.connect(settings.database_url)
    try:
        if reset:
            await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
            print("schema reset")
        await conn.execute("CREATE TABLE IF NOT EXISTS schema_migrations (name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ DEFAULT now())")
        done = {r["name"] for r in await conn.fetch("SELECT name FROM schema_migrations")}
        for f in sorted(MIGRATIONS.glob("*.sql")):
            if f.name in done:
                continue
            async with conn.transaction():
                await conn.execute(f.read_text())
                await conn.execute("INSERT INTO schema_migrations(name) VALUES ($1)", f.name)
            print(f"applied {f.name}")
        pw = urlparse(settings.app_database_url).password or "metamob_app_pw"
        await conn.execute(f"ALTER ROLE metamob_app PASSWORD '{pw.replace(chr(39), chr(39) * 2)}'")
        await conn.execute("REVOKE ALL ON schema_migrations FROM metamob_app")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(main(reset="--reset" in sys.argv))
