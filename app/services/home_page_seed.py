import json
from pathlib import Path
from typing import Any

from app.schemas.home_page import validate_home_page_config


SEED_CONFIG_PATH = Path(__file__).resolve().parents[1] / "data" / "home_page_seed.json"


def load_seed_home_page_config() -> dict[str, Any]:
    with SEED_CONFIG_PATH.open("r", encoding="utf-8") as seed_file:
        seed_config = json.load(seed_file)
    return validate_home_page_config(seed_config).model_dump(
        mode="json",
        by_alias=True,
    )
