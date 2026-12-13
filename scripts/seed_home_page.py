from datetime import datetime, timezone

from sqlalchemy import select

from app.db.database import SessionLocal
from app.models.home_page_version import HomePageVersion
from app.services.home_page_seed import load_seed_home_page_config


def main() -> None:
    db = SessionLocal()
    try:
        published = db.scalar(
            select(HomePageVersion).where(HomePageVersion.status == "published")
        )
        if published:
            print(f"Published home page already exists: {published.id}; no changes made.")
            return

        published = HomePageVersion(
            status="published",
            config=load_seed_home_page_config(),
            published_at=datetime.now(timezone.utc),
            note="Initial published home page seed",
        )
        db.add(published)
        db.commit()
        print(f"Seeded published home page version {published.id}.")
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


if __name__ == "__main__":
    main()
