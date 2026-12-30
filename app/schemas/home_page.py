import json
import uuid
from datetime import datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import nh3
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator


MAX_CONFIG_BYTES = 256 * 1024
MAX_SECTIONS = 30

HOME_PAGE_LINKS = (
    "/tours",
    "/tours?is_featured=true",
    "/tours?type=DOMESTIC",
    "/tours?type=INTERNATIONAL",
    "/tours?badge=SPECIAL_OFFER",
    "/destinations",
    "/custom-tour-enquiry",
)

ALLOWED_RICH_TEXT_TAGS = {
    "p",
    "br",
    "strong",
    "em",
    "ul",
    "ol",
    "li",
    "h2",
    "h3",
    "a",
}
HOME_PAGE_SECTION_TYPE_NAMES = {
    "hero",
    "category_tabs",
    "featured_packages",
    "destination_grid",
    "package_grid",
    "cta",
    "testimonials",
    "feature_grid",
    "image_text",
    "rich_text",
}


class HomePageConfigValidationError(ValueError):
    def __init__(self, details: list[dict[str, str]]):
        self.details = details
        super().__init__("Home page configuration is invalid")


def validate_home_page_config(value: Any) -> "HomePageConfig":
    try:
        payload_size = len(
            json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        )
    except (TypeError, ValueError):
        payload_size = 0

    if payload_size > MAX_CONFIG_BYTES:
        raise HomePageConfigValidationError(
            [{"field": "config", "message": f"Page configuration must not exceed {MAX_CONFIG_BYTES} bytes"}]
        )

    if isinstance(value, dict) and isinstance(value.get("sections"), list):
        ids: dict[str, int] = {}
        orders: dict[int, int] = {}
        duplicate_details = []
        for index, section in enumerate(value["sections"]):
            if not isinstance(section, dict):
                continue
            section_id = section.get("id")
            if isinstance(section_id, str):
                try:
                    normalized_id = str(uuid.UUID(section_id))
                except ValueError:
                    normalized_id = section_id
                if normalized_id in ids:
                    duplicate_details.append(
                        {"field": f"sections.{index}.id", "message": "Section ids must be unique"}
                    )
                else:
                    ids[normalized_id] = index
            order = section.get("order")
            if isinstance(order, int) and not isinstance(order, bool):
                if order in orders:
                    duplicate_details.append(
                        {"field": f"sections.{index}.order", "message": "Section order values must be unique"}
                    )
                else:
                    orders[order] = index
        if duplicate_details:
            raise HomePageConfigValidationError(duplicate_details)

    if isinstance(value, dict) and isinstance(value.get("heroImages"), dict):
        hero_errors = []
        for field_name in ("tours", "destinations", "contact", "wishlist", "referrals", "invite", "leaderboard"):
            field_value = value["heroImages"].get(field_name)
            if field_value in (None, ""):
                continue
            try:
                validate_url(field_value)
            except ValueError as exc:
                hero_errors.append({"field": f"heroImages.{field_name}", "message": str(exc)})
        if hero_errors:
            raise HomePageConfigValidationError(hero_errors)

    try:
        return HomePageConfig.model_validate(value)
    except ValidationError as error:
        details = []
        for item in error.errors():
            path = list(item.get("loc", ()))
            if (
                len(path) >= 3
                and path[0] == "sections"
                and isinstance(path[1], int)
                and path[2] in HOME_PAGE_SECTION_TYPE_NAMES
            ):
                path.pop(2)
            field_path = ".".join(str(part) for part in path) or "config"
            if path and path[0] == "heroImages":
                field_path = "heroImages" + ("." + ".".join(str(part) for part in path[1:]) if len(path) > 1 else "")
            if path and path[0] == "hero_images":
                field_path = "heroImages" + ("." + ".".join(str(part) for part in path[1:]) if len(path) > 1 else "")
            if field_path.startswith("heroImages.") and len(path) == 1:
                field_path = "heroImages"
            details.append(
                {
                    "field": field_path,
                    "message": item.get("msg", "Invalid input"),
                }
            )
        raise HomePageConfigValidationError(details) from error


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


def validate_url(value: str | None) -> str | None:
    if value is None or value == "":
        return value

    parsed = urlsplit(value)
    if parsed.scheme:
        if parsed.scheme.lower() not in {"http", "https", "mailto", "tel"}:
            raise ValueError("URL scheme must be http, https, mailto, or tel")
        if parsed.scheme.lower() in {"http", "https"} and not parsed.netloc:
            raise ValueError("HTTP(S) URLs must include a host")
        return value

    if value.startswith("//") or value.startswith("\\\\"):
        raise ValueError("Protocol-relative URLs are not allowed")

    if any(ord(char) < 32 for char in value):
        raise ValueError("URL contains control characters")

    return value


