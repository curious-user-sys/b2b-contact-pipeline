from app.schemas import (
    ExtractedContactPointDTO,
    ExtractedPersonDTO,
    ExtractedProductDTO,
    PageDocument,
    PageExtractionResultDTO,
    RawDocument,
)
from app.services.document_parsers import (
    DocumentParserRegistry,
    HtmlDocumentParser,
    PlainTextDocumentParser,
)
from app.services.pdf_parser import PdfDocumentParser
from app.services.pdf_strategies import (
    PdfDecisionMakerStrategy,
    PdfProductCatalogStrategy,
    ProductExtractionStrategy,
)
from app.services.strategies import (
    ExtractionStrategy,
    HtmlDecisionMakerStrategy,
    JsonLdContactStrategy,
    JsonLdPersonStrategy,
    MailtoLinkStrategy,
    PersonExtractionStrategy,
    SameDomainHtmlEmailStrategy,
    TelLinkStrategy,
    TextEmailRegexStrategy,
    TextPhoneRegexStrategy,
    TextWhatsAppRegexStrategy,
    WhatsAppLinkStrategy,
)


def default_parser_registry() -> DocumentParserRegistry:
    return DocumentParserRegistry(
        parsers=[
            HtmlDocumentParser(),
            PdfDocumentParser(),
            PlainTextDocumentParser(),
        ]
    )


def default_strategies() -> list[ExtractionStrategy]:
    return [
        MailtoLinkStrategy(),
        TelLinkStrategy(),
        WhatsAppLinkStrategy(),
        JsonLdContactStrategy(),
        TextEmailRegexStrategy(),
        TextWhatsAppRegexStrategy(),
        TextPhoneRegexStrategy(),
        SameDomainHtmlEmailStrategy(),
    ]


def default_person_strategies() -> list[PersonExtractionStrategy]:
    return [
        JsonLdPersonStrategy(),
        HtmlDecisionMakerStrategy(),
        PdfDecisionMakerStrategy(),
    ]


def default_product_strategies() -> list[ProductExtractionStrategy]:
    return [PdfProductCatalogStrategy()]


class ContactExtractorService:
    """DocumentParserRegistry + Strategy zincirini orkestre eden çıkarım servisi."""

    def __init__(
        self,
        strategies: list[ExtractionStrategy] | None = None,
        person_strategies: list[PersonExtractionStrategy] | None = None,
        product_strategies: list[ProductExtractionStrategy] | None = None,
        parser_registry: DocumentParserRegistry | None = None,
    ) -> None:
        self.strategies = list(strategies) if strategies is not None else default_strategies()
        self.person_strategies = (
            list(person_strategies)
            if person_strategies is not None
            else default_person_strategies()
        )
        self.product_strategies = (
            list(product_strategies)
            if product_strategies is not None
            else default_product_strategies()
        )
        self.parser_registry = parser_registry or default_parser_registry()

    def supports_content_type(self, content_type: str, url: str = "") -> bool:
        return self.parser_registry.supports(content_type, url)

    def build_document(
        self,
        url: str,
        country_code: str | None = None,
        html: str | None = None,
        text: str | None = None,
        content_type: str = "text/html",
        raw_bytes: bytes | None = None,
    ) -> PageDocument:
        effective_ct = content_type
        if html is None and text is not None and content_type == "text/html":
            effective_ct = "text/plain"
        raw = RawDocument(
            url=url,
            country_code=country_code,
            content_type=effective_ct,
            html=html,
            text=text,
            raw_bytes=raw_bytes,
        )
        return self.parser_registry.parse(raw)

    def extract_from_document(self, doc: PageDocument) -> PageExtractionResultDTO:
        points: list[ExtractedContactPointDTO] = []
        seen_points: set[tuple[str, str]] = set()
        for strategy in self.strategies:
            if not strategy.supports(doc):
                continue
            for item in strategy.extract(doc):
                key = (item.point_type, item.normalized_value)
                if key not in seen_points:
                    seen_points.add(key)
                    points.append(item)

        people: list[ExtractedPersonDTO] = []
        seen_people: set[tuple[str, str | None]] = set()
        for p_strategy in self.person_strategies:
            if not p_strategy.supports(doc):
                continue
            for person in p_strategy.extract(doc):
                p_key = (person.normalized_name, (person.job_title or "").lower() or None)
                if p_key not in seen_people:
                    seen_people.add(p_key)
                    people.append(person)

        products: list[ExtractedProductDTO] = []
        seen_products: set[str] = set()
        for prod_strategy in self.product_strategies:
            if not prod_strategy.supports(doc):
                continue
            for prod in prod_strategy.extract(doc):
                if prod.normalized_name not in seen_products:
                    seen_products.add(prod.normalized_name)
                    products.append(prod)

        warnings = list(doc.metadata.get("warnings") or [])
        return PageExtractionResultDTO(
            contact_points=points,
            people=people,
            products=products,
            warnings=warnings,
        )

    def extract_document(self, raw: RawDocument) -> PageExtractionResultDTO:
        doc = self.parser_registry.parse(raw)
        return self.extract_from_document(doc)

    def extract_all(
        self,
        url: str,
        country_code: str | None = None,
        html: str | None = None,
        text: str | None = None,
        content_type: str = "text/html",
        raw_bytes: bytes | None = None,
    ) -> PageExtractionResultDTO:
        doc = self.build_document(
            url=url,
            country_code=country_code,
            html=html,
            text=text,
            content_type=content_type,
            raw_bytes=raw_bytes,
        )
        return self.extract_from_document(doc)

    def extract(
        self,
        url: str,
        country_code: str | None = None,
        html: str | None = None,
        text: str | None = None,
    ) -> list[ExtractedContactPointDTO]:
        return self.extract_all(
            url=url, country_code=country_code, html=html, text=text
        ).contact_points