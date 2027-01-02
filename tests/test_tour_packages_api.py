from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db.database import get_db
from app.main import fastapi_app as app
from app.models.base import Base
from app.models.destination import Destination
from app.models.review import Review
from app.models.tour_detail import TourDetail
from app.models.tour_package import TourPackage
from app.models.tour_variant import TourVariant
from app.models.visitor import Visitor
from app.models.visitor_event import VisitorEvent
from app.models.visitor_session import VisitorSession

compiles(JSONB, "sqlite")(lambda type_, compiler, **kw: "JSON")

TEST_DATABASE_URL = "sqlite:///:memory:"
test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


def setup_db():
    Base.metadata.create_all(bind=test_engine)


def override_db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


def create_package_and_variants():
    session = TestingSessionLocal()
    destination = Destination(
        name="Himachal Pradesh",
        slug="himachal-pradesh",
        country="India",
        is_domestic=True,
    )
    session.add(destination)
    session.flush()

    package = TourPackage(
        tour_code="TP-1001",
        slug="himachal-summer",
        title="Himachal Summer Escape",
        destination_id=destination.id,
        type="DOMESTIC",
        description="A relaxed summer getaway.",
        is_featured=True,
    )
    session.add(package)
    session.flush()

    default_variant = TourVariant(
        package_id=package.id,
        slug="family-summer",
        name="Family Summer",
        season_name="Summer Special",
        badge="Most Popular",
        valid_from=date(2026, 4, 1),
        valid_to=date(2026, 6, 30),
        duration_days=5,
        duration_nights=4,
        list_price=2499,
        selling_price=2499,
        is_default=True,
        is_active=True,
    )
    session.add(default_variant)
    session.flush()

    alt_variant = TourVariant(
        package_id=package.id,
        slug="honeymoon-summer",
        name="Honeymoon Summer",
        season_name="Couple Retreat",
        badge="Top Rated",
        valid_from=date(2026, 5, 1),
        valid_to=date(2026, 7, 15),
        duration_days=6,
        duration_nights=5,
        list_price=3299,
        selling_price=3299,
        is_default=False,
        is_active=True,
    )
    session.add(alt_variant)
    session.flush()

    session.add(
        TourDetail(
            variant_id=default_variant.id,
            banner={"url": "https://example.com/default-banner.jpg"},
            gallery=[{"url": "https://example.com/img1.jpg"}],
            highlights=[{
                "text": "Snow views",
                "photos": [
                    "https://example.com/snow-1.jpg",
                    {"url": "https://example.com/snow-2.jpg"},
                ],
            }, {
                "title": "Lakeside cruise",
                "description": "Sail across the lake at sunset.",
                "image": "https://example.com/lake.jpg",
            }],
            inclusions=["Stay", "Meals"],
            exclusions=["Flights"],
            itinerary=[{"day": 1, "description": "Arrival"}],
            route_stops=[{"name": "Shimla"}],
        )
    )
    session.add(
        TourDetail(
            variant_id=alt_variant.id,
            banner={"url": "https://example.com/alt-banner.jpg"},
            gallery=[{"url": "https://example.com/img2.jpg"}],
            highlights=[{"text": "Private cab"}],
            inclusions=["Stay", "Meals"],
            exclusions=["Flights"],
            itinerary=[{"day": 1, "description": "Arrival"}],
            route_stops=[{"name": "Manali"}],
        )
    )

    session.add(
        Review(
            package_id=package.id,
            customer_id=None,
            name="Alak Pandey",
            rating=5,
            review="Amazing experience.",
            review_gallery=[{"url": "https://example.com/review-photo.jpg"}],
            is_verified=True,
            is_published=True,
        )
    )
    goa_destination = Destination(
        name="Goa",
        slug="goa",
        country="India",
        is_domestic=True,
    )
    session.add(goa_destination)
    session.flush()

    session.add(
        TourPackage(
            tour_code="TP-1002",
            slug="inactive-tour",
            title="Inactive Tour",
            destination_id=goa_destination.id,
            type="DOMESTIC",
            is_active=False,
        )
    )
    session.commit()
    return package