def validate_internal_link(value: str) -> str:
    if value not in HOME_PAGE_LINKS:
        raise ValueError("Select one of the supported site links")
    return value


def _allow_relative_rich_text_url(value: str) -> str | None:
    if value.startswith("//") or value.startswith("\\\\"):
        return None
    return value


def sanitize_rich_text(value: str) -> str:
    return nh3.clean(
        value,
        tags=ALLOWED_RICH_TEXT_TAGS,
        clean_content_tags={"script", "style", "iframe", "object", "embed"},
        attributes={"a": {"href", "title"}},
        url_schemes={"http", "https", "mailto", "tel"},
        url_relative=_allow_relative_rich_text_url,
        link_rel="noopener noreferrer",
        strip_comments=True,
    )


class ThemeConfig(StrictModel):
    primary: str = Field(default="#0094DA", pattern=r"^#[0-9A-Fa-f]{6}$")
    secondary: str = Field(default="#1B2D4B", pattern=r"^#[0-9A-Fa-f]{6}$")
    accent: str = Field(default="#F26522", pattern=r"^#[0-9A-Fa-f]{6}$")
    font_family: Literal["Poppins", "Inter", "system-ui"] = Field(
        default="Poppins",
        alias="fontFamily",
    )
    border_radius: int = Field(default=16, ge=0, le=40, alias="borderRadius")
    logo: str = Field(default="", max_length=1000)
    logo_alt: str = Field(default="", max_length=200, alias="logoAlt")
    favicon: str = Field(default="", max_length=1000)
    favicon_alt: str = Field(default="", max_length=200, alias="faviconAlt")
    button_style: Literal["rounded", "pill", "square"] = Field(
        default="rounded",
        alias="buttonStyle",
    )
    default_mode: Literal["light", "dark"] = Field(default="light", alias="defaultMode")

    @model_validator(mode="after")
    def validate_asset_urls(self):
        self.logo = validate_url(self.logo) or ""
        self.favicon = validate_url(self.favicon) or ""
        return self


class HeroImagesConfig(StrictModel):
    tours: str = Field(default="", max_length=1000)
    tours_alt: str = Field(default="", max_length=200, alias="toursAlt")
    destinations: str = Field(default="", max_length=1000)
    destinations_alt: str = Field(default="", max_length=200, alias="destinationsAlt")
    contact: str = Field(default="", max_length=1000)
    contact_alt: str = Field(default="", max_length=200, alias="contactAlt")
    wishlist: str = Field(default="", max_length=1000)
    wishlist_alt: str = Field(default="", max_length=200, alias="wishlistAlt")
    referrals: str = Field(default="", max_length=1000)
    referrals_alt: str = Field(default="", max_length=200, alias="referralsAlt")
    invite: str = Field(default="", max_length=1000)
    invite_alt: str = Field(default="", max_length=200, alias="inviteAlt")
    leaderboard: str = Field(default="", max_length=1000)
    leaderboard_alt: str = Field(default="", max_length=200, alias="leaderboardAlt")

    @model_validator(mode="after")
    def validate_asset_urls(self):
        for field_name in (
            "tours",
            "destinations",
            "contact",
            "wishlist",
            "referrals",
            "invite",
            "leaderboard",
        ):
            setattr(self, field_name, validate_url(getattr(self, field_name)) or "")
        return self


class SeoConfig(StrictModel):
    title: str = Field(default="Gantabyaa | India Tour Packages & Travel Experiences", max_length=120)
    description: str = Field(
        default="Explore curated domestic and international tours from Gantabyaa.",
        max_length=320,
    )
    og_image: str = Field(default="https://gantabyaa.com/gantabyaa_og.png", max_length=1000, alias="ogImage")
    og_image_alt: str = Field(default="", max_length=200, alias="ogImageAlt")

    @model_validator(mode="after")
    def validate_og_image(self):
        self.og_image = validate_url(self.og_image) or ""
        return self


class SectionSchedule(StrictModel):
    start: datetime | None = None
    end: datetime | None = None

    @model_validator(mode="after")
    def validate_window(self):
        if self.start and self.end and self.end <= self.start:
            raise ValueError("Schedule end must be after start")
        return self


