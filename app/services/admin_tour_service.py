import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import String, cast
from sqlalchemy.orm import Session, selectinload

from app.core.enums import TourType
from app.models.destination import Destination
from app.models.tour_detail import TourDetail
from app.models.tour_departure import TourDeparture
from app.models.tour_package import TourPackage
from app.models.tour_package_slug_redirect import TourPackageSlugRedirect
from app.models.tour_variant import TourVariant
from app.repository.admin_tour_repo import AdminTourRepository
from app.schemas.admin_tour import (
    AdminTourDetailPayload,
    AdminTourPackageItem,
    AdminTourVariantItem,
    normalize_json_payload,
)
from app.services import cdn_service
from app.utils.cdn_urls import cdn_storage_value


class AdminTourService:
    def __init__(self, db: Session):
        self.db = db
        self.repo = AdminTourRepository(db)

    def list_packages(
        self,
        page: int,
        page_size: int,
        is_active: bool | None = None,
        is_featured: bool | None = None,
        destination_id: uuid.UUID | None = None,
        type: TourType | None = None,
        search: str | None = None,
    ):
        query = (
            self.db.query(TourPackage)
            .outerjoin(TourPackage.destination)
            .options(selectinload(TourPackage.destination))
        )
        if is_active is not None:
            query = query.filter(TourPackage.is_active.is_(is_active))
        if is_featured is not None:
            query = query.filter(TourPackage.is_featured.is_(is_featured))
        if destination_id is not None:
            query = query.filter(TourPackage.destination_id == destination_id)
        if type is not None:
            query = query.filter(TourPackage.type == type)
        if search:
            term = f"%{search}%"
            query = query.filter(
                (
                    TourPackage.title.ilike(term)
                    | TourPackage.slug.ilike(term)
                    | Destination.name.ilike(term)
                    | TourPackage.tour_code.ilike(term)
                    | cast(TourPackage.type, String).ilike(term)
                )
            )

        total_items = query.count()
        packages = query.order_by(TourPackage.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
        total_pages = (total_items + page_size - 1) // page_size if total_items else 0
        return {
            "items": [self._package_to_response(item) for item in packages],
            "total_items": total_items,
            "total_pages": total_pages,
            "page": page,
            "page_size": page_size,
        }

    def get_package(self, package_id: uuid.UUID) -> TourPackage:
        package = self.repo.get_package_by_id(package_id)
        if package is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour package not found.")
        return package

    def create_package(self, payload: dict[str, Any]) -> TourPackage:
        destination_id = payload.get("destination_id")
        if destination_id is not None:
            destination = self.db.get(Destination, destination_id)
            if destination is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Destination not found.")

        if self.repo.get_package_by_code_or_slug(payload["tour_code"], payload["slug"]):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A tour package with this code or slug already exists.")
        if self.db.get(TourPackageSlugRedirect, payload["slug"]):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This slug is reserved by a tour package redirect.")

        package = TourPackage(**payload)
        self.db.add(package)
        self.db.commit()
        self.db.refresh(package)
        return package

    def update_package(self, package_id: uuid.UUID, payload: dict[str, Any]) -> TourPackage:
        package = self.get_package(package_id)

        if "destination_id" in payload and payload.get("destination_id") is not None:
            destination = self.db.get(Destination, payload["destination_id"])
            if destination is None:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Destination not found.")

        new_slug = payload.get("slug")
        if new_slug and new_slug != package.slug:
            duplicate_package = self.db.query(TourPackage).filter(
                TourPackage.id != package.id,
                (TourPackage.slug == new_slug) | (TourPackage.tour_code == payload.get("tour_code", package.tour_code)),
            ).first()
            if duplicate_package:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A tour package with this code or slug already exists.")
            redirect = self.db.get(TourPackageSlugRedirect, new_slug)
            if redirect and redirect.package_id != package.id:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This slug is reserved by a tour package redirect.")

            old_slug = package.slug
            if redirect:
                self.db.delete(redirect)
            for field, value in payload.items():
                setattr(package, field, value)
            if package.is_active:
                self.db.add(TourPackageSlugRedirect(old_slug=old_slug, package_id=package.id))
            self.db.commit()
            self.db.refresh(package)
            return package

        for field, value in payload.items():
            setattr(package, field, value)
        self.db.commit()
        self.db.refresh(package)
        return package

    def delete_package(self, package_id: uuid.UUID) -> TourPackage:
        package = self.get_package(package_id)
        package.is_active = False
        self.db.commit()
        return package

    def list_variants(
        self,
        tour_id: uuid.UUID | None = None,
        page: int = 1,
        page_size: int = 10,
        is_active: bool | None = None,
        search: str | None = None,
    ):
        query = self.db.query(TourVariant)
        if tour_id is not None:
            query = query.filter(TourVariant.package_id == tour_id)
        if is_active is not None:
            query = query.filter(TourVariant.is_active.is_(is_active))
        if search and search.strip():
            term = f"%{search.strip()}%"
            query = query.filter(
                TourVariant.name.ilike(term)
                | TourVariant.slug.ilike(term)
                | TourVariant.season_name.ilike(term)
                | TourVariant.badge.ilike(term)
            )

        total_items = query.count()
        variants = query.order_by(TourVariant.created_at.desc()).offset((page - 1) * page_size).limit(page_size).all()
        total_pages = (total_items + page_size - 1) // page_size if total_items else 0
        return {
            "items": [self._variant_to_response(item) for item in variants],
            "total_items": total_items,
            "total_pages": total_pages,
            "page": page,
            "page_size": page_size,
        }

    def get_variant(self, variant_id: uuid.UUID) -> TourVariant:
        variant = self.repo.get_variant_by_id(variant_id)
        if variant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour variant not found.")
        return variant

    def _clear_default_variant(
        self,
        package_id: uuid.UUID,
        keep_variant_id: uuid.UUID | None = None,
    ) -> None:
        self.db.query(TourPackage.id).filter(
            TourPackage.id == package_id
        ).with_for_update().one()

        query = self.db.query(TourVariant).filter(
            TourVariant.package_id == package_id,
            TourVariant.is_default.is_(True),
        )
        if keep_variant_id is not None:
            query = query.filter(TourVariant.id != keep_variant_id)
        query.update({TourVariant.is_default: False}, synchronize_session=False)

    @staticmethod
    def _normalize_person_pricing(value: Any) -> list[dict[str, Any]]:
        if not isinstance(value, list):
            return []

        normalized: dict[int, dict[str, Any]] = {}
        for row in value:
            if not isinstance(row, dict):
                continue
            try:
                persons = int(row.get("persons", 0))
                list_price = Decimal(str(row.get("list_price", 0)))
                selling_price = Decimal(str(row.get("selling_price", 0)))
                list_price_usd = Decimal(str(row.get("list_price_usd", 0)))
                selling_price_usd = Decimal(str(row.get("selling_price_usd", 0)))
            except (TypeError, ValueError, ArithmeticError):
                continue
            if (
                persons < 1
                or not list_price.is_finite()
                or not selling_price.is_finite()
                or not list_price_usd.is_finite()
                or not selling_price_usd.is_finite()
                or list_price < 0
                or selling_price < 0
                or list_price_usd < 0
                or selling_price_usd < 0
            ):
                continue
            occupancy_type = str(row.get("occupancy_type") or "Twin sharing").strip() or "Twin sharing"
            key = (persons, occupancy_type)
            normalized[key] = {
                "persons": persons,
                "occupancy_type": occupancy_type,
                "list_price": float(list_price),
                "selling_price": float(selling_price),
                "list_price_usd": float(list_price_usd),
                "selling_price_usd": float(selling_price_usd),
            }
        return [normalized[key] for key in sorted(normalized, key=lambda item: (item[0], item[1]))[:100]]

    def create_variant(self, payload: dict[str, Any]) -> TourVariant:
        package = self.db.get(TourPackage, payload["tour_id"])
        if package is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour package not found.")

        if self.repo.get_variant_by_slug(payload["slug"]):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="A tour variant with this slug already exists.")

        if payload.get("is_default", False):
            self._clear_default_variant(package.id)

        list_price = Decimal(str(payload.get("list_price", payload.get("selling_price", 0))))
        selling_price = Decimal(str(payload.get("selling_price", list_price)))
        variant = TourVariant(
            package_id=package.id,
            slug=payload["slug"],
            name=payload["name"],
            season_name=payload.get("season_name"),
            valid_from=date.fromisoformat(payload["valid_from"]),
            valid_to=date.fromisoformat(payload["valid_to"]),
            duration_days=payload["duration_days"],
            duration_nights=payload["duration_nights"],
            list_price=list_price,
            selling_price=selling_price,
            pricing_basis=payload.get("pricing_basis", "Per person"),
            occupancy_type=payload.get("occupancy_type", "Twin sharing"),
            person_pricing=self._normalize_person_pricing(payload.get("person_pricing")),
            badge=payload.get("badge"),
            is_default=payload.get("is_default", False),
            is_active=payload.get("is_active", True),
        )
        self.db.add(variant)
        self.db.commit()
        self.db.refresh(variant)
        return variant

    def update_variant(self, variant_id: uuid.UUID, payload: dict[str, Any]) -> TourVariant:
        variant = self.get_variant(variant_id)
        update_data = payload.copy()

        if update_data.get("is_default") is True:
            self._clear_default_variant(variant.package_id, keep_variant_id=variant.id)

        if "list_price" in update_data:
            update_data["list_price"] = Decimal(str(update_data["list_price"]))
        if "selling_price" in update_data:
            update_data["selling_price"] = Decimal(str(update_data["selling_price"]))
        if "person_pricing" in update_data:
            update_data["person_pricing"] = self._normalize_person_pricing(update_data["person_pricing"])
        if "valid_from" in update_data and isinstance(update_data["valid_from"], str):
            update_data["valid_from"] = date.fromisoformat(update_data["valid_from"])
        if "valid_to" in update_data and isinstance(update_data["valid_to"], str):
            update_data["valid_to"] = date.fromisoformat(update_data["valid_to"])

        for field, value in update_data.items():
            if hasattr(variant, field):
                setattr(variant, field, value)

        self.db.commit()
        self.db.refresh(variant)
        return variant

    def delete_variant(self, variant_id: uuid.UUID) -> TourVariant:
        variant = self.get_variant(variant_id)
        variant.is_active = False
        self.db.commit()
        return variant

    def get_detail_by_id(self, detail_id: uuid.UUID) -> TourDetail:
        detail = self.repo.get_detail_by_id(detail_id)
        if detail is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour detail not found.")
        return detail

    def get_variant_departures(self, variant_id: uuid.UUID) -> list[TourDeparture]:
        return (
            self.db.query(TourDeparture)
            .filter(TourDeparture.variant_id == variant_id)
            .order_by(TourDeparture.departure_date.asc(), TourDeparture.created_at.asc())
            .all()
        )

    @staticmethod
    def _normalize_departure_payload(payload: dict[str, Any]) -> dict[str, Any]:
        normalized = dict(payload)
        for field in ("departure_date", "return_date"):
            value = normalized.get(field)
            if isinstance(value, str):
                normalized[field] = date.fromisoformat(value)
        return normalized

    @staticmethod
    def _ensure_item_id(item: dict[str, Any]) -> dict[str, Any]:
        normalized_item = dict(item)
        raw_id = normalized_item.get("id")
        if raw_id in (None, ""):
            normalized_item["id"] = str(uuid.uuid4())
        else:
            normalized_item["id"] = str(raw_id)
        return normalized_item

    @classmethod
    def _normalize_object_collection(cls, items: list[Any] | None) -> list[dict[str, Any]]:
        if items is None:
            return []
        normalized_items = []
        for item in items:
            if isinstance(item, dict):
                normalized_items.append(cls._ensure_item_id(item))
            elif item is not None:
                normalized_items.append({"id": str(uuid.uuid4()), "text": str(item)})
        return normalized_items

    @classmethod
    def _normalize_highlight_collection(cls, items: list[Any] | None) -> list[dict[str, Any]]:
        if items is None:
            return []
        normalized_items = []
        for item in items:
            if isinstance(item, str):
                normalized_items.append({"id": str(uuid.uuid4()), "text": item})
            elif isinstance(item, dict):
                normalized_item = cls._ensure_item_id(item)
                raw_photos = normalized_item.get("photos")
                if isinstance(raw_photos, list):
                    photos = []
                    for photo in raw_photos:
                        url = photo if isinstance(photo, str) else (
                            photo.get("url") or photo.get("src") or photo.get("image")
                            if isinstance(photo, dict) else None
                        )
                        if isinstance(url, str) and url.strip():
                            photos.append(url.strip())
                            if len(photos) == 3:
                                break
                    normalized_item["photos"] = photos
                normalized_items.append(normalized_item)
        return normalized_items

    @staticmethod
    def _coerce_item_id(value: Any) -> str | None:
        if value is None:
            return None
        raw_id = str(value).strip()
        return raw_id if raw_id else None

    @classmethod
    def _sync_nested_collection(
        cls,
        existing_items: list[Any],
        submitted_items: list[Any] | None,
        *,
        field_name: str,
    ) -> list[dict[str, Any]]:
        if submitted_items is None:
            return [dict(item) for item in existing_items if isinstance(item, dict)]

        existing_by_id: dict[str, dict[str, Any]] = {}
        for item in existing_items or []:
            if not isinstance(item, dict):
                continue
            item_id = cls._coerce_item_id(item.get("id"))
            if item_id is not None:
                existing_by_id[item_id] = dict(item)

        normalized_items: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for item in submitted_items:
            if not isinstance(item, dict):
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail=f"{field_name} entries must be JSON objects.",
                )

            submitted_id = cls._coerce_item_id(item.get("id"))
            item_id = submitted_id
            if item_id is None:
                item_id = str(uuid.uuid4())
                item = {**item, "id": item_id}

            if item_id in seen_ids:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Duplicate {field_name} id submitted: {item_id}",
                )

            if submitted_id is not None and existing_by_id and item_id not in existing_by_id:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"{field_name} id '{item_id}' does not belong to this detail.",
                )

            seen_ids.add(item_id)
            merged_item = {**existing_by_id.get(item_id, {}), **item}
            merged_item["id"] = item_id
            if field_name == "highlights" and "photos" in merged_item:
                raw_photos = merged_item.get("photos")
                normalized_photos = []
                if isinstance(raw_photos, list):
                    for photo in raw_photos:
                        url = photo if isinstance(photo, str) else (
                            photo.get("url") or photo.get("src") or photo.get("image")
                            if isinstance(photo, dict) else None
                        )
                        if isinstance(url, str) and url.strip():
                            normalized_photos.append(url.strip())
                            if len(normalized_photos) == 3:
                                break
                merged_item["photos"] = normalized_photos
            normalized_items.append(merged_item)

        for existing_id in list(existing_by_id):
            if existing_id not in seen_ids:
                continue

        return normalized_items

    def _sync_departures(self, variant_id: uuid.UUID, departure_payloads: list[dict[str, Any]]) -> None:
        existing = {
            str(departure.id): departure
            for departure in self.get_variant_departures(variant_id)
        }
        retained_ids: set[str] = set()
        seen_payload_ids: set[str] = set()

        for raw_payload in departure_payloads:
            payload = self._normalize_departure_payload(dict(raw_payload))
            departure_id = payload.pop("id", None)
            departure_key = None if departure_id is None else str(departure_id).strip()
            if departure_key is not None:
                if departure_key in seen_payload_ids:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail=f"Duplicate departure id submitted: {departure_key}",
                    )
                seen_payload_ids.add(departure_key)

            if departure_key is not None and departure_key in existing:
                departure = existing[departure_key]
                retained_ids.add(departure_key)
                for field, value in payload.items():
                    setattr(departure, field, value)
            elif departure_key is not None and existing:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail=f"Tour departure id '{departure_key}' does not belong to this variant.",
                )
            else:
                departure = TourDeparture(variant_id=variant_id, **payload)
                self.db.add(departure)
                if departure_key is not None:
                    retained_ids.add(departure_key)

            available_seats = payload.get("available_seats", 0)
            total_seats = payload.get("total_seats", 0)
            if available_seats > total_seats:
                raise HTTPException(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    detail="Available seats cannot exceed total seats.",
                )

        for departure_key, departure in existing.items():
            if departure_key not in retained_ids:
                self.db.delete(departure)

    @staticmethod
    async def _promote_asset(asset: str) -> str:
        promoted = await cdn_service.promote_cdn_asset(asset, "tour-packages")
        return cdn_storage_value(promoted.get("path") or promoted["url"])

    @classmethod
    async def _promote_banner(cls, banner_dict: dict[str, Any] | None) -> dict[str, Any]:
        if not banner_dict:
            return {"image": None, "video": None, "image_alt": None, "video_alt": None}
        promoted = dict(banner_dict)
        original_items = promoted.get("items") if isinstance(promoted.get("items"), list) else []
        promoted_items = await cls._promote_gallery(original_items) if original_items else []
        for media_type in ("image", "video"):
            original_url = promoted.get(media_type)
            matching_index = next(
                (
                    index for index, item in enumerate(original_items)
                    if isinstance(item, dict)
                    and item.get("type") == media_type
                    and item.get("url") == original_url
                ),
                None,
            )
            if original_url:
                promoted[media_type] = (
                    promoted_items[matching_index].get("url")
                    if matching_index is not None
                    else await cls._promote_asset(original_url)
                )
        original_cover = promoted.get("cover_image")
        matching_cover_index = next(
            (
                index for index, item in enumerate(original_items)
                if isinstance(item, dict)
                and item.get("cover_image")
                and item.get("url") == original_cover
            ),
            None,
        )
        if original_cover:
            promoted["cover_image"] = (
                promoted_items[matching_cover_index].get("url")
                if matching_cover_index is not None
                else await cls._promote_asset(original_cover)
            )
        if original_items:
            promoted["items"] = promoted_items
        return promoted

    @classmethod
    async def _promote_gallery(cls, gallery_list: list[Any] | None) -> list[Any]:
        if not gallery_list:
            return []
        promoted_gallery = []
        for item in gallery_list:
            if isinstance(item, dict):
                url = item.get("url")
                if url:
                    item = {
                        **item,
                        "url": await cls._promote_asset(url),
                    }
            elif isinstance(item, str):
                item = await cls._promote_asset(item)
            promoted_gallery.append(item)
        return promoted_gallery

    async def create_detail(self, payload: dict[str, Any]) -> TourDetail:
        variant_id = payload.get("variant_id")
        if variant_id is None:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="variant_id is required.")

        variant = self.db.get(TourVariant, variant_id)
        if variant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour variant not found.")

        if self.repo.get_detail_by_variant_id(variant_id):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This variant already has details.")

        departure_payloads = payload.get("departure_dates", [])
        banner_payload = self._normalize_banner(payload.get("banner"))
        gallery_payload = self._sync_nested_collection([], normalize_json_payload(payload.get("gallery")) or [], field_name="gallery")
        highlights_payload = self._sync_nested_collection([], normalize_json_payload(payload.get("highlights")) or [], field_name="highlights")
        itinerary_payload = self._sync_nested_collection([], normalize_json_payload(payload.get("itinerary")) or [], field_name="itinerary")
        route_payload = self._sync_nested_collection([], normalize_json_payload(payload.get("route")) or [], field_name="route")
        faq_payload = self._sync_nested_collection([], normalize_json_payload(payload.get("faqs")) or [], field_name="faqs")
        memory_payload = self._sync_nested_collection([], normalize_json_payload(payload.get("travel_memories")) or [], field_name="travel_memories")

        try:
            promoted_banner = await self._promote_banner(banner_payload)
            promoted_gallery = await self._promote_gallery(gallery_payload)
            promoted_memories = await self._promote_gallery(memory_payload)
            brochure_url = payload.get("brochure_url")
            if brochure_url:
                brochure_url = await self._promote_asset(brochure_url)
            detail = TourDetail(
                variant_id=variant_id,
                banner=promoted_banner,
                gallery=promoted_gallery,
                highlights=highlights_payload,
                inclusions=normalize_json_payload(payload.get("inclusions")) or [],
                exclusions=normalize_json_payload(payload.get("exclusions")) or [],
                itinerary=itinerary_payload,
                route_stops=route_payload,
                brochure_url=brochure_url,
                faqs=faq_payload,
                travel_memories=promoted_memories,
            )
            self.db.add(detail)
            self._sync_departures(
                variant_id,
                [normalize_json_payload(item) for item in departure_payloads],
            )
            self.db.flush()
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(detail)
        return detail

    async def upsert_detail(self, payload: dict[str, Any]) -> TourDetail:
        variant_id = payload.get("variant_id")
        if variant_id is None:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="variant_id is required.")

        detail = self.repo.get_detail_by_variant_id(variant_id)
        if detail is None:
            return await self.create_detail(payload)
        return await self.update_detail(detail.id, payload)

    async def update_detail(self, detail_id: uuid.UUID, payload: dict[str, Any]) -> TourDetail:
        detail = self.get_detail_by_id(detail_id)

        if "banner" in payload:
            value = payload["banner"]
            updated_banner = self._update_banner(detail.banner, value)
            payload["banner"] = updated_banner

        if "gallery" in payload:
            payload["gallery"] = self._sync_nested_collection(
                detail.gallery if isinstance(detail.gallery, list) else [],
                normalize_json_payload(payload["gallery"]) or [],
                field_name="gallery",
            )

        if "highlights" in payload:
            payload["highlights"] = self._sync_nested_collection(
                detail.highlights if isinstance(detail.highlights, list) else [],
                normalize_json_payload(payload["highlights"]) or [],
                field_name="highlights",
            )

        if "itinerary" in payload:
            payload["itinerary"] = self._sync_nested_collection(
                detail.itinerary if isinstance(detail.itinerary, list) else [],
                normalize_json_payload(payload["itinerary"]) or [],
                field_name="itinerary",
            )

        if "route" in payload:
            payload["route"] = self._sync_nested_collection(
                detail.route_stops if isinstance(detail.route_stops, list) else [],
                normalize_json_payload(payload["route"]) or [],
                field_name="route",
            )

        if "faqs" in payload:
            payload["faqs"] = self._sync_nested_collection(
                detail.faqs if isinstance(detail.faqs, list) else [],
                normalize_json_payload(payload["faqs"]) or [],
                field_name="faqs",
            )

        if "travel_memories" in payload:
            payload["travel_memories"] = self._sync_nested_collection(
                detail.travel_memories if isinstance(detail.travel_memories, list) else [],
                normalize_json_payload(payload["travel_memories"]) or [],
                field_name="travel_memories",
            )

        departure_payloads = payload.get("departure_dates")
        try:
            for key, value in payload.items():
                if key == "banner":
                    detail.banner = await self._promote_banner(self._normalize_banner(value))
                elif key == "gallery":
                    detail.gallery = await self._promote_gallery(value)
                elif key == "highlights":
                    detail.highlights = value
                elif key == "inclusions":
                    detail.inclusions = normalize_json_payload(value) or []
                elif key == "exclusions":
                    detail.exclusions = normalize_json_payload(value) or []
                elif key == "itinerary":
                    detail.itinerary = value
                elif key == "route":
                    detail.route_stops = value
                elif key == "faqs":
                    detail.faqs = value
                elif key == "travel_memories":
                    detail.travel_memories = await self._promote_gallery(value)
                elif key == "brochure_url":
                    detail.brochure_url = await self._promote_asset(value) if value else None
            if departure_payloads is not None:
                self._sync_departures(
                    detail.variant_id,
                    [normalize_json_payload(item) for item in departure_payloads],
                )
            self.db.flush()
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        self.db.refresh(detail)
        return detail

    @staticmethod
    def _normalize_banner(value: Any) -> dict[str, Any]:
        if value is None:
            return {"image": None, "video": None}

        normalized = normalize_json_payload(value)
        if not isinstance(normalized, dict):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Banner must contain image and video fields.",
            )

        return normalized

    @classmethod
    def _update_banner(cls, current: Any, value: Any) -> dict[str, Any]:
        if value is None:
            return {"image": None, "video": None}

        existing = cls._normalize_banner(current)
        normalized = normalize_json_payload(value)
        if not isinstance(normalized, dict):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Banner must contain image and video fields.",
            )

        existing.update(normalized)
        return existing

    def delete_detail(self, detail_id: uuid.UUID) -> TourDetail:
        detail = self.get_detail_by_id(detail_id)
        self.db.delete(detail)
        self.db.commit()
        return detail

    def get_package_variant_details(self, package_id: uuid.UUID, variant_id: uuid.UUID) -> TourDetail:
        package = self.get_package(package_id)
        variant = self.get_variant(variant_id)
        if variant.package_id != package.id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour variant not found for this package.")
        if variant.details is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour variant details not found.")
        return variant.details

    @staticmethod
    def _package_to_response(item: TourPackage) -> AdminTourPackageItem:
        destination_name = item.destination.name if item.destination else None
        return AdminTourPackageItem(
            id=item.id,
            tour_code=item.tour_code,
            slug=item.slug,
            title=item.title,
            destination_id=item.destination_id,
            destination=destination_name,
            type=item.type,
            description=item.description,
            seo_title=item.seo_title,
            seo_description=item.seo_description,
            is_featured=item.is_featured,
            is_active=item.is_active,
        )

    @staticmethod
    def _variant_to_response(item: TourVariant) -> AdminTourVariantItem:
        return AdminTourVariantItem(
            id=item.id,
            tour_id=item.package_id,
            slug=item.slug,
            name=item.name,
            season_name=item.season_name,
            valid_from=str(item.valid_from),
            valid_to=str(item.valid_to),
            duration_days=item.duration_days,
            duration_nights=item.duration_nights,
            list_price=float(item.list_price),
            selling_price=float(item.selling_price),
            pricing_basis=item.pricing_basis,
            occupancy_type=item.occupancy_type,
            person_pricing=list(item.person_pricing or []),
            badge=item.badge,
            is_default=item.is_default,
            is_active=item.is_active,
        )

    @staticmethod
    def _detail_to_response(
        detail: TourDetail,
        package_id: uuid.UUID | None = None,
        departures: list[TourDeparture] | None = None,
    ) -> AdminTourDetailPayload:
        raw_highlights = detail.highlights if isinstance(detail.highlights, list) else []
        highlights = []
        for index, item in enumerate(raw_highlights):
            if isinstance(item, dict):
                row = dict(item)
                row.setdefault("id", f"h{index + 1}")
                row.setdefault("text", str(row.get("text") or ""))
                highlights.append(row)
            else:
                highlights.append({"id": f"h{index + 1}", "text": str(item)})

        raw_gallery = detail.gallery if isinstance(detail.gallery, list) else []
        gallery = []
        for index, item in enumerate(raw_gallery):
            if isinstance(item, dict):
                row = dict(item)
                row.setdefault("id", f"g{index + 1}")
                row.setdefault("alt", row.get("alt") or "")
                row.setdefault("url", row.get("url") or "")
                row.setdefault("type", row.get("type") or "image")
                row.setdefault("display_order", index + 1)
                gallery.append(row)
            else:
                gallery.append({"id": f"g{index + 1}", "alt": "", "url": str(item), "type": "image", "display_order": index + 1})

        raw_itinerary = detail.itinerary if isinstance(detail.itinerary, list) else []
        itinerary = []
        for index, item in enumerate(raw_itinerary):
            if isinstance(item, dict):
                row = dict(item)
                row.setdefault("id", f"i{index + 1}")
                row.setdefault("day", row.get("day", index + 1))
                row.setdefault("title", row.get("title") or "")
                row.setdefault("description", row.get("description") or "")
                itinerary.append(row)
            else:
                itinerary.append({"id": f"i{index + 1}", "day": index + 1, "title": str(item), "description": ""})

        raw_route = detail.route_stops if isinstance(detail.route_stops, list) else []
        route = []
        for index, item in enumerate(raw_route):
            if isinstance(item, dict):
                row = dict(item)
                row.setdefault("id", f"r{index + 1}")
                row.setdefault("city", row.get("city") or "")
                row.setdefault("nights", row.get("nights", 0))
                route.append(row)
            else:
                route.append({"id": f"r{index + 1}", "city": str(item), "nights": 0})

        normalized_departures = departures or []
        departure_dates = [
            {
                "id": str(item.id),
                "departure_date": item.departure_date.isoformat() if item.departure_date else None,
                "return_date": item.return_date.isoformat() if item.return_date else None,
                "total_seats": item.total_seats,
                "available_seats": item.available_seats,
            }
            for item in normalized_departures
        ]

        return AdminTourDetailPayload(
            id=detail.id,
            tour_id=package_id,
            variant_id=detail.variant_id,
            banner=detail.banner if isinstance(detail.banner, dict) else {"image": detail.banner} if isinstance(detail.banner, str) else None,
            gallery=gallery,
            highlights=highlights,
            inclusions=detail.inclusions if isinstance(detail.inclusions, list) else [],
            exclusions=detail.exclusions if isinstance(detail.exclusions, list) else [],
            departure_dates=departure_dates,
            itinerary=itinerary,
            route=route,
            brochure_url=detail.brochure_url,
            faqs=detail.faqs if isinstance(detail.faqs, list) else [],
            travel_memories=detail.travel_memories if isinstance(detail.travel_memories, list) else [],
        )
