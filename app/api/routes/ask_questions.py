"""The chat's questions in the admin area: what visitors asked, the owner's
ratings of the answers (services/ask_log.py stores them), and how many
visitors asked since each admin last looked."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from api.dependencies import CurrentAdmin
from core.paginator import count, paginate
from db.dependency import DB
from db.models.admin_seen import AdminSeen
from db.models.ask import AskQuestion
from db.rows import get_or_raise
from schemas.ask_questions import (
    AskQuestionRating,
    AskQuestionResponse,
    NewQuestions,
    SeenQuestions,
)
from services import ask_log

router = APIRouter()

PAGE = "questions"


async def last_seen(db: AsyncSession, admin: str) -> datetime | None:
    row = await db.get(AdminSeen, (admin, PAGE))
    return row.seen_at if row else None


@router.get("/admin/ask/questions/new")
async def new_questions(admin: CurrentAdmin, db: DB):
    """How many visitors asked since this admin last opened Questions."""
    since = await last_seen(db, admin)
    query = select(AskQuestion).where(AskQuestion.admin.is_(False))
    if since is not None:
        query = query.where(AskQuestion.created_at > since)
    return {"data": NewQuestions(count=await count(db, query), since=since)}


@router.post("/admin/ask/questions/seen")
async def mark_questions_seen(admin: CurrentAdmin, db: DB):
    """Opening Questions: what came in after the time returned is new."""
    row = await db.get(AdminSeen, (admin, PAGE))
    previous = row.seen_at if row else None
    now = datetime.now(timezone.utc)
    if row is None:
        db.add(AdminSeen(email=admin, page=PAGE, seen_at=now))
    else:
        row.seen_at = now
    await db.commit()
    return {"data": SeenQuestions(previous=previous)}


@router.get("/admin/ask/questions")
async def list_questions(
    _admin: CurrentAdmin,
    db: DB,
    who: Annotated[ask_log.Who, Query()] = "visitors",
    uncited: Annotated[
        bool, Query(description="Only answers that cite nothing")
    ] = False,
    passage: Annotated[
        bool, Query(description="Only questions about a passage")
    ] = False,
    failed: Annotated[
        bool, Query(description="Only answers cut off or broken off")
    ] = False,
    rating: Annotated[ask_log.Rating | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
):
    """Newest first."""
    query = ask_log.listing(
        who=who, uncited=uncited, passage=passage, failed=failed, rating=rating
    )
    return await paginate(db, query, AskQuestionResponse, offset, limit)


@router.patch("/admin/ask/questions/{id}")
async def rate_question(
    id: UUID,
    body: AskQuestionRating,
    _admin: CurrentAdmin,
    db: DB,
):
    row = await get_or_raise(db, AskQuestion, id, "Question")
    row.rating = body.rating
    await db.commit()
    await db.refresh(row)
    return {"data": AskQuestionResponse.model_validate(row)}
