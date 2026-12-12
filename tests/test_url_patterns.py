"""Download template matching and cross-domain redirect regression tests."""
import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from scrapy.http import HtmlResponse, Request, Response
from scrapy.downloadermiddlewares.redirect import RedirectMiddleware
from scrapy.crawler import Crawler

sys.path.insert(0, str(Path(__file__).parent.parent / 'scripts'))
from url_patterns import compile_pdf_url_pattern, matches_pdf_url
from pdf_spider import PdfA11ySpider
from crawl import fetch_sitemap_pdfs, fetch_duckduckgo_pdfs, fetch_google_pdfs, run_scrapy

PATTERN = 'https://open.canada.ca/data/dataset/{uuid}/resource/{uuid}/download/{file}.pdf'
SOURCE = ('https://open.canada.ca/data/dataset/e6406c06-67e2-4e5f-b9a9-963791de3185/'
          'resource/a61c63b1-2b97-40af-88ee-36f97246f85d/download/e2-356-1999e.pdf')
STORAGE = ('https://opencanada.blob.core.windows.net/opengovprod/resources/'
           'a61c63b1-2b97-40af-88ee-36f97246f85d/e2-356-1999e.pdf?sig=test&se=expired')

@pytest.mark.parametrize('url,expected', [
    (SOURCE, True), (SOURCE.upper(), True), (SOURCE + '?download=1#page=2', True),
    (STORAGE, False), (SOURCE.replace('e6406c06', 'invalid'), False),
    (SOURCE.replace('/download/', '/other/'), False),
    (SOURCE.replace('e2-356-1999e.pdf', 'nested/file.pdf'), False),
    (SOURCE.replace('e2-356-1999e.pdf', '.pdf'), False),
    (SOURCE.replace('.pdf', '.docx'), False),
    (SOURCE.replace('open.canada.ca', 'open.canada.ca.evil.example'), False),
])
def test_template_matching(url, expected):
    assert matches_pdf_url(url, compile_pdf_url_pattern(PATTERN)) is expected

@pytest.mark.parametrize('pattern', ['not-a-url', 'https://example.com/{unknown}.pdf',
                                    PATTERN + '?sig=abc'])
def test_invalid_template(pattern):
    with pytest.raises(ValueError):
        compile_pdf_url_pattern(pattern)


def test_empty_template_preserves_unfiltered_downloads():
    assert matches_pdf_url(STORAGE, compile_pdf_url_pattern(''))


def test_discovery_and_storage_redirect_keep_stable_url(tmp_path):
    spider = PdfA11ySpider(url='https://open.canada.ca', output_dir=str(tmp_path),
                          pdf_url_pattern=PATTERN)
    page_url = 'https://open.canada.ca/data/en/dataset/example'
    html = (f'<a href="{SOURCE}">Annual report</a>'
            '<a href="/unrelated.pdf">Other PDF</a>'
            '<a href="/data/en/dataset/next">Next dataset</a>').encode()
    page = HtmlResponse(page_url, body=html, encoding='utf-8', request=Request(page_url))
    requests = list(spider.parse(page))
    assert [r.url for r in requests] == [SOURCE, 'https://open.canada.ca/data/en/dataset/next']
    download = requests[0]
    crawler = Crawler(PdfA11ySpider)
    crawler.spider = spider
    middleware = RedirectMiddleware.from_crawler(crawler)
    redirect = Response(SOURCE, status=302, headers={'Location': STORAGE}, request=download)
    storage_request = middleware.process_response(download, redirect)
    assert storage_request.url == STORAGE
    assert storage_request.callback == spider.save_pdf
    pdf = b'%PDF-1.4 test bytes'
    result = Response(STORAGE, body=pdf, request=storage_request)
    storage_request.callback(result, **storage_request.cb_kwargs)
    spider.closed('finished')
    folder = tmp_path / 'open.canada.ca'
    assert (folder / 'e2-356-1999e.pdf').read_bytes() == pdf
    assert json.loads((folder / '_url_map.json').read_text()) == {'e2-356-1999e.pdf': SOURCE}
    assert json.loads((folder / '_referer_map.json').read_text()) == {'e2-356-1999e.pdf': page_url}
    assert json.loads((folder / '_anchor_map.json').read_text()) == {'e2-356-1999e.pdf': 'Annual report'}


@pytest.mark.parametrize('fetcher,collector', [
    (fetch_sitemap_pdfs, '_collect_sitemap_pdf_urls'),
    (fetch_duckduckgo_pdfs, '_collect_duckduckgo_pdf_urls'),
    (fetch_google_pdfs, '_collect_google_pdf_urls'),
])
def test_fallback_filters_before_limit_and_downloads_source(tmp_path, fetcher, collector):
    with patch('crawl.' + collector, return_value=['https://open.canada.ca/other.pdf', SOURCE]), \
         patch('crawl.urlopen') as opener:
        opener.return_value.__enter__.return_value.read.return_value = b'%PDF-1.4 data'
        count = fetcher('https://open.canada.ca', str(tmp_path), max_pdfs=1,
                        pdf_url_pattern=PATTERN)
        assert count == 1
        assert opener.call_args.args[0].full_url == SOURCE
    mapping = json.loads((tmp_path / 'open.canada.ca' / '_url_map.json').read_text())
    assert list(mapping.values()) == [SOURCE]


def test_run_scrapy_passes_template_as_single_argument(tmp_path):
    with patch('crawl.subprocess.run') as run:
        run_scrapy('https://open.canada.ca', str(tmp_path), 60, 'scripts/pdf_spider.py',
                   pdf_url_pattern=PATTERN)
    assert 'pdf_url_pattern=' + PATTERN in run.call_args.args[0]
