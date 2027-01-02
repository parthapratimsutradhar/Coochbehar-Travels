"""Repository for tour package data access operations.

All raw SQLAlchemy queries live here. The service layer calls these
methods and handles any business-logic transformations.
"""

import math
import uuid

from sqlalchemy import and_, func, or_, case
from sqlalchemy.orm import Session, joinedload, contains_eager

from app.models.destination import Destination
from app.models.tour_package import TourPackage
from app.models.tour_variant import TourVariant
from app.models.tour_wishlist import TourWishlist
from app.schemas.tour_package import TourPackageFilterParams


class TourPackageRepository:
    """Encapsulates all database queries for tour packages."""

    def __init__(self, db: Session) -> None:
        self.db = db

    # ── helpers ───────────────────────────────────────────────────────

    def _apply_filters(self, query, filters: TourPackageFilterParams):
        """Apply WHERE clauses based on the filter params."""

        if filters.destination is not None:
            query = query.join(TourPackage.destination, isouter=True).filter(
                Destination.name.ilike(f"%{filters.destination}%")
            )

        if filters.type is not None:
            query = query.filter(TourPackage.type == filters.type)

        if filters.season is not None:
            season_term = f"%{filters.season}%"
            query = query.filter(
                TourPackage.id.in_(
                    self.db.query(TourVariant.package_id)
                    .filter(TourVariant.is_active == True)
                    .filter(TourVariant.season_name.ilike(season_term))
                    .distinct()
                )
            )

        if filters.badge is not None:
            query = query.filter(
                TourPackage.id.in_(
                    self.db.query(TourVariant.package_id)
                    .filter(
                        TourVariant.is_active.is_(True),
                        TourVariant.is_default.is_(True),
                        TourVariant.badge == filters.badge,
                    )
                )
            )

        if filters.is_featured is not None:
            query = query.filter(TourPackage.is_featured == filters.is_featured)

        if filters.is_active is not None:
            query = query.filter(TourPackage.is_active == filters.is_active)

        if filters.search is not None:
            term = f"%{filters.search}%"
            query = query.join(TourPackage.destination, isouter=True).filter(
                or_(
                    TourPackage.title.ilike(term),
                    Destination.name.ilike(term),
                )
            )

        return query

    @staticmethod
    def _apply_sorting(query, filters: TourPackageFilterParams):
        """Apply ORDER BY clause based on the filter params."""

        allowed_sort_fields = {
            "created_at": TourPackage.created_at,
            "title": TourPackage.title,
            "destination": Destination.name,
            "updated_at": TourPackage.updated_at,
        }

        sort_col = allowed_sort_fields.get(filters.sort_by, TourPackage.created_at)

        if sort_col == Destination.name:
            query = query.join(TourPackage.destination, isouter=True)

        if filters.sort_order.lower() == "asc":
            query = query.order_by(sort_col.asc())
        else:
            query = query.order_by(sort_col.desc())

        return query

    # ── public methods ───────────────────────────────────────────────

    def get_paginated_list(
        self,
        page: int,
        page_size: int,
        filters: TourPackageFilterParams,
    ) -> tuple[list[dict], int]:
        """Return a paginated, filtered, and sorted list of tour packages.

        Each item is enriched with denormalized variant info:
        starting_price, duration_days, duration_nights, variant_count.

        Returns:
            tuple of (list of result dicts, total_count int)
        """

        # ── Subquery: aggregate variant stats per package ────────────
        variant_stats = (
            self.db.query(
                TourVariant.package_id,
                func.min(TourVariant.selling_price).label("starting_price"),
                func.count(TourVariant.id).label("variant_count"),
            )
            .filter(TourVariant.is_active == True)  # noqa: E712
            .group_by(TourVariant.package_id)
            .subquery("variant_stats")
        )

        # ── Subquery: default variant for duration ───────────────────
        default_variant = (
            self.db.query(
                TourVariant.package_id,
                TourVariant.duration_days,
                TourVariant.duration_nights,
                func.row_number()
                .over(
                    partition_by=TourVariant.package_id,
                    order_by=(TourVariant.created_at.asc(), TourVariant.id.asc()),
                )
                .label("row_num"),
            )
            .filter(
                TourVariant.is_default == True,  # noqa: E712
                TourVariant.is_active == True,  # noqa: E712
            )
            .subquery("default_variant")
        )

        # ── Main query ───────────────────────────────────────────────
        query = (
            self.db.query(
                TourPackage,
                variant_stats.c.starting_price,
                variant_stats.c.variant_count,
                default_variant.c.duration_days,
                default_variant.c.duration_nights,
            )
            .outerjoin(
                variant_stats,
                TourPackage.id == variant_stats.c.package_id,
            )
            .outerjoin(
                default_variant,
                and_(
                    TourPackage.id == default_variant.c.package_id,
                    default_variant.c.row_num == 1,
                ),
            )
            .outerjoin(TourPackage.destination)
        )

        # ── Apply filters ────────────────────────────────────────────
        query = self._apply_filters(query, filters)

        # Price filters operate on the aggregated starting_price
        if filters.min_price is not None:
            query = query.filter(
                variant_stats.c.starting_price >= filters.min_price
            )
        if filters.max_price is not None:
            query = query.filter(
                variant_stats.c.starting_price <= filters.max_price
            )

        # ── Total count (before pagination) ──────────────────────────
        total_count = query.count()

        # ── Sorting ──────────────────────────────────────────────────
        if filters.sort_by == "starting_price":
            col = variant_stats.c.starting_price
            if filters.sort_order.lower() == "asc":
                query = query.order_by(col.asc().nullslast())
            else:
                query = query.order_by(col.desc().nullslast())
        else:
            query = self._apply_sorting(query, filters)

        # ── Pagination ───────────────────────────────────────────────
        offset = (page - 1) * page_size
        rows = query.offset(offset).limit(page_size).all()

        # ── Transform to dicts ───────────────────────────────────────
        results: list[dict] = []
        for row in rows:
            package: TourPackage = row[0]
            destination_name = package.destination.name if package.destination else None
            results.append(
                {
                    "id": package.id,
                    "tour_code": package.tour_code,
                    "slug": package.slug,
                    "title": package.title,
                    "destination_id": package.destination_id,
                    "destination_name": destination_name,
                    "type": package.type,
                    "description": package.description,
                    "is_featured": package.is_featured,
                    "is_active": package.is_active,
                    "created_at": package.created_at,
                    "updated_at": package.updated_at,
                    "starting_price": float(row[1]) if row[1] is not None else None,
                    "variant_count": row[2] or 0,
                    "duration_days": row[3],
                    "duration_nights": row[4],
                }
            )

        return results, total_count

    def get_recommendation_context(
        self,
        package_ids: set[uuid.UUID],
        package_slugs: set[str],
    ) -> list[TourPackage]:
        """Load packages referenced by recent tracking events or page context."""
        conditions = []
        if package_ids:
            conditions.append(TourPackage.id.in_(package_ids))
        if package_slugs:
            conditions.append(TourPackage.slug.in_(package_slugs))
        if not conditions:
            return []

        return (
            self.db.query(TourPackage)
            .options(joinedload(TourPackage.destination))
            .filter(or_(*conditions))
            .all()
        )

    def get_recommendation_candidates(
        self,
        *,
        excluded_ids: set[uuid.UUID],
        excluded_slugs: set[str],
        limit: int = 200,
    ) -> list[TourPackage]:
        """Load active packages with bookable variants for recommendation ranking."""
        query = (
            self.db.query(TourPackage)
            .options(
                joinedload(TourPackage.destination),
                joinedload(TourPackage.variants).joinedload(TourVariant.details),
            )
            .filter(
                TourPackage.is_active.is_(True),
                TourPackage.variants.any(TourVariant.is_active.is_(True)),
            )
        )
        if excluded_ids:
            query = query.filter(~TourPackage.id.in_(excluded_ids))
        if excluded_slugs:
            query = query.filter(~TourPackage.slug.in_(excluded_slugs))
        return (
            query.order_by(TourPackage.is_featured.desc(), TourPackage.created_at.desc())
            .limit(limit)
            .all()
        )

    def get_active_for_selection(
        self,
        search: str | None = None,
        limit: int = 5,
    ) -> list[TourPackage]:
        """Return active packages with at least one active variant for selectors."""

        query = (
            self.db.query(TourPackage)
            .options(joinedload(TourPackage.variants).joinedload(TourVariant.details))
            .filter(TourPackage.is_active == True)  # noqa: E712
            .filter(TourPackage.variants.any(TourVariant.is_active == True))  # noqa: E712
        )
        if search:
            term = f"%{search}%"
            query = query.outerjoin(TourPackage.destination).filter(
                or_(
                    TourPackage.title.ilike(term),
                    Destination.name.ilike(term),
                )
            )
        return query.order_by(TourPackage.title.asc()).limit(limit).all()

    def get_by_slug(self, slug: str, active_only: bool = False) -> TourPackage | None:
        """Fetch a single tour package by slug, eagerly loading variants and details."""

        query = (
            self.db.query(TourPackage)
            .options(
                joinedload(TourPackage.variants).joinedload(TourVariant.details),
            )
            .filter(TourPackage.slug == slug)
        )
        if active_only:
            query = query.filter(TourPackage.is_active == True)  # noqa: E712
        return query.first()

    def get_by_id(self, package_id) -> TourPackage | None:
        """Fetch a single tour package by id, eagerly loading variants and details."""

        return (
            self.db.query(TourPackage)
            .options(
                joinedload(TourPackage.variants).joinedload(TourVariant.details),
            )
            .filter(TourPackage.id == package_id)
            .first()
        )

    def get_paginated_variants(
        self,
        package_slug: str,
        page: int,
        page_size: int,
    ) -> tuple[TourPackage | None, list[TourVariant], int]:
        """Return an active package and its active variants for one page."""
        package = (
            self.db.query(TourPackage)
            .filter(TourPackage.slug == package_slug, TourPackage.is_active.is_(True))
            .first()
        )
        if package is None:
            return None, [], 0

        query = (
            self.db.query(TourVariant)
            .filter(
                TourVariant.package_id == package.id,
                TourVariant.is_active.is_(True),
            )
            .order_by(
                TourVariant.is_default.desc(),
                TourVariant.valid_from.asc(),
                TourVariant.id.asc(),
            )
        )
        total_count = query.count()
        variants = query.offset((page - 1) * page_size).limit(page_size).all()
        return package, variants, total_count

    def get_variant_detail(self, package_id, variant_id) -> TourVariant | None:
        """Fetch a variant and its detail/departure records for an active package."""
        return (
            self.db.query(TourVariant)
            .join(TourPackage, TourVariant.package_id == TourPackage.id)
            .options(
                joinedload(TourVariant.details),
                joinedload(TourVariant.departures),
            )
            .filter(
                TourPackage.id == package_id,
                TourPackage.is_active.is_(True),
                TourVariant.id == variant_id,
                TourVariant.is_active.is_(True),
            )
            .first()
        )

    def get_variant_detail_by_slug(
        self,
        package_slug: str,
        variant_slug: str,
    ) -> TourVariant | None:
        """Fetch a variant and its detail/departures by package and variant slugs."""
        return (
            self.db.query(TourVariant)
            .join(TourPackage, TourVariant.package_id == TourPackage.id)
            .options(
                joinedload(TourVariant.details),
                joinedload(TourVariant.departures),
            )
            .filter(
                TourPackage.slug == package_slug,
                TourPackage.is_active.is_(True),
                TourVariant.slug == variant_slug,
                TourVariant.is_active.is_(True),
            )
            .first()
        )

    def is_wishlisted(self, package_id, customer_id) -> bool:
        return self.db.query(TourWishlist.id).filter(
            TourWishlist.package_id == package_id,
            TourWishlist.customer_id == customer_id,
        ).first() is not None