def test_tour_package_badge_filter_matches_default_variant():
    setup_db()
    app.dependency_overrides[get_db] = override_db

    try:
        create_package_and_variants()
        with TestClient(app) as client:
            matching_response = client.get(
                "/api/v1/tour-packages",
                params={"badge": "Most Popular"},
            )
            assert matching_response.status_code == 200
            assert matching_response.json()["pagination"]["total_items"] == 1
            assert matching_response.json()["data"][0]["badge"] == "Most Popular"

            alternate_badge_response = client.get(
                "/api/v1/tour-packages",
                params={"badge": "Top Rated"},
            )
            assert alternate_badge_response.status_code == 200
            assert alternate_badge_response.json()["pagination"]["total_items"] == 0
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)


def test_package_list_uses_lowest_active_variant_selling_price():
    setup_db()
    app.dependency_overrides[get_db] = override_db

    try:
        create_package_and_variants()
        session = TestingSessionLocal()
        cheaper_variant = session.query(TourVariant).filter_by(slug="honeymoon-summer").one()
        cheaper_variant.selling_price = 1999
        session.commit()
        session.close()

        with TestClient(app) as client:
            response = client.get("/api/v1/tour-packages")
            price_filtered_response = client.get(
                "/api/v1/tour-packages",
                params={"min_price": 2000},
            )

        assert response.status_code == 200
        listed_package = next(
            item for item in response.json()["data"] if item["slug"] == "himachal-summer"
        )
        assert listed_package["price"] == 1999.0
        assert listed_package["starting_price"] == 1999.0
        assert listed_package["selling_price"] == 1999.0
        assert listed_package["list_price"] == 3299.0
        assert all(
            item["slug"] != "himachal-summer"
            for item in price_filtered_response.json()["data"]
        )
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)


