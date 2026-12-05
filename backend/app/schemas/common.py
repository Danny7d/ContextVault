import re

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


def clean_required_name(value: str | None, *, label: str) -> str | None:
    """Trim a name field and reject blank strings."""
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{label} cannot be blank")
    return cleaned


def clean_slug(value: str | None) -> str | None:
    """Normalize and validate a URL-safe lowercase slug."""
    if value is None:
        return None
    cleaned = value.strip().lower()
    if not cleaned or not SLUG_RE.match(cleaned):
        raise ValueError("Slug must contain lowercase letters, numbers, and single hyphens only")
    return cleaned


def clean_optional_description(value: str | None) -> str | None:
    """Trim optional description text, turning blank strings into None."""
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None
