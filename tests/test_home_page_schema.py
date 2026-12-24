import json
import uuid
from pathlib import Path

import pytest

from app.schemas.home_page import (
    HomePageConfigValidationError,
    validate_home_page_config,
)
from app.services.home_page_sections import SECTION_REGISTRY
from app.services.home_page_seed import load_seed_home_page_config


def _package_grid_config(**props):
    return {
        "version": 1,
        "sections": [
            {
                "id": str(uuid.uuid4()),
                "type": "package_grid",
                "enabled": True,
                "order": 0,
                "props": {
                    "title": "Domestic holidays",
                    "viewAllLink": "/tours?type=DOMESTIC",
                    **props,
                },
            }
        ],
    }


def test_registry_defaults_validate_against_their_section_schemas():
    assert len(SECTION_REGISTRY) == 10
    for definition in SECTION_REGISTRY.values():
        props_schema = definition.section_schema.model_fields["props"].annotation
        props_schema.model_validate(definition.default_props)


def test_seed_config_matches_bundled_client_copy_when_present():
    server_seed = load_seed_home_page_config()
    client_seed_path = (
        Path(__file__).resolve().parents[2]
        / "GantabyaWeb"
        / "src"
        / "homePage"
        / "seedConfig.json"
    )
    if client_seed_path.is_file():
        with client_seed_path.open("r", encoding="utf-8") as seed_file:
            assert json.load(seed_file) == server_seed

    assert len(server_seed["sections"]) == 10


def test_hero_image_config_is_validated_and_defaults_for_existing_configs():
    config = validate_home_page_config(
        {
            "version": 1,
            "sections": [],
            "heroImages": {
                "tours": "https://example.com/tours.jpg",
                "destinations": "/destinations.jpg",
            },
        }
    )

    assert config.hero_images.tours == "https://example.com/tours.jpg"
    assert config.hero_images.destinations == "/destinations.jpg"
    assert config.hero_images.leaderboard == ""

    with pytest.raises(HomePageConfigValidationError) as error:
        validate_home_page_config(
            {
                "version": 1,
                "sections": [],
                "heroImages": {"tours": "javascript:alert(1)"},
            }
        )

    assert error.value.details[0]["field"] == "heroImages.tours"


def test_dynamic_sections_reject_unapproved_filters_and_bound_item_count():
    with pytest.raises(HomePageConfigValidationError) as error:
        validate_home_page_config(
            _package_grid_config(
                itemCount=13,
                filters={"type": "DOMESTIC", "query": "untrusted"},
            )
        )

    fields = {detail["field"] for detail in error.value.details}
    assert "sections.0.props.itemCount" in fields
    assert any("filters.query" in field for field in fields)


def test_hero_opacity_values_are_bounded():
    config = validate_home_page_config(
        {
            "version": 1,
            "sections": [
                {
                    "id": str(uuid.uuid4()),
                    "type": "hero",
                    "order": 0,
                    "props": {
                        "heading": "Explore",
                        "image": "/hero.jpg",
                        "imageOpacity": 70,
                        "overlayOpacity": 45,
                    },
                }
            ],
        }
    )

    assert config.sections[0].props.image_opacity == 70
    assert config.sections[0].props.overlay_opacity == 45

    with pytest.raises(HomePageConfigValidationError) as error:
        validate_home_page_config(
            {
                "version": 1,
                "sections": [
                    {
                        "id": str(uuid.uuid4()),
                        "type": "hero",
                        "order": 0,
                        "props": {
                            "heading": "Explore",
                            "imageOpacity": 101,
                        },
                    }
                ],
            }
        )

    assert error.value.details[0]["field"] == "sections.0.props.imageOpacity"


def test_rich_text_is_sanitized_and_relative_links_are_preserved():
    config = validate_home_page_config(
        {
            "version": 1,
            "sections": [
                {
                    "id": str(uuid.uuid4()),
                    "type": "rich_text",
                    "order": 0,
                    "props": {
                        "html": (
                            '<p>Safe <strong>text</strong></p>'
                            '<script>alert(1)</script>'
                            '<a href="javascript:alert(1)">unsafe</a>'
                            '<a href="/contact">contact</a>'
                        )
                    },
                }
            ],
        }
    )

    clean_html = config.sections[0].props.html
    assert "<script" not in clean_html
    assert "javascript:" not in clean_html
    assert '<a href="/contact"' in clean_html
    assert "noopener noreferrer" in clean_html


def test_duplicate_section_ids_return_indexed_error_paths():
    section_id = str(uuid.uuid4())
    with pytest.raises(HomePageConfigValidationError) as error:
        validate_home_page_config(
            {
                "version": 1,
                "sections": [
                    {
                        "id": section_id,
                        "type": "rich_text",
                        "order": 0,
                        "props": {"html": "First"},
                    },
                    {
                        "id": section_id,
                        "type": "rich_text",
                        "order": 1,
                        "props": {"html": "Second"},
                    },
                ],
            }
        )

    assert error.value.details == [
        {"field": "sections.1.id", "message": "Section ids must be unique"}
    ]
