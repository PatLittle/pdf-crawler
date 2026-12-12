"""Match stable PDF download URLs before redirects to temporary storage."""

import re
from urllib.parse import urlsplit, urlunsplit


def compile_pdf_url_pattern(pattern):
    """Compile a URL template with {uuid} and {file} path placeholders.

    Query strings and fragments do not participate in matching. An empty
    template allows all PDF URLs, preserving the default crawler behaviour.
    """
    if not pattern:
        return None
    parsed = urlsplit(pattern)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("PDF URL pattern must start with http:// or https://")
    if parsed.query or parsed.fragment or "{" in parsed.netloc:
        raise ValueError("PDF URL pattern must contain only a host and path")
    literal = pattern.replace("{uuid}", "").replace("{file}", "")
    if "{" in literal or "}" in literal:
        raise ValueError("PDF URL pattern supports only {uuid} and {file}")
    expression = re.escape(pattern)
    expression = expression.replace(
        re.escape("{uuid}"),
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    )
    expression = expression.replace(re.escape("{file}"), r"[^/]+")
    return re.compile(expression, re.IGNORECASE)


def matches_pdf_url(url, compiled_pattern):
    """Match the full stable URL, ignoring its query string and fragment."""
    if compiled_pattern is None:
        return True
    parsed = urlsplit(url)
    return compiled_pattern.fullmatch(
        urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
    ) is not None