def test_tour_package_endpoints_return_default_variant_data():
    setup_db()
    app.dependency_overrides[get_db] = override_db
    client = TestClient(app)

    create_package_and_variants()

    session = TestingSessionLocal()
    second_default_variant = (
        session.query(TourVariant)
        .filter_by(slug="honeymoon-summer")
        .one()
    )
    current_default_variant = (
        session.query(TourVariant)
        .filter_by(slug="family-summer")
        .one()
    )
    current_default_variant.is_default = False
    session.flush()
    second_default_variant.is_default = True
    session.commit()

    duplicate_default_response = client.get(
        "/api/v1/tour-packages",
        params={"destination": "Himachal", "type": "DOMESTIC"},
    )
    duplicate_default_body = duplicate_default_response.json()
    listed_ids = [item["id"] for item in duplicate_default_body["data"]]
    assert duplicate_default_response.status_code == 200
    assert len(listed_ids) == len(set(listed_ids)) == 1
    assert duplicate_default_body["pagination"]["total_items"] == 1

    second_default_variant.is_default = False
    session.flush()
    current_default_variant.is_default = True
    session.commit()

    selector_destination = Destination(
        name="Selector Destination",
        slug="selector-destination",
        country="India",
        is_domestic=True,
    )
    session.add(selector_destination)
    session.flush()

    for index in range(6):
        package = TourPackage(
            tour_code=f"TP-20{index:02d}",
            slug=f"selector-tour-{index}",
            title=f"Selector Tour {index}",
            destination_id=selector_destination.id,
            type="DOMESTIC",
            is_active=True,
        )
        session.add(package)
        session.flush()
        session.add(
            TourVariant(
                package_id=package.id,
                slug=f"selector-variant-{index}",
                name=f"Selector Variant {index}",
                season_name="Selector Season",
                valid_from=date(2026, 4, 1),
                valid_to=date(2026, 6, 30),
                duration_days=5,
                duration_nights=4,
                list_price=2499,
                selling_price=2499,
                is_default=True,
                is_active=True,
            )
        )
    session.commit()

    list_response = client.get(
        "/api/v1/tour-packages",
        params={"destination": "Himachal", "type": "DOMESTIC"},
    )
    assert list_response.status_code == 200
    body = list_response.json()
    first_item = body["data"][0]
    assert body["success"] is True
    assert body["message"] == "Items fetched successfully"
    assert first_item["destination_id"]
    assert first_item["destination_name"] == "Himachal Pradesh"
    assert first_item["is_wishlist"] is False
    assert first_item["season_name"] == "Summer Special"
    assert first_item["badge"] == "Most Popular"
    assert first_item["banner"] == {
        "image": "https://example.com/default-banner.jpg",
        "video": None,
    }

    variants_response = client.get(
        f"/api/v1/tour-packages/{first_item['slug']}/variants",
        params={"page": 1, "page_size": 1},
    )
    assert variants_response.status_code == 200
    variants_body = variants_response.json()
    assert variants_body["message"] == "Items fetched successfully"
    assert variants_body["pagination"]["total_items"] == 2
    assert variants_body["pagination"]["has_next"] is True
    assert variants_body["data"][0] == {
        "id": variants_body["data"][0]["id"],
        "tour_id": first_item["id"],
        "slug": "family-summer",
        "name": "Family Summer",
        "season_name": "Summer Special",
        "valid_from": "2026-04-01",
        "valid_to": "2026-06-30",
        "duration_days": 5,
        "duration_nights": 4,
        "list_price": 2499.0,
        "selling_price": 2499.0,
        "badge": "Most Popular",
        "is_default": True,
    }

    detail_response = client.get(
        f"/api/v1/tour-packages/{first_item['slug']}/variants/"
        f"{variants_body['data'][0]['slug']}/details"
    )
    assert detail_response.status_code == 200
    detail_data = detail_response.json()["data"]
    assert detail_data["tour_id"] == first_item["id"]
    assert detail_data["variant_id"] == variants_body["data"][0]["id"]
    assert detail_data["banner"] == {
        "image": "https://example.com/default-banner.jpg",
        "video": None,
    }
    assert detail_data["gallery"][0]["url"] == "https://example.com/img1.jpg"
    assert detail_data["highlights"][0]["title"] == "Snow views"
    assert detail_data["highlights"][0]["description"] is None
    assert detail_data["highlights"][0]["image"] == "https://example.com/snow-1.jpg"
    assert detail_data["highlights"][1] == {
        "id": "h2",
        "title": "Lakeside cruise",
        "description": "Sail across the lake at sunset.",
        "image": "https://example.com/lake.jpg",
    }
    assert detail_data["departure_dates"] == []
    assert detail_data["route"][0]["city"] == "Shimla"

    inactive_list_response = client.get(
        "/api/v1/tour-packages",
        params={"is_active": "false"},
    )
    assert inactive_list_response.status_code == 200
    assert all(item["slug"] != "inactive-tour" for item in inactive_list_response.json()["data"])

    selection_response = client.get(
        "/api/v1/tour-packages/select/himachal-summer",
    )
    assert selection_response.status_code == 200
    selection_data = selection_response.json()["data"]
    assert selection_data["title"] == "Himachal Summer Escape"
    assert selection_data["banner"] == {
        "image": "https://example.com/default-banner.jpg",
        "video": None,
    }
    assert [variant["name"] for variant in selection_data["variants"]] == [
        "Family Summer",
        "Honeymoon Summer",
    ]
    assert set(selection_data["variants"][0]) == {"id", "name", "season_name"}

    missing_selection_response = client.get(
        "/api/v1/tour-packages/select/missing-tour",
    )
    assert missing_selection_response.status_code == 404

    detail_response = client.get("/api/v1/tour-packages/himachal-summer")
    assert detail_response.status_code == 200
    detail_data = detail_response.json()["data"]
    assert detail_data["default_variant"]["season_name"] == "Summer Special"
    assert len(detail_data["other_variants"]) == 1
    assert "reviews" not in detail_data

    reviews_response = client.get(
        f"/api/v1/reviews/package/{detail_data['id']}",
    )
    assert reviews_response.status_code == 200
    reviews_data = reviews_response.json()
    assert reviews_data["pagination"]["total_items"] == 1
    assert reviews_data["data"][0]["review_gallery"] == [
        {"url": "https://example.com/review-photo.jpg"}
    ]

    variant_response = client.get(
        "/api/v1/tour-packages/himachal-summer/variants/honeymoon-summer"
    )
    assert variant_response.status_code == 200
    variant_data = variant_response.json()["data"]
    assert variant_data["variant"]["slug"] == "honeymoon-summer"
    assert variant_data["variant"]["season_name"] == "Couple Retreat"
    assert variant_data["variant"]["badge"] == "Top Rated"
    assert len(variant_data["other_variants"]) == 1

    inactive_detail_response = client.get("/api/v1/tour-packages/inactive-tour")
    assert inactive_detail_response.status_code == 404

    inactive_variant_response = client.get(
        "/api/v1/tour-packages/inactive-tour/variants/any-variant"
    )
    assert inactive_variant_response.status_code == 404

    app.dependency_overrides.clear()