class DeviceVisibility(StrictModel):
    desktop: bool = True
    mobile: bool = True


class HomePageSection(StrictModel):
    id: uuid.UUID
    enabled: bool = True
    order: int = Field(ge=0, le=MAX_SECTIONS - 1)
    schedule: SectionSchedule | None = None
    devices: DeviceVisibility = Field(default_factory=DeviceVisibility)


class HeroProps(StrictModel):
    eyebrow: str = Field(default="Since 1994 · 30+ Years of Trusted Journeys", max_length=120)
    heading: str = Field(default="Explore Your Next Destination", max_length=120)
    highlight: str = Field(default="Next Destination", max_length=80)
    subtitle: str = Field(default="", max_length=500)
    image: str = Field(default="", max_length=1000)
    image_alt: str = Field(default="", max_length=200, alias="imageAlt")
    image_opacity: int = Field(default=55, ge=0, le=100, alias="imageOpacity")
    overlay_opacity: int = Field(default=65, ge=0, le=100, alias="overlayOpacity")
    search_enabled: bool = Field(default=True, alias="searchEnabled")
    popular_destinations_enabled: bool = Field(default=True, alias="popularDestinationsEnabled")
    alignment: Literal["left", "center"] = "center"
    overlay: Literal["light", "dark"] = "dark"

    @model_validator(mode="after")
    def validate_image(self):
        self.image = validate_url(self.image) or ""
        return self


class CategoryItem(StrictModel):
    title: str = Field(max_length=60)
    subtitle: str = Field(default="", max_length=80)
    icon: Literal["Compass", "MapPin", "Globe", "Sparkles", "Tag", "Sparkle"] = "Compass"
    link: str

    @model_validator(mode="after")
    def validate_link(self):
        self.link = validate_internal_link(self.link)
        return self


class CategoryTabsProps(StrictModel):
    title: str = Field(default="Popular Categories", max_length=80)
    items: list[CategoryItem] = Field(min_length=1, max_length=6)


class DynamicSectionProps(StrictModel):
    title: str = Field(max_length=120)
    eyebrow: str = Field(default="", max_length=80)
    subtitle: str = Field(default="", max_length=320)
    item_count: int = Field(default=4, ge=1, le=12, alias="itemCount")
    view_all_link: str = Field(default="/tours", alias="viewAllLink")

    @model_validator(mode="after")
    def validate_view_all_link(self):
        self.view_all_link = validate_internal_link(self.view_all_link)
        return self


class PackageGridFilters(StrictModel):
    type: Literal["ALL", "DOMESTIC", "INTERNATIONAL"] = "ALL"
    featured_only: bool = Field(default=False, alias="featuredOnly")


class PackageGridProps(DynamicSectionProps):
    filters: PackageGridFilters = Field(default_factory=PackageGridFilters)


class FeaturedPackagesProps(DynamicSectionProps):
    view_all_link: Literal["/tours?is_featured=true"] = Field(
        default="/tours?is_featured=true",
        alias="viewAllLink",
    )


class DestinationGridProps(DynamicSectionProps):
    view_all_link: Literal["/destinations"] = Field(default="/destinations", alias="viewAllLink")


class HeroSection(HomePageSection):
    type: Literal["hero"] = "hero"
    props: HeroProps


class CategoryTabsSection(HomePageSection):
    type: Literal["category_tabs"] = "category_tabs"
    props: CategoryTabsProps


class FeaturedPackagesSection(HomePageSection):
    type: Literal["featured_packages"] = "featured_packages"
    props: FeaturedPackagesProps


class DestinationGridSection(HomePageSection):
    type: Literal["destination_grid"] = "destination_grid"
    props: DestinationGridProps


class PackageGridSection(HomePageSection):
    type: Literal["package_grid"] = "package_grid"
    props: PackageGridProps


class ActionLink(StrictModel):
    label: str = Field(max_length=60)
    url: str = Field(max_length=1000)
    style: Literal["primary", "accent", "outline", "whatsapp"] = "primary"

    @model_validator(mode="after")
    def validate_action_url(self):
        self.url = validate_url(self.url) or ""
        return self


class CtaProps(StrictModel):
    eyebrow: str = Field(default="", max_length=100)
    title: str = Field(max_length=160)
    body: str = Field(default="", max_length=600)
    actions: list[ActionLink] = Field(default_factory=list, max_length=3)
    style: Literal["navy_gradient", "light"] = "navy_gradient"


