import logging
from datetime import datetime
from typing import Literal

import psycopg
from pydantic import BaseModel

from app.core.config import settings
from app.db.database import open_async_conn

logger = logging.getLogger(__name__)

ChatRole = Literal["user", "assistant"]


class ChatStorageError(RuntimeError):
    pass


class ChatMessageRecord(BaseModel):
    id: int
    session_id: str
    role: ChatRole
    content: str
    created_at: datetime


class ChatStore:
    def __init__(self, database_url: str | None = None) -> None:
        self._database_url = database_url or settings.database_url

    async def get_recent_messages(
        self, session_id: str, limit: int = 10
    ) -> list[ChatMessageRecord]:
        if limit < 1:
            return []

        try:
            async with await open_async_conn(self._database_url) as conn:
                cur = await conn.execute(
                    """
                    SELECT id, session_id, role, content, created_at
                    FROM chat_messages
                    WHERE session_id = %s
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (session_id, limit),
                )
                rows = await cur.fetchall()
                return [ChatMessageRecord.model_validate(row) for row in reversed(rows)]
        except (psycopg.Error, OSError) as exc:
            logger.exception("Failed to load chat history for session %s", session_id)
            raise ChatStorageError("Database unavailable.") from exc

    async def save_turn(
        self, session_id: str, user_content: str, assistant_content: str
    ) -> None:
        try:
            async with await open_async_conn(self._database_url) as conn:
                await conn.execute(
                    """
                    INSERT INTO chat_messages (session_id, role, content)
                    VALUES (%s, 'user', %s), (%s, 'assistant', %s)
                    """,
                    (session_id, user_content, session_id, assistant_content),
                )
        except (psycopg.Error, OSError) as exc:
            logger.exception("Failed to save chat turn for session %s", session_id)
            raise ChatStorageError("Failed to save chat history.") from exc