def test_variant_detail_preserves_multi_currency_person_pricing():
    setup_db()
    app.dependency_overrides[get_db] = override_db

    try:
        create_package_and_variants()
        pricing = [{
            "persons": 2,
            "occupancy_type": "Double/Twin/Triple sharing",
            "list_price": 125000,
            "selling_price": 120000,
            "list_price_usd": 1250,
            "selling_price_usd": 1200,
        }]
        session = TestingSessionLocal()
        variant = session.query(TourVariant).filter_by(slug="honeymoon-summer").one()
        variant.person_pricing = pricing
        session.commit()
        session.close()

        with TestClient(app) as client:
            response = client.get(
                "/api/v1/tour-packages/himachal-summer/variants/honeymoon-summer"
            )

        assert response.status_code == 200
        assert response.json()["data"]["variant"]["person_pricing"] == [{
            **pricing[0],
            "list_price": 125000.0,
            "selling_price": 120000.0,
            "list_price_usd": 1250.0,
            "selling_price_usd": 1200.0,
        }]
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)


def test_package_recommendations_use_recent_views_and_exclude_viewed_tours():
    setup_db()
    app.dependency_overrides[get_db] = override_db

    try:
        viewed_package = create_package_and_variants()
        session = TestingSessionLocal()
        goa_destination = session.query(Destination).filter_by(slug="goa").one()

        similar_package = TourPackage(
            tour_code="TP-3001",
            slug="himachal-similar",
            title="Himachal Mountain Retreat",
            destination_id=viewed_package.destination_id,
            type="DOMESTIC",
            is_featured=False,
        )
        featured_package = TourPackage(
            tour_code="TP-3002",
            slug="goa-featured",
            title="Goa Coastal Escape",
            destination_id=goa_destination.id,
            type="DOMESTIC",
            is_featured=True,
        )
        session.add_all([similar_package, featured_package])
        session.flush()

        for package, variant_slug in (
            (similar_package, "himachal-similar-variant"),
            (featured_package, "goa-featured-variant"),
        ):
            session.add(
                TourVariant(
                    package_id=package.id,
                    slug=variant_slug,
                    name=package.title,
                    valid_from=date(2026, 4, 1),
                    valid_to=date(2026, 6, 30),
                    duration_days=5,
                    duration_nights=4,
                    list_price=2499,
                    selling_price=2299,
                    is_default=True,
                    is_active=True,
                )
            )

        visitor = Visitor(visitor_code="VIS-RECOMMEND")
        session.add(visitor)
        session.flush()
        visitor_session = VisitorSession(visitor_id=visitor.id, landing_page="/")
        session.add(visitor_session)
        session.flush()
        session.add(
            VisitorEvent(
                visitor_id=visitor.id,
                session_id=visitor_session.id,
                event_name="tour_package_view",
                page="/himachal-summer/",
                event_metadata={
                    "package_id": str(viewed_package.id),
                    "slug": viewed_package.slug,
                },
            )
        )
        session.commit()
        session.close()

        with TestClient(app) as client:
            response = client.get(
                "/api/v1/tour-packages/recommendations",
                params={
                    "visitor_id": str(visitor.id),
                    "current_slug": viewed_package.slug,
                    "limit": 2,
                },
            )

            assert response.status_code == 200
            recommendations = response.json()["data"]
            assert [item["slug"] for item in recommendations] == [
                "himachal-similar",
                "goa-featured",
            ]
            assert recommendations[0]["duration"] == "4N | 5D"
            assert viewed_package.slug not in {item["slug"] for item in recommendations}

            fallback_response = client.get("/api/v1/tour-packages/recommendations")
            assert fallback_response.status_code == 200
            fallback_slugs = {
                item["slug"] for item in fallback_response.json()["data"]
            }
            assert "goa-featured" in fallback_slugs
            assert "inactive-tour" not in fallback_slugs
    finally:
        app.dependency_overrides.clear()
        Base.metadata.drop_all(bind=test_engine)
