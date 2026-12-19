from pathlib import Path
from typing import Any

import psycopg
from pgvector.psycopg import register_vector_async
from psycopg.rows import dict_row

from app.core.config import settings

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


async def open_async_conn(
    database_url: str | None = None,
    *,
    vector: bool = False,
) -> psycopg.AsyncConnection[dict[str, Any]]:
    conn = await psycopg.AsyncConnection.connect(
        database_url or settings.database_url,
        connect_timeout=5,
        row_factory=dict_row,
    )
    if vector:
        try:
            await register_vector_async(conn)
        except Exception:
            await conn.close()
            raise
    return conn


def init_db() -> None:
    schema_file = Path(settings.schema_path)
    if not schema_file.is_absolute():
        schema_file = _PROJECT_ROOT / schema_file

    sql = schema_file.read_text(encoding="utf-8").replace(
        "{{EMBEDDING_DIM}}", str(settings.embedding_dim)
    )
    with psycopg.connect(settings.database_url, connect_timeout=5) as conn:
        conn.execute(sql)


def check_db() -> bool:
    try:
        with psycopg.connect(settings.database_url, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        return True
    except psycopg.Error:
        return False
