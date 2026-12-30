from dataclasses import dataclass
from typing import Type

from pydantic import BaseModel

from app.schemas.home_page import (
    CategoryTabsSection,
    CtaSection,
    DestinationGridSection,
    FeatureGridSection,
    FeaturedPackagesSection,
    HeroSection,
    ImageTextSection,
    PackageGridSection,
    RichTextSection,
    TestimonialsSection,
)


@dataclass(frozen=True)
class SectionTypeDefinition:
    type: str
    label: str
    section_schema: Type[BaseModel]
    renderer: str
    default_props: dict
    widgets: dict[str, str]

    def as_public_schema(self) -> dict:
        return {
            "type": self.type,
            "label": self.label,
            "renderer": self.renderer,
            "schema": self.section_schema.model_json_schema(by_alias=True),
            "defaultProps": self.default_props,
            "widgets": self.widgets,
        }


SECTION_REGISTRY: dict[str, SectionTypeDefinition] = {
    "hero": SectionTypeDefinition(
        type="hero",
        label="Hero and tour search",
        section_schema=HeroSection,
        renderer="HeroSection",
        default_props={
            "eyebrow": "Since 1994 · 30+ Years of Trusted Journeys",
            "heading": "Explore Your Next Destination",
            "highlight": "Next Destination",
            "subtitle": "",
            "image": "",
            "imageAlt": "",
            "imageOpacity": 55,
            "overlayOpacity": 65,
            "searchEnabled": True,
            "popularDestinationsEnabled": True,
            "alignment": "center",
            "overlay": "dark",
        },
        widgets={
            "eyebrow": "text",
            "heading": "text",
            "highlight": "text",
            "subtitle": "textarea",
            "image": "image",
            "imageAlt": "text",
            "imageOpacity": "number",
            "overlayOpacity": "number",
            "searchEnabled": "switch",
            "popularDestinationsEnabled": "switch",
            "alignment": "select",
            "overlay": "select",
        },
    ),
    "category_tabs": SectionTypeDefinition(
        type="category_tabs",
        label="Tour category links",
        section_schema=CategoryTabsSection,
        renderer="CategoryTabsSection",
        default_props={
            "title": "Popular Categories",
            "items": [
                {"title": "All Holidays", "subtitle": "Handcrafted Tours", "icon": "Compass", "link": "/tours"},
                {"title": "Domestic Tours", "subtitle": "Incredible India", "icon": "MapPin", "link": "/tours?type=DOMESTIC"},
                {"title": "International", "subtitle": "Global Escapes", "icon": "Globe", "link": "/tours?type=INTERNATIONAL"},
                {"title": "Featured Tours", "subtitle": "Highest Rated", "icon": "Sparkles", "link": "/tours?is_featured=true"},
                {"title": "Special Offers", "subtitle": "Seasonal Deals", "icon": "Tag", "link": "/tours?badge=SPECIAL_OFFER"},
                {"title": "Custom Tour", "subtitle": "Tailor-Made Trips", "icon": "Sparkle", "link": "/custom-tour-enquiry"},
            ]
        },
        widgets={"items": "list-of-items"},
    ),
    "featured_packages": SectionTypeDefinition(
        type="featured_packages",
        label="Featured tours",
        section_schema=FeaturedPackagesSection,
        renderer="PackageGridSection",
        default_props={
            "title": "Featured Tours & Top Picks",
            "eyebrow": "Handpicked Journeys",
            "subtitle": "",
            "itemCount": 4,
            "viewAllLink": "/tours?is_featured=true",
        },
        widgets={
            "title": "text",
            "eyebrow": "text",
            "subtitle": "textarea",
            "itemCount": "number",
            "viewAllLink": "select",
        },
    ),
    "destination_grid": SectionTypeDefinition(
        type="destination_grid",
        label="Trending destinations",
        section_schema=DestinationGridSection,
        renderer="DestinationGridSection",
        default_props={
            "title": "Trending Destinations",
            "eyebrow": "Top Places to Visit",
            "subtitle": "",
            "itemCount": 6,
            "viewAllLink": "/destinations",
        },
        widgets={
            "title": "text",
            "eyebrow": "text",
            "subtitle": "textarea",
            "itemCount": "number",
            "viewAllLink": "select",
        },
    ),
    "package_grid": SectionTypeDefinition(
        type="package_grid",
        label="Filtered tour packages",
        section_schema=PackageGridSection,
        renderer="PackageGridSection",
        default_props={
            "title": "Holiday Packages",
            "eyebrow": "",
            "subtitle": "",
            "itemCount": 4,
            "viewAllLink": "/tours",
            "filters": {"type": "ALL", "featuredOnly": False},
        },
        widgets={
            "title": "text",
            "eyebrow": "text",
            "subtitle": "textarea",
            "itemCount": "number",
            "viewAllLink": "select",
            "filters": "object",
        },
    ),
    "cta": SectionTypeDefinition(
        type="cta",
        label="Call to action",
        section_schema=CtaSection,
        renderer="CtaSection",
        default_props={
            "eyebrow": "",
            "title": "Plan a custom trip",
            "body": "",
            "actions": [],
            "style": "navy_gradient",
        },
        widgets={
            "eyebrow": "text",
            "title": "text",
            "body": "textarea",
            "actions": "list-of-items",
            "style": "select",
        },
    ),
    "testimonials": SectionTypeDefinition(
        type="testimonials",
        label="Traveller stories",
        section_schema=TestimonialsSection,
        renderer="TestimonialsSection",
        default_props={
            "eyebrow": "Real Experiences",
            "title": "Loved by our travellers",
            "subtitle": "",
            "items": [
                {
                    "name": "Traveller",
                    "location": "",
                    "trip": "",
                    "rating": 5,
                    "quote": "A memorable, thoughtfully planned journey.",
                    "avatar": "",
                }
            ],
        },
        widgets={
            "eyebrow": "text",
            "title": "text",
            "subtitle": "textarea",
            "items": "list-of-items",
        },
    ),
    "feature_grid": SectionTypeDefinition(
        type="feature_grid",
        label="Benefits grid",
        section_schema=FeatureGridSection,
        renderer="FeatureGridSection",
        default_props={
            "eyebrow": "Why Gantabyaa",
            "title": "Travel With Complete Confidence",
            "items": [
                {
                    "icon": "Award",
                    "title": "Trusted experience",
                    "description": "Travel with experienced people who care.",
                }
            ],
        },
        widgets={
            "eyebrow": "text",
            "title": "text",
            "items": "list-of-items",
        },
    ),
    "image_text": SectionTypeDefinition(
        type="image_text",
        label="Image and story",
        section_schema=ImageTextSection,
        renderer="ImageTextSection",
        default_props={
            "eyebrow": "About Our Journey",
            "title": "Travel should change the way you feel.",
            "highlight": "feel.",
            "body": "We create thoughtful journeys that bring you closer to the places, people, and moments that matter.",
            "image": "https://images.unsplash.com/photo-1506905925346-21bda4d32df4?auto=format&fit=crop&w=2000&q=90",
            "imageAlt": "A scenic Gantabyaa travel journey",
            "video": "",
            "videoAlt": "",
            "imageLabel": "Curated travel experiences",
            "badges": [],
            "actions": [],
        },
        widgets={
            "eyebrow": "text",
            "title": "text",
            "highlight": "text",
            "body": "textarea",
            "image": "image",
            "imageAlt": "text",
            "video": "video",
            "videoAlt": "text",
            "imageLabel": "text",
            "badges": "list-of-items",
            "actions": "list-of-items",
        },
    ),
    "rich_text": SectionTypeDefinition(
        type="rich_text",
        label="Rich text",
        section_schema=RichTextSection,
        renderer="RichTextSection",
        default_props={"html": "", "alignment": "left"},
        widgets={"html": "rich-text", "alignment": "select"},
    ),
}


def section_type_schemas() -> list[dict]:
    return [definition.as_public_schema() for definition in SECTION_REGISTRY.values()]