class CtaSection(HomePageSection):
    type: Literal["cta"] = "cta"
    props: CtaProps


class TestimonialItem(StrictModel):
    name: str = Field(max_length=100)
    location: str = Field(default="", max_length=80)
    trip: str = Field(default="", max_length=120)
    rating: int = Field(default=5, ge=1, le=5)
    quote: str = Field(max_length=1000)
    avatar: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def validate_avatar(self):
        self.avatar = validate_url(self.avatar) or ""
        return self


class TestimonialsProps(StrictModel):
    eyebrow: str = Field(default="Real Experiences", max_length=80)
    title: str = Field(max_length=120)
    subtitle: str = Field(default="", max_length=320)
    items: list[TestimonialItem] = Field(min_length=1, max_length=12)


class TestimonialsSection(HomePageSection):
    type: Literal["testimonials"] = "testimonials"
    props: TestimonialsProps


class FeatureItem(StrictModel):
    icon: Literal["Award", "ShieldCheck", "Headphones", "HeartHandshake"] = "Award"
    title: str = Field(max_length=80)
    description: str = Field(max_length=240)


class FeatureGridProps(StrictModel):
    eyebrow: str = Field(default="Why Gantabyaa", max_length=80)
    title: str = Field(max_length=120)
    items: list[FeatureItem] = Field(min_length=1, max_length=8)


class FeatureGridSection(HomePageSection):
    type: Literal["feature_grid"] = "feature_grid"
    props: FeatureGridProps


class ImageTextProps(StrictModel):
    eyebrow: str = Field(default="", max_length=100)
    title: str = Field(max_length=160)
    highlight: str = Field(default="", max_length=80)
    body: str = Field(default="", max_length=3000)
    image: str = Field(default="", max_length=1000)
    image_alt: str = Field(default="", max_length=200, alias="imageAlt")
    video: str = Field(default="", max_length=1000)
    video_alt: str = Field(default="", max_length=200, alias="videoAlt")
    image_label: str = Field(default="", max_length=120, alias="imageLabel")
    badges: list[str] = Field(default_factory=list, max_length=8)
    actions: list[ActionLink] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def validate_media_urls(self):
        self.image = validate_url(self.image) or ""
        self.video = validate_url(self.video) or ""
        return self


class ImageTextSection(HomePageSection):
    type: Literal["image_text"] = "image_text"
    props: ImageTextProps


class RichTextProps(StrictModel):
    html: str = Field(default="", max_length=12000)
    alignment: Literal["left", "center"] = "left"

    @model_validator(mode="after")
    def sanitize_html(self):
        self.html = sanitize_rich_text(self.html)
        return self


class RichTextSection(HomePageSection):
    type: Literal["rich_text"] = "rich_text"
    props: RichTextProps


HomePageSectionUnion = Annotated[
    HeroSection
    | CategoryTabsSection
    | FeaturedPackagesSection
    | DestinationGridSection
    | PackageGridSection
    | CtaSection
    | TestimonialsSection
    | FeatureGridSection
    | ImageTextSection
    | RichTextSection,
    Field(discriminator="type"),
]


class HomePageConfig(StrictModel):
    version: Literal[1] = 1
    theme: ThemeConfig = Field(default_factory=ThemeConfig)
    seo: SeoConfig = Field(default_factory=SeoConfig)
    hero_images: HeroImagesConfig = Field(
        default_factory=HeroImagesConfig,
        alias="heroImages",
    )
    sections: list[HomePageSectionUnion] = Field(max_length=MAX_SECTIONS)

    @model_validator(mode="before")
    @classmethod
    def enforce_payload_size(cls, value: Any):
        try:
            payload = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError):
            return value
        if len(payload) > MAX_CONFIG_BYTES:
            raise ValueError(f"Page configuration must not exceed {MAX_CONFIG_BYTES} bytes")
        return value

    @model_validator(mode="after")
    def validate_unique_section_identity_and_order(self):
        section_ids = [section.id for section in self.sections]
        if len(section_ids) != len(set(section_ids)):
            raise ValueError("Section ids must be unique")

        section_orders = [section.order for section in self.sections]
        if len(section_orders) != len(set(section_orders)):
            raise ValueError("Section order values must be unique")
        return self


SectionType = (
    HeroSection
    | CategoryTabsSection
    | FeaturedPackagesSection
    | DestinationGridSection
    | PackageGridSection
    | CtaSection
    | TestimonialsSection
    | FeatureGridSection
    | ImageTextSection
    | RichTextSection
)
