import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.home_page import HomePageConfig


class HomePageDraftUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    config: dict[str, Any]
    row_version: int = Field(ge=1, alias="rowVersion")


class HomePageVersionActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    row_version: int = Field(ge=1, alias="rowVersion")


class HomePageVersionsDeleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version_ids: list[uuid.UUID] = Field(min_length=1, max_length=100, alias="versionIds")


class HomePageDraftResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    status: str
    config: HomePageConfig
    row_version: int = Field(alias="rowVersion")
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")


class HomePageVersionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    status: str
    note: str | None = None
    created_by_account_id: uuid.UUID | None = Field(default=None, alias="createdBy")
    created_at: datetime = Field(alias="createdAt")
    published_at: datetime | None = Field(default=None, alias="publishedAt")


class HomePageMediaResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)

    id: uuid.UUID
    url: str
    mime_type: str = Field(alias="mimeType")
    file_size: int = Field(alias="fileSize")
    alt_text: str | None = Field(default=None, alias="altText")
    created_at: datetime = Field(alias="createdAt")


class HomePageMediaUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    alt_text: str | None = Field(default=None, max_length=500, alias="altText")
