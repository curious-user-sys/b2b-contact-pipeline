from abc import ABC, abstractmethod
import json
from typing import Any

from parsel import Selector

from app.schemas import PageDocument, RawDocument


def parse_json_ld_blocks(selector: Selector) -> tuple[Any, ...]:
    blocks: list[Any] = []
    for raw_json in selector.xpath('//script[@type="application/ld+json"]/text()').getall():
        try:
            blocks.append(json.loads(raw_json.strip()))
        except json.JSONDecodeError:
            continue
    return tuple(blocks)


def extract_main_text_lines(selector: Selector) -> tuple[str, ...]:
    root = selector.xpath("//main")
    scope = root[0] if root else selector.xpath("//body")
    if not scope:
        return ()
    texts = scope.xpath(
        ".//text()[not(ancestor::script or ancestor::style or ancestor::noscript "
        "or ancestor::header or ancestor::nav or ancestor::footer)]"
    ).getall()
    return tuple(" ".join(t.split()) for t in texts if t.strip())


class DocumentParser(ABC):
    """Ham içeriği (HTML, düz metin, ileride PDF vb.) ortak PageDocument yapısına çevirir."""

    source_kind: str = "generic"

    @abstractmethod
    def supports(self, content_type: str, url: str = "") -> bool:
        raise NotImplementedError

    @abstractmethod
    def parse(self, raw: RawDocument) -> PageDocument:
        raise NotImplementedError


class HtmlDocumentParser(DocumentParser):
    source_kind = "html"

    def supports(self, content_type: str, url: str = "") -> bool:
        ct = (content_type or "").lower()
        return not ct or "html" in ct or "xhtml" in ct

    def parse(self, raw: RawDocument) -> PageDocument:
        html = raw.html or ""
        visible_text = raw.text or ""
        links: list[str] = []
        json_ld_blocks: tuple[Any, ...] = ()
        main_text_lines: tuple[str, ...] = ()

        if html:
            selector = Selector(text=html)
            links = [h.strip() for h in selector.css("a::attr(href)").getall() if h.strip()]
            if not visible_text:
                visible_text = " ".join(
                    selector.xpath("//body//*[not(self::script or self::style)]/text()").getall()
                )
            json_ld_blocks = parse_json_ld_blocks(selector)
            main_text_lines = extract_main_text_lines(selector)

        return PageDocument(
            url=raw.url,
            country_code=raw.country_code,
            html=raw.html,
            visible_text=visible_text,
            links=links,
            content_type=raw.content_type or "text/html",
            source_kind=self.source_kind,
            raw_bytes=raw.raw_bytes,
            json_ld_blocks=json_ld_blocks,
            main_text_lines=main_text_lines,
            metadata=dict(raw.metadata),
        )


class PlainTextDocumentParser(DocumentParser):
    source_kind = "text"

    def supports(self, content_type: str, url: str = "") -> bool:
        return "text/plain" in (content_type or "").lower()

    def parse(self, raw: RawDocument) -> PageDocument:
        text_body = raw.text or ""
        if not text_body and raw.raw_bytes:
            text_body = raw.raw_bytes.decode("utf-8", errors="ignore")
        lines = tuple(" ".join(line.split()) for line in text_body.splitlines() if line.strip())
        return PageDocument(
            url=raw.url,
            country_code=raw.country_code,
            html=None,
            visible_text=text_body,
            links=[],
            content_type=raw.content_type or "text/plain",
            source_kind=self.source_kind,
            raw_bytes=raw.raw_bytes,
            main_text_lines=lines,
            metadata=dict(raw.metadata),
        )


class DocumentParserRegistry:
    """İçerik tipine göre uygun DocumentParser'ı çözen kayıt defteri (OCP)."""

    def __init__(self, parsers: list[DocumentParser] | None = None) -> None:
        self._parsers: list[DocumentParser] = (
            list(parsers)
            if parsers is not None
            else [HtmlDocumentParser(), PlainTextDocumentParser()]
        )

    def register(self, parser: DocumentParser, *, prepend: bool = False) -> None:
        if prepend:
            self._parsers.insert(0, parser)
        else:
            self._parsers.append(parser)

    def resolve(self, content_type: str, url: str = "") -> DocumentParser | None:
        for parser in self._parsers:
            if parser.supports(content_type, url):
                return parser
        return None

    def supports(self, content_type: str, url: str = "") -> bool:
        return self.resolve(content_type, url) is not None

    def parse(self, raw: RawDocument) -> PageDocument:
        parser = self.resolve(raw.content_type, raw.url)
        if parser is None:
            raise ValueError(f"Desteklenmeyen içerik tipi: {raw.content_type!r} ({raw.url})")
        return parser.parse(raw)