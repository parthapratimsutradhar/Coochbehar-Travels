from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.models.destination import Destination
from app.schemas.destination import DestinationPublicResponse
from app.schemas.pagination import PaginatedResponse, PaginationMeta


router = APIRouter(prefix="/public/destinations", tags=["Public - Destinations"])


@router.get(
    "",
    response_model=PaginatedResponse[DestinationPublicResponse],
)
def list_public_destinations(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    search: str | None = Query(None),
    db: Session = Depends(get_db),
):
    stmt = select(Destination).where(Destination.is_active.is_(True))
    if search:
        term = f"%{search.strip()}%"
        stmt = stmt.where(
            Destination.name.ilike(term)
            | Destination.slug.ilike(term)
            | Destination.country.ilike(term)
        )
    stmt = stmt.order_by(Destination.name.asc())
    total_items = len(db.scalars(stmt).all())
    items = db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)).all()
    total_pages = (total_items + page_size - 1) // page_size if total_items else 0
    return PaginatedResponse(
        message="Destinations fetched successfully",
        data=[DestinationPublicResponse.model_validate(item) for item in items],
        pagination=PaginationMeta(
            current_page=page,
            page_size=page_size,
            total_items=total_items,
            total_pages=total_pages,
            has_next=page < total_pages,
            has_previous=page > 1,
        ),
    )
