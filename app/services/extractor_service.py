from parsel import Selector

from app.schemas import ExtractedContactPointDTO, ExtractedPersonDTO, PageDocument, PageExtractionResultDTO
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
    return [JsonLdPersonStrategy(), HtmlDecisionMakerStrategy()]


class ContactExtractorService:
    def __init__(
        self,
        strategies: list[ExtractionStrategy] | None = None,
        person_strategies: list[PersonExtractionStrategy] | None = None,
    ) -> None:
        self.strategies = strategies if strategies is not None else default_strategies()
        self.person_strategies = (
            person_strategies if person_strategies is not None else default_person_strategies()
        )

    def build_document(
        self, url: str, country_code: str | None = None, html: str | None = None, text: str | None = None
    ) -> PageDocument:
        links: list[str] = []
        visible_text = text or ""
        if html:
            selector = Selector(text=html)
            links = [h.strip() for h in selector.css("a::attr(href)").getall() if h.strip()]
            if not visible_text:
                visible_text = " ".join(
                    selector.xpath("//body//*[not(self::script or self::style)]/text()").getall()
                )
        return PageDocument(url=url, country_code=country_code, html=html, visible_text=visible_text, links=links)

    def extract_all(
        self, url: str, country_code: str | None = None, html: str | None = None, text: str | None = None
    ) -> PageExtractionResultDTO:
        doc = self.build_document(url=url, country_code=country_code, html=html, text=text)

        points: list[ExtractedContactPointDTO] = []
        seen_points: set[tuple[str, str]] = set()
        for strategy in self.strategies:
            for item in strategy.extract(doc):
                key = (item.point_type, item.normalized_value)
                if key not in seen_points:
                    seen_points.add(key)
                    points.append(item)

        people: list[ExtractedPersonDTO] = []
        seen_people: set[tuple[str, str | None]] = set()
        for p_strategy in self.person_strategies:
            for person in p_strategy.extract(doc):
                p_key = (person.normalized_name, (person.job_title or "").lower() or None)
                if p_key not in seen_people:
                    seen_people.add(p_key)
                    people.append(person)

        return PageExtractionResultDTO(contact_points=points, people=people)

    def extract(
        self, url: str, country_code: str | None = None, html: str | None = None, text: str | None = None
    ) -> list[ExtractedContactPointDTO]:
        return self.extract_all(url=url, country_code=country_code, html=html, text=text).contact_points
