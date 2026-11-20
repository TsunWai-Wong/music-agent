"""Put URLs in one standard form, so one page always gets one key."""

from fnmatch import fnmatchcase
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def normalize_url(url: str, tracking_params: list[str]) -> str:
    """Return a URL in a standard form, for comparing and storing.

    Lowercases the scheme and host, and drops the default port, the
    fragment, a trailing slash and tracking params. The rest of the query
    is sorted.

    Args:
        url: The URL.
        tracking_params: Query names to drop, as lowercase shell patterns
            such as "utm_*".

    Returns:
        The standard form. A URL that can't be read comes back stripped of
        spaces only.
    """
    text = url.strip()
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:
        return text

    scheme = parts.scheme.lower()
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    if port is not None and port != _find_default_port(scheme):
        host = f"{host}:{port}"
    query = sorted(
        (name, value)
        for name, value in parse_qsl(parts.query, keep_blank_values=True)
        if not any(fnmatchcase(name.lower(), pattern) for pattern in tracking_params)
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def _find_default_port(scheme: str) -> int | None:
    """Return the port a scheme uses when a URL names none.

    Args:
        scheme: The lowercase scheme, such as "https".

    Returns:
        The port, or None for a scheme without one.
    """
    match scheme:
        case "http":
            return 80
        case "https":
            return 443
        case _:
            return None
