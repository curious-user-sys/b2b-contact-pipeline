import pytest

from app.schemas import PageDocument, RawDocument
from app.services.document_parsers import (
    DocumentParser,
    DocumentParserRegistry,
    HtmlDocumentParser,
    PlainTextDocumentParser,
)
from app.services.extractor_service import ContactExtractorService
from app.services.strategies import (
    JsonLdContactStrategy,
    TextEmailRegexStrategy,
    TextPhoneRegexStrategy,
)


class _FakeBinaryParser(DocumentParser):
    """Yeni bir doküman tipi (OCP) eklendiğinde registry ve strateji yönlendirmesini doğrulayan sahte parser."""

    source_kind = "custom_binary"

    def supports(self, content_type: str, url: str = "") -> bool:
        return "application/x-custom-doc" in (content_type or "").lower()

    def parse(self, raw: RawDocument) -> PageDocument:
        decoded = (raw.raw_bytes or b"").decode("utf-8", errors="ignore")
        return PageDocument(
            url=raw.url,
            country_code=raw.country_code,
            html=None,
            visible_text=decoded,
            links=[],
            content_type=raw.content_type,
            source_kind=self.source_kind,
            raw_bytes=raw.raw_bytes,
            main_text_lines=tuple(decoded.splitlines()),
        )


def test_html_parser_extracts_links_text_jsonld_and_main_lines_in_single_pass():
    html = """
    <html>
      <head>
        <script type="application/ld+json">
          {"@type": "Organization", "email": "info@acme.de", "telephone": "+49 30 1234567"}
        </script>
        <script type="application/ld+json">{bozuk json</script>
      </head>
      <body>
        <header><a href="/contact">Contact</a></header>
        <main>
          <p>Geschäftsführer: Markus Weber</p>
          <a href="mailto:sales@acme.de">Mail</a>
        </main>
        <footer>Footer Metni</footer>
        <script>const hidden = "ignored";</script>
      </body>
    </html>
    """
    parser = HtmlDocumentParser()
    assert parser.supports("text/html; charset=utf-8")
    assert not parser.supports("application/octet-stream")

    doc = parser.parse(RawDocument(url="https://acme.de/impressum", country_code="DE", html=html))

    assert doc.source_kind == "html"
    assert "/contact" in doc.links
    assert "mailto:sales@acme.de" in doc.links
    assert len(doc.json_ld_blocks) == 1
    assert doc.json_ld_blocks[0]["email"] == "info@acme.de"
    assert "Geschäftsführer: Markus Weber" in doc.main_text_lines
    assert "Footer Metni" not in doc.main_text_lines
    assert "ignored" not in doc.visible_text


def test_plain_text_parser_decodes_raw_bytes():
    parser = PlainTextDocumentParser()
    assert parser.supports("text/plain; charset=utf-8")

    raw = RawDocument(
        url="https://acme.de/info.txt",
        country_code="DE",
        content_type="text/plain",
        raw_bytes=b"E-Mail: hello@acme.de\nTel: +49 30 9876543\n",
    )
    doc = parser.parse(raw)

    assert doc.source_kind == "text"
    assert doc.html is None
    assert "hello@acme.de" in doc.visible_text
    assert doc.main_text_lines == ("E-Mail: hello@acme.de", "Tel: +49 30 9876543")


def test_registry_rejects_unsupported_content_type():
    registry = DocumentParserRegistry()
    assert not registry.supports("application/octet-stream", "https://acme.de/file.bin")
    with pytest.raises(ValueError, match="Desteklenmeyen içerik tipi"):
        registry.parse(
            RawDocument(
                url="https://acme.de/file.bin",
                content_type="application/octet-stream",
                raw_bytes=b"\x00\x01",
            )
        )


def test_custom_parser_runs_generic_strategies_and_skips_html_only_strategies():
    registry = DocumentParserRegistry()
    registry.register(_FakeBinaryParser())

    service = ContactExtractorService(
        strategies=[JsonLdContactStrategy(), TextEmailRegexStrategy(), TextPhoneRegexStrategy()],
        person_strategies=[],
        parser_registry=registry,
    )

    assert service.supports_content_type("application/x-custom-doc")

    raw = RawDocument(
        url="https://acme.com.tr/brochure",
        country_code="TR",
        content_type="application/x-custom-doc",
        raw_bytes="İletişim: satis@acme.com.tr | Tel: 0532 111 22 33".encode("utf-8"),
    )
    result = service.extract_document(raw)

    values = {(cp.point_type, cp.normalized_value) for cp in result.contact_points}
    assert ("email", "satis@acme.com.tr") in values
    assert ("phone", "+905321112233") in values