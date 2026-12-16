import json
from pathlib import Path

from app.crawlers.crawl_logger import CrawlTelemetryLogger
from app.crawlers.crawl_state import CrawlLimits, CrawlStateTracker
from app.exports.product_jsonl import ProductJsonlSink
from app.schemas import RawDocument
from app.services.document_parsers import DocumentParserRegistry
from app.services.extractor_service import ContactExtractorService
from app.services.link_discovery import LinkDiscoveryService
from app.services.pdf_parser import (
    PdfDocumentParser,
    PdfEngine,
    PdfParseConfig,
    PdfParseOutput,
    compress_page_numbers,
    select_priority_pages,
)


class _FakePdfEngine(PdfEngine):
    name = "fake_docling"

    def parse(self, *, filename, raw_bytes=None, file_path=None, config=None) -> PdfParseOutput:
        md = """
# Acme Industrial GmbH — Annual Report 2026

## Board of Directors
Geschäftsführer: Dr. Lukas Meyer und Clara Klein (Finanzen)

| Name | Position |
| --- | --- |
| Markus Weber | Chief Executive Officer |
| Anna Schmidt | Chief Technology Officer |

## Product Portfolio
- **AX-400 Hydraulic Valve** - High pressure industrial valve
- **BX-900 Servo Pump**: Compact variable displacement pump

## Contact
E-Mail: sales@acme-industrial.de
Tel: +49 30 9876543
WhatsApp: +49 170 1234567
"""
        tables = (
            [
                ["Product", "SKU", "Category", "Description"],
                ["HydroMax 500", "HM-500", "Pumps", "Heavy-duty axial pump"],
                ["ThermoGuard Pro", "TG-210", "Sensors", "Digital temperature sensor"],
            ],
        )
        return PdfParseOutput(
            markdown=md,
            lines=tuple(l.strip() for l in md.splitlines() if l.strip()),
            tables=tables,
            page_count=12,
            parsed_pages=tuple(range(1, 13)),
            partial_parse=False,
            engine_name=self.name,
            warnings=(),
        )


def test_500_page_pdf_selects_head_tail_and_signal_pages_instead_of_dropping():
    cfg = PdfParseConfig(max_auto_pages=20, head_pages=5, tail_pages=3, chunk_pages=10)
    selected, is_partial = select_priority_pages(
        total_pages=500,
        signal_pages=[42, 43, 180, 320, 499],
        config=cfg,
    )
    assert is_partial is True
    assert len(selected) <= 20
    # İlk 5, son 3 ve orta sinyalli sayfalar mutlaka korunmalı
    assert {1, 2, 3, 4, 5, 42, 43, 180, 320, 498, 499, 500}.issubset(set(selected))

    ranges = compress_page_numbers(selected, chunk_size=10)
    assert (1, 5) in ranges
    assert (42, 43) in ranges
    assert (498, 500) in ranges


def test_pdf_full_extraction_contacts_people_and_products():
    registry = DocumentParserRegistry(parsers=[PdfDocumentParser(engine=_FakePdfEngine())])
    service = ContactExtractorService(parser_registry=registry)

    raw = RawDocument(
        url="https://acme-industrial.de/downloads/annual-report-2026.pdf",
        country_code="DE",
        content_type="application/pdf",
        raw_bytes=b"%PDF-1.4 fake",
    )
    result = service.extract_document(raw)

    contacts = {(cp.point_type, cp.normalized_value) for cp in result.contact_points}
    assert ("email", "sales@acme-industrial.de") in contacts
    assert ("phone", "+49309876543") in contacts
    assert ("whatsapp", "+491701234567") in contacts

    people = {(p.full_name, p.job_title) for p in result.people}
    assert ("Dr. Lukas Meyer", "Geschäftsführer") in people
    assert ("Clara Klein", "Geschäftsführer - Finanzen") in people
    assert ("Markus Weber", "Chief Executive Officer") in people
    assert ("Anna Schmidt", "Chief Technology Officer") in people

    products = {p.name: p for p in result.products}
    assert "HydroMax 500" in products
    assert products["HydroMax 500"].sku_code == "HM-500"
    assert "ThermoGuard Pro" in products
    assert "AX-400 Hydraulic Valve" in products
    assert "BX-900 Servo Pump" in products


def test_pdf_link_discovery_scores_catalogs_and_blocks_privacy_pdfs():
    html = """
    <html><body>
      <a href="/files/privacy-policy-kvkk.pdf">KVKK Aydınlatma Metni</a>
      <a href="/files/product-catalog-2026.pdf">2026 Product Catalog</a>
      <a href="/files/random-sheet.pdf">Datasheet</a>
    </body></html>
    """
    discovery = LinkDiscoveryService()
    candidates = discovery.discover_pdf_links(
        base_url="https://acme.de/",
        html=html,
        preferred_lang=None,
        country_code="DE",
        is_host_allowed=lambda h: h == "acme.de",
        is_seen=lambda u: False,
    )
    urls = [c.url for c in candidates]
    assert urls[0] == "https://acme.de/files/product-catalog-2026.pdf"
    assert "https://acme.de/files/privacy-policy-kvkk.pdf" not in urls


def test_pdf_quota_warning_logs_skipped_pdfs_for_manual_review(tmp_path: Path):
    state = CrawlStateTracker(limits=CrawlLimits(max_pdfs_per_company=2))
    telemetry = CrawlTelemetryLogger(log_dir=tmp_path)
    telemetry.register_company("WORKER-1", 1, 10, "acme.de", "https://acme.de", "auto")

    urls = [f"https://acme.de/catalog-{i}.pdf" for i in range(5)]
    processed = 0
    for url in urls:
        if state.can_crawl_pdf(1):
            state.record_pdf_crawl(1)
            processed += 1
        else:
            state.record_skipped_pdf(1, url)
            telemetry.log_pdf_skipped(
                worker_id="WORKER-1",
                company_id=1,
                domain="acme.de",
                url=url,
                reason="max_pdfs_per_company_exceeded",
                score=80,
                limit=2,
            )

    assert processed == 2
    assert len(state.company_skipped_pdfs[1]) == 3

    skipped_lines = (tmp_path / "skipped_pdfs.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(skipped_lines) == 3
    first_entry = json.loads(skipped_lines[0])
    assert first_entry["url"] == "https://acme.de/catalog-2.pdf"
    assert first_entry["reason"] == "max_pdfs_per_company_exceeded"


def test_product_jsonl_sink_writes_valid_jsonl(tmp_path: Path):
    sink = ProductJsonlSink(tmp_path / "b2b_products.jsonl")
    sink.write(
        company_id=7,
        domain="acme.de",
        source_url="https://acme.de/catalog.pdf",
        name="HydroMax 500",
        normalized_name="hydromax 500",
        category="Pumps",
        sku_code="HM-500",
    )
    lines = (tmp_path / "b2b_products.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    row = json.loads(lines[0])
    assert row["name"] == "HydroMax 500"
    assert row["sku_code"] == "HM-500"