"""
What visitors asked the site's chat ("ask about my work") and how it
answered, as the admin's Questions page lists them (services/ask_log.py).
Read-only: rating answers stays in the admin area, and reading them here
marks nothing as seen, so the admin's count of new questions is kept.
"""

from datetime import date, timezone
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.paginator import count
from db.models.ask import AskQuestion
from mcp_server.common import READ
from services import ask_log

MAX_LIMIT = 100

Day = Annotated[
    date | None,
    Field(description="A UTC day, e.g. '2026-12-01', included"),
]


def plain(row: AskQuestion, answers: bool) -> dict[str, Any]:
    found: dict[str, Any] = {
        "id": str(row.id),
        # UTC, like the days it is filtered by, whatever the session's zone.
        "created_at": row.created_at.astimezone(timezone.utc).isoformat(),
        "question": row.question,
        "quote": row.quote,
        "page": row.page,
    }
    if answers:
        found["answer"] = row.answer
    found |= {
        "citations": row.citations,
        "status": row.status,
        "truncated": row.truncated,
        "output_tokens": row.output_tokens,
        "duration_ms": row.duration_ms,
        "admin": row.admin,
        "rating": row.rating,
    }
    return found


def register(server: MCPServer, sessions: async_sessionmaker[AsyncSession]) -> None:
    @server.tool(annotations=READ)
    async def list_ask_questions(
        who: Annotated[
            ask_log.Who,
            Field(description="The visitors, the owner trying the chat, or both"),
        ] = "visitors",
        since: Day = None,
        until: Day = None,
        uncited: Annotated[
            bool, Field(description="Only answers that cite nothing")
        ] = False,
        passage: Annotated[
            bool, Field(description="Only questions about a highlighted passage")
        ] = False,
        failed: Annotated[
            bool, Field(description="Only answers cut off or broken off")
        ] = False,
        rating: Annotated[
            ask_log.Rating | None,
            Field(description="The owner's rating; 'none' for those not rated"),
        ] = None,
        answers: Annotated[
            bool,
            Field(
                description="False leaves the answers out, to go through "
                "many questions alone"
            ),
        ] = True,
        limit: Annotated[int, Field(ge=1, le=MAX_LIMIT)] = 50,
        offset: Annotated[int, Field(ge=0)] = 0,
    ) -> dict[str, Any]:
        """
        The questions asked in the site's chat, newest first, with the
        answer each got, what it cited (ids like P3 change with the content;
        the title and url say what was meant), whether it was cut off at the
        token limit or broke off, and the owner's rating. `total` is how
        many match, for paging with `offset`. Only the last
        ASK_QUESTION_RETENTION_DAYS are kept; no visitor's address is.
        """
        if since and until and since > until:
            raise ToolError(f"since ({since}) is after until ({until}).")
        query = ask_log.listing(
            who=who,
            uncited=uncited,
            passage=passage,
            failed=failed,
            rating=rating,
            since=since,
            until=until,
        )
        async with sessions() as db:
            total = await count(db, query)
            rows = await db.scalars(query.offset(offset).limit(limit))
            return {
                "total": total,
                "offset": offset,
                "questions": [plain(row, answers) for row in rows],
            }
