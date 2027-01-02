from typing import Any


def normalize_tour_highlight(item: Any, index: int) -> dict[str, str]:
    if isinstance(item, dict):
        title = item.get("title")
        if title is None:
            title = item.get("text")
        description = item.get("description")
        if description is None:
            description = item.get("subtitle")
        image = item.get("image") if "image" in item else None
        if image is None:
            for key in ("photos", "images", "pictures"):
                candidates = item.get(key)
                if isinstance(candidates, list) and candidates:
                    image = candidates[0]
                    break

        if isinstance(image, dict):
            image = (
                image.get("url")
                or image.get("src")
                or image.get("image")
                or image.get("image_url")
                or image.get("imageUrl")
            )
        return {
            "id": str(item.get("id") or f"h{index + 1}"),
            "title": str(title or "").strip(),
            "description": str(description or "").strip(),
            "image": str(image or "").strip(),
        }

    return {
        "id": f"h{index + 1}",
        "title": str(item or "").strip(),
        "description": "",
        "image": "",
    }
