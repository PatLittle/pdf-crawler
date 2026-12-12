"""URL prefix exclusions shared by issue parsing and crawl download paths."""
import json
import os
import re
from urllib.error import URLError
from urllib.parse import urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, build_opener


def normalize_exclusions(urls):
    """Validate full HTTP(S) URL prefixes, preserving case-sensitive paths."""
    result = []
    for url in urls:
        url = url.strip()
        parsed = urlsplit(url)
        if (parsed.scheme not in ('http', 'https') or not parsed.hostname
                or parsed.username or parsed.password or any(c.isspace() for c in url)):
            raise ValueError('Each excluded URL must be a full http:// or https:// URL')
        normalized = urlunsplit((parsed.scheme, parsed.netloc.lower(),
                                 parsed.path or '/', parsed.query, ''))
        if normalized not in result:
            result.append(normalized)
    return result


def is_excluded(url, exclusions):
    """Match literal URL prefixes; ignore fragments and normalize host case."""
    parsed = urlsplit(url)
    normalized = urlunsplit((parsed.scheme, parsed.netloc.lower(),
                             parsed.path or '/', parsed.query, ''))
    return any(normalized.startswith(prefix) for prefix in exclusions)


def issue_exclusions(body):
    """Read active Exclude: lines, ignoring even multiline HTML comments."""
    body = re.sub(r'<!--.*?-->', '', body, flags=re.DOTALL)
    return normalize_exclusions(re.findall(r'^\s*Exclude:[ \t]*(\S+)[ \t]*$',
                                          body, flags=re.MULTILINE | re.IGNORECASE))


class ExcludeUrlsMiddleware:
    """Reject excluded Scrapy requests, including redirect destinations."""
    def process_request(self, request, spider):
        from scrapy.exceptions import IgnoreRequest
        if is_excluded(request.url, getattr(spider, 'exclude_urls', ())):
            raise IgnoreRequest('URL excluded by scan request')


class ExcludingRedirectHandler(HTTPRedirectHandler):
    """Prevent urllib fallback downloads from following excluded redirects."""
    def __init__(self, exclusions):
        self.exclusions = exclusions
        super().__init__()

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if is_excluded(newurl, self.exclusions):
            raise URLError('Redirect URL excluded by scan request')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_with_exclusions(request, timeout, exclusions):
    """Open a fallback request only when its URL and redirects are allowed."""
    if is_excluded(request.full_url, exclusions):
        raise URLError('URL excluded by scan request')
    return build_opener(ExcludingRedirectHandler(exclusions)).open(request, timeout=timeout)


if __name__ == '__main__':
    print(json.dumps(issue_exclusions(os.environ.get('ISSUE_BODY', ''))))
