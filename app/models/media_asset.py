import uuid

from sqlalchemy import BigInteger, ForeignKey, String, Text, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import ActiveEntity


class MediaAsset(ActiveEntity):
    __tablename__ = "media_assets"

    url: Mapped[str] = mapped_column(String(1000), nullable=False, unique=True)
    cdn_path: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    mime_type: Mapped[str] = mapped_column(String(100), nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    alt_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    uploaded_by_account_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("accounts.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
