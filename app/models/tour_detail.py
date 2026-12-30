import uuid
from typing import Any
from sqlalchemy import ForeignKey, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship, reconstructor
from app.models.base import UUIDEntity


class TourDetail(UUIDEntity):
    __tablename__ = "tour_details"

    variant_id: Mapped[uuid.UUID] = mapped_column(
            ForeignKey(
                "tour_variants.id",
                ondelete="CASCADE",
            ),
            unique=True,
            nullable=False,
            index=True,
    )
        
    banner: Mapped[str | dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
    )

    gallery: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
    )
    
    highlights: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
    )
    
    inclusions: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
    )
    
    exclusions: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
    )
    
    itinerary: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
    )
    
    route_stops: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
    )  

    brochure_url: Mapped[str | None] = mapped_column(Text, nullable=True)

    faqs: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
    )

    travel_memories: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
    )

# ── Relationships ───────────────────────────────────────────────────────
    variant = relationship(
        "TourVariant",
        back_populates="details",
    )

    @reconstructor
    def _normalize_json_collections(self) -> None:
        for field in (
            "gallery",
            "highlights",
            "inclusions",
            "exclusions",
            "itinerary",
            "route_stops",
            "faqs",
            "travel_memories",
        ):
            if getattr(self, field) is None:
                setattr(self, field, [])