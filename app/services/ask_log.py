"""
Every question asked in the chat, kept in the database for
ASK_QUESTION_RETENTION_DAYS: what visitors ask, longer than Loki's week of
logs, and readable in the admin area. No address or other identifier of
the visitor is stored.
"""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Literal

from loguru import logger
from sqlalchemy import Select, delete, func, select

from core import config
from db.models.ask import AskQuestion
from db.session import SessionLocal


@dataclass
class Entry:
    question: str
    quote: str | None
    page: str | None
    answer: str
    citations: list[dict[str, Any]]
    status: str  # answered | error
    truncated: bool
    output_tokens: int | None
    duration_ms: int
    admin: bool
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


async def record(entry: Entry) -> None:
    """
    Store a question, and forget those past the retention period. Called
    after the answer is sent; a database problem is logged, never raised,
    since the visitor already has the answer.
    """
    try:
        async with SessionLocal() as db:
            db.add(AskQuestion(**entry.__dict__))
            cutoff = entry.created_at - timedelta(
                days=config.ASK_QUESTION_RETENTION_DAYS
            )
            await db.execute(
                delete(AskQuestion)
                .where(AskQuestion.created_at < cutoff)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
    except Exception as error:
        logger.warning(f"Ask: could not store the question: {error!r}")


Who = Literal["visitors", "admin", "all"]
Rating = Literal["good", "bad", "none"]


def listing(
    *,
    who: Who = "visitors",
    uncited: bool = False,
    passage: bool = False,
    failed: bool = False,
    rating: Rating | None = None,
    since: date | None = None,
    until: date | None = None,
) -> Select[tuple[AskQuestion]]:
    """
    The questions kept, newest first, as the admin's Questions page and the
    MCP server's list_ask_questions read them. `who`: the visitors, the
    owner trying the chat, or both. `uncited`: answers citing nothing.
    `passage`: questions about a highlighted passage. `failed`: answers cut
    off or broken off. `rating`: the owner's, "none" for those not rated.
    `since` and `until`: UTC days, both included.
    """
    query = select(AskQuestion)
    if who != "all":
        query = query.where(AskQuestion.admin.is_(who == "admin"))
    if uncited:
        query = query.where(func.jsonb_array_length(AskQuestion.citations) == 0)
    if passage:
        query = query.where(AskQuestion.quote.isnot(None))
    if failed:
        query = query.where(
            (AskQuestion.status != "answered") | AskQuestion.truncated.is_(True)
        )
    if rating == "none":
        query = query.where(AskQuestion.rating.is_(None))
    elif rating:
        query = query.where(AskQuestion.rating == rating)
    if since is not None:
        query = query.where(AskQuestion.created_at >= start_of(since))
    if until is not None:
        query = query.where(AskQuestion.created_at < start_of(until + timedelta(1)))
    return query.order_by(AskQuestion.created_at.desc(), AskQuestion.id)


def start_of(day: date) -> datetime:
    return datetime.combine(day, time(), tzinfo=timezone.utc)
