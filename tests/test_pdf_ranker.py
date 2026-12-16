import asyncio
from unittest.mock import patch

from app.crawlers.crawl_state import CrawlLimits, CrawlStateTracker
from app.services.link_discovery import PdfLinkCandidate
from app.services.pdf_ranker import (
    classify_pdf_category,
    extract_year_from_text,
    rank_pdf_candidates,
)


def test_ranker_prefers_newest_year_even_when_site_lists_oldest_first():
    candidates = [
        PdfLinkCandidate(url="https://acme.de/files/annual-report-2018.pdf", score=90),
        PdfLinkCandidate(url="https://acme.de/files/annual-report-2026.pdf", score=90),
        PdfLinkCandidate(url="https://acme.de/files/annual-report-2023.pdf", score=90),
    ]
    ranked = asyncio.run(
        rank_pdf_candidates(candidates, enable_remote_probe=False, current_year=2026)
    )
    assert [r.url for r in ranked] == [
        "https://acme.de/files/annual-report-2026.pdf",
        "https://acme.de/files/annual-report-2023.pdf",
        "https://acme.de/files/annual-report-2018.pdf",
    ]
    assert ranked[0].year == 2026 and ranked[0].date_source == "url_or_anchor"


def test_ranker_probes_metadata_only_for_dateless_pdfs():
    candidates = [
        PdfLinkCandidate(url="https://acme.de/files/catalog-old.pdf", score=80),
        PdfLinkCandidate(url="https://acme.de/files/catalog-new.pdf", score=80),
        PdfLinkCandidate(url="https://acme.de/files/report-2024.pdf", score=80),
    ]
    fake_probe_map = {
        "https://acme.de/files/catalog-old.pdf": (2019, "http_last_modified"),
        "https://acme.de/files/catalog-new.pdf": (2026, "pdf_trailer_metadata"),
    }
    probed_calls: list[str] = []

    def _fake_probe(url: str, **kwargs):
        probed_calls.append(url)
        return fake_probe_map[url]

    with patch("app.services.pdf_ranker.probe_pdf_year_sync", side_effect=_fake_probe):
        ranked = asyncio.run(rank_pdf_candidates(candidates, current_year=2026))

    # İsminde yıl olan report-2024.pdf için ağ isteği atılmamalı
    assert "https://acme.de/files/report-2024.pdf" not in probed_calls
    assert ranked[0].url == "https://acme.de/files/catalog-new.pdf"
    assert ranked[0].year == 2026
    assert ranked[0].date_source == "pdf_trailer_metadata"


def test_category_quota_reserves_second_slot_for_different_pdf_type():
    state = CrawlStateTracker(
        limits=CrawlLimits(max_pdfs_per_company=2, max_pdfs_per_category=1)
    )
    assert classify_pdf_category("https://acme.de/faaliyet-raporu-2025.pdf") == "annual_report"
    assert classify_pdf_category("https://acme.de/product-catalog.pdf") == "catalog"
    assert extract_year_from_text("2024-2025 Raporu", current_year=2026) == 2025

    assert state.can_crawl_pdf(1, category="annual_report") is True
    state.record_pdf_crawl(1, category="annual_report")

    # 2. faaliyet raporu reddedilmeli, ama katalog için 2. hak açık kalmalı
    assert state.can_crawl_pdf(1, category="annual_report") is False
    assert state.can_crawl_pdf(1, category="catalog") is True