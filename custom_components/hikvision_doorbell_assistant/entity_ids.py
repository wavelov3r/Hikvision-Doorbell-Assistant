"""Default entity IDs for the integration."""

from homeassistant.util import slugify


def suggested_entity_id(domain: str, device_name: str, entry_id: str, key: str = "") -> str:
    """Suggest a prefixed ID without affecting user-renamed registry entries."""
    device = slugify(device_name) or entry_id.lower()
    suffix = f"_{key}" if key else ""
    return f"{domain}.hikassist_{device}{suffix}"
