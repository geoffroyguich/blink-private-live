"""Display labels only. Product codes do not establish stream capabilities."""

from typing import Any

# Inferred families. Several outwardly different cameras can have the same
# product code. Do not infer the finish, region or doorbell generation.
FAMILIES = {
    "white": "Indoor (1st gen)",
    "xt": "XT",
    "xt2": "XT2",
    "catalina": "Indoor / Outdoor (3rd gen)",
    "sedona": "Outdoor 4",
    "owl": "Mini",
    "mini": "Mini",
    "hawk": "Mini 2",
    "superior": "Wired Floodlight",
    "lotus": "Video Doorbell",
    "orchid": "Video Doorbell",
    "tulip": "Video Doorbell",
    "freesia": "Video Doorbell",
    "doorbell": "Video Doorbell",
}


def model_name(camera: Any) -> str | None:
    """Return only a known code. Unknown Blink fields can contain private text."""
    value = getattr(camera, "product_type", None)
    if not isinstance(value, str) or not value:
        return None
    code = value.lower()
    return code if code in FAMILIES else "unlisted"


def family(camera: Any) -> str:
    """Use the product code first. The Mini API also serves other wired devices."""
    label = FAMILIES.get(model_name(camera))
    if label:
        return label
    route = getattr(camera, "camera_type", None)
    if route == "doorbell":
        return "Video Doorbell"
    if route == "mini":
        return "Mini / wired camera"
    return "Unknown"
