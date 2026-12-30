import uuid
from sqlalchemy import Boolean, Date, ForeignKey, Index, Integer, JSON, Numeric, String, text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from app.models.base import ActiveEntity
from decimal import Decimal
from datetime import date


class TourVariant(ActiveEntity):
    __tablename__ = "tour_variants"
    __table_args__ = (
        Index(
            "uq_tour_variants_single_default_per_package",
            "package_id",
            unique=True,
            postgresql_where=text("is_default = true"),
            sqlite_where=text("is_default = 1"),
        ),
    )

    package_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(
            "tour_packages.id",
            ondelete="CASCADE",
        ),
        index=True,
        nullable=False,
    )

    slug: Mapped[str] = mapped_column(
        String(255),
        unique=True,
        index=True,
        nullable=False,
    )

    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )

    season_name: Mapped[str | None] = mapped_column(
        String(100),
    )

    valid_from: Mapped[date] = mapped_column(
        Date,
        nullable=False,
    )

    valid_to: Mapped[date] = mapped_column(
        Date,
        nullable=False,
    )

    duration_days: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    duration_nights: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
    )

    list_price: Mapped[Decimal] = mapped_column(
        Numeric(10, 2),
        nullable=False,
    )

    selling_price: Mapped[Decimal] = mapped_column(
        Numeric(10, 2),
        nullable=False,
    )

    pricing_basis: Mapped[str] = mapped_column(
        String(50),
        nullable=False,
        default="Per person",
        server_default="Per person",
    )

    occupancy_type: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
        default="Twin sharing",
        server_default="Twin sharing",
    )

    person_pricing: Mapped[list] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        server_default=text("'[]'"),
    )
    
    badge: Mapped[str | None] = mapped_column(
        String(50),
        nullable=True,
    )

    is_default: Mapped[bool] = mapped_column(
        Boolean,
        default=False,
    )

# ── Relationships ───────────────────────────────────────────────────────
    package = relationship(
        "TourPackage",
        back_populates="variants",
    )

    details = relationship(
        "TourDetail",
        back_populates="variant",
        uselist=False,
        cascade="all, delete-orphan",
    )

    enquiries = relationship(
        "Enquiry",
        back_populates="variant",
    )

    departures = relationship(
        "TourDeparture",
        back_populates="variant",
        cascade="all, delete-orphan",
    )

    offer_links = relationship(
        "TourOfferPackage",
        back_populates="variant",
        cascade="all, delete-orphan",
    )
