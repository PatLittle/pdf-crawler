"""Exclusions are inactive in comments and block requests across crawl paths."""
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError
from urllib.request import Request

import pytest
import yaml
from scrapy.http import HtmlResponse, Request as ScrapyRequest

sys.path.insert(0, str(Path(__file__).parent.parent / 'scripts'))
from crawl_exclusions import (issue_exclusions, normalize_exclusions, is_excluded,
                              open_with_exclusions, ExcludeUrlsMiddleware)
from crawl import fetch_sitemap_pdfs, fetch_duckduckgo_pdfs, fetch_google_pdfs, run_scrapy
from pdf_spider import PdfA11ySpider

ROOT = Path(__file__).parent.parent


def test_issue_comments_and_repeated_prefixes():
    body = '''<!-- Exclude: https://example.com/commented/ -->
<!--
Exclude: https://example.com/commented-multiline/
-->
Exclude: https://EXAMPLE.com/private/
exclude: https://example.com/file.pdf
Exclude: https://example.com/private/
'''
    assert issue_exclusions(body) == ['https://example.com/private/', 'https://example.com/file.pdf']
    assert issue_exclusions((ROOT / '.github/ISSUE_TEMPLATE/scan.md').read_text()) == []


@pytest.mark.parametrize('prefix', ['not-a-url', 'file:///tmp/file', 'https://user:pass@example.com/'])
def test_invalid_prefix(prefix):
    with pytest.raises(ValueError):
        normalize_exclusions([prefix])


@pytest.mark.parametrize('url,expected', [
    ('https://EXAMPLE.com/private/file.pdf?version=2', True),
    ('https://example.com/private/', True),
    ('https://example.com/private-notes', False),
    ('https://example.com/Private/file.pdf', False),
    ('https://example.com.evil/private/file.pdf', False),
    ('https://other.example/private/file.pdf', False),
])
def test_literal_prefix_matching(url, expected):
    assert is_excluded(url, normalize_exclusions(['https://example.com/private/'])) is expected


def test_discovery_skips_pages_pdfs_and_external_links(tmp_path):
    spider = PdfA11ySpider(url='https://example.com', output_dir=str(tmp_path),
                          exclude_urls=json.dumps(['https://example.com/private/',
                                                  'https://cdn.example/']))
    req = ScrapyRequest('https://example.com')
    response = HtmlResponse(req.url, request=req, encoding='utf-8', body=b'''
      <a href="/private/page">Skip page</a><a href="/private/file.pdf">Skip PDF</a>
      <a href="https://cdn.example/file.pdf">Skip external PDF</a>
      <a href="/public.pdf">PDF</a><a href="/public/">Page</a>''')
    assert [r.url for r in spider.parse(response)] == ['https://example.com/public.pdf',
                                                      'https://example.com/public/']


@pytest.mark.parametrize('fetcher,collector', [
    (fetch_sitemap_pdfs, '_collect_sitemap_pdf_urls'),
    (fetch_duckduckgo_pdfs, '_collect_duckduckgo_pdf_urls'),
    (fetch_google_pdfs, '_collect_google_pdf_urls'),
])
def test_fallback_excludes_before_limits(tmp_path, fetcher, collector):
    urls = ['https://example.com/private/file.pdf', 'https://example.com/public.pdf']
    exclusions = ['https://example.com/private/']
    with patch('crawl.' + collector, return_value=urls), \
         patch('crawl.open_with_exclusions') as opener:
        opener.return_value.__enter__.return_value.read.return_value = b'%PDF-1.4 data'
        assert fetcher('https://example.com', str(tmp_path), 1, exclude_urls=exclusions) == 1
        assert opener.call_args.args[0].full_url == urls[1]
        assert opener.call_args.args[2] == exclusions


def test_scrapy_argument_preserves_multiple_exclusions(tmp_path):
    exclusions = ['https://example.com/private/', 'https://example.com/file.pdf?a=1&b=2']
    with patch('crawl.subprocess.run') as run:
        run_scrapy('https://example.com', str(tmp_path), 60, 'scripts/pdf_spider.py',
                   exclude_urls=exclusions)
    command = run.call_args.args[0]
    assert 'exclude_urls=' + json.dumps(exclusions) in command


def test_workflow_executes_issue_parser_and_passes_exclusion_arguments(tmp_path):
    workflow = yaml.safe_load((ROOT / '.github/workflows/crawl.yml').read_text())
    steps = workflow['jobs']['crawl']['steps']
    resolve = next(step['run'] for step in steps if step.get('id') == 'params')
    snippet = resolve[resolve.index('          EXCLUSIONS_JSON='):] if '          EXCLUSIONS_JSON=' in resolve else resolve[resolve.index('EXCLUSIONS_JSON='):]
    snippet = snippet[:snippet.index('\n\n')]
    output = tmp_path / 'outputs'
    env = {**os.environ, 'ISSUE_BODY': '<!-- Exclude: https://example.com/off/ -->\nExclude: https://example.com/private/',
           'GITHUB_OUTPUT': str(output)}
    subprocess.run(['bash', '-e', '-c', snippet], cwd=ROOT, env=env, check=True)
    exclusions = output.read_text().strip().split('=', 1)[1]
    assert json.loads(exclusions) == ['https://example.com/private/']
    run_step = next(step for step in steps if step.get('name') == 'Run PDF crawler')
    script = run_step['run'].split('NOTES_ARGS=()')[0]
    script += '\nprintf "%s\\n" "${EXCLUDE_ARGS[@]}"'
    result = subprocess.run(['bash', '-e', '-c', script], cwd=ROOT,
                            env={**os.environ, 'EXCLUDE_URLS_JSON': exclusions},
                            text=True, capture_output=True, check=True)
    assert result.stdout.splitlines() == ['--exclude-url', 'https://example.com/private/']


@pytest.fixture
def local_site():
    visited = []
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            visited.append(self.path)
            if self.path == '/redirect':
                self.send_response(302)
                self.send_header('Location', '/private/redirected.pdf')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/pdf' if self.path.endswith('.pdf') else 'text/html')
            self.end_headers()
            self.wfile.write(b'%PDF-1.4 data' if self.path.endswith('.pdf') else
                             b'<a href="/private/page">Skip</a><a href="/private/file.pdf">Skip</a>'
                             b'<a href="/public.pdf">PDF</a><a href="/redirect">Redirect</a>')
        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', visited
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_live_scrapy_blocks_excluded_links_and_redirect_targets(tmp_path, local_site):
    base, visited = local_site
    result = subprocess.run([sys.executable, '-m', 'scrapy', 'runspider', 'scripts/pdf_spider.py',
                             '-a', 'url=' + base, '-a', 'output_dir=' + str(tmp_path),
                             '-a', 'exclude_urls=' + json.dumps([base + '/private/']),
                             '-s', 'DOWNLOAD_DELAY=0', '-s', 'RETRY_ENABLED=False',
                             '--loglevel', 'ERROR'], cwd=ROOT, timeout=20,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert '/public.pdf' in visited
    assert '/redirect' in visited
    assert not any(path.startswith('/private/') for path in visited)
    assert len(list(tmp_path.rglob('public.pdf'))) == 1


def test_live_fallback_redirect_is_blocked_before_fetch(local_site):
    base, visited = local_site
    with pytest.raises(URLError, match='excluded'):
        open_with_exclusions(Request(base + '/redirect'), 5, [base + '/private/'])
    assert visited == ['/redirect']
