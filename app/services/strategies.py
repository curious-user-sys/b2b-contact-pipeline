import json
import re
from abc import ABC, abstractmethod
from urllib.parse import urlparse

from parsel import Selector

from app.schemas import ExtractedContactPointDTO, ExtractedPersonDTO, PageDocument
from app.services.normalizers import (
    canonical_host,
    extract_whatsapp_number,
    normalize_email,
    normalize_phone,
)

EMAIL_REGEX = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
LABELED_WHATSAPP_REGEX = re.compile(
    r"(?:WhatsApp(?:\s+(?:Business|Hatt[ıi]|Destek|Sipariş|İletişim))?|WA)\s*[:.\-–\s]*(\+?[0-9][0-9\s().\-/]{6,22}[0-9])",
    re.IGNORECASE,
)
LABELED_PHONE_REGEX = re.compile(
    r"(?:Tel(?:efon)?|Phone|Fon|GSM|Mobil|Cep|Santral)\s*[:.\-–\s]*(\+?[0-9][0-9\s().\-/]{6,22}[0-9])",
    re.IGNORECASE,
)
COMMON_SECOND_LEVEL_TLDS = {"com.tr", "org.tr", "net.tr", "gov.tr", "co.uk", "org.uk", "com.au", "com.br"}


def _is_same_domain(email_domain: str, host: str) -> bool:
    if not host or not email_domain:
        return False
    if email_domain == host or email_domain.endswith(f".{host}"):
        return True
    if (
        host.count(".") >= 2
        and host.endswith(f".{email_domain}")
        and email_domain not in COMMON_SECOND_LEVEL_TLDS
    ):
        return True
    return False


class ExtractionStrategy(ABC):
    @abstractmethod
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        raise NotImplementedError


class PersonExtractionStrategy(ABC):
    @abstractmethod
    def extract(self, doc: PageDocument) -> list[ExtractedPersonDTO]:
        raise NotImplementedError


class MailtoLinkStrategy(ExtractionStrategy):
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        return [
            ExtractedContactPointDTO("email", href, norm, "mailto_link", 0.98)
            for href in doc.links
            if href.lower().startswith("mailto:") and (norm := normalize_email(href))
        ]


class TelLinkStrategy(ExtractionStrategy):
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        return [
            ExtractedContactPointDTO("phone", href, norm, "tel_link", 0.95)
            for href in doc.links
            if href.lower().startswith("tel:") and (norm := normalize_phone(href, doc.country_code))
        ]


class WhatsAppLinkStrategy(ExtractionStrategy):
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        results = []
        for href in doc.links:
            hl = href.lower()
            if ("wa.me/" in hl or "whatsapp.com" in hl or hl.startswith("whatsapp://")) and (
                norm := extract_whatsapp_number(href, doc.country_code)
            ):
                results.append(ExtractedContactPointDTO("whatsapp", href, norm, "whatsapp_link", 0.97))
        return results


class JsonLdContactStrategy(ExtractionStrategy):
    """Schema.org JSON-LD bloklarından (Organization, ContactPoint, Person) email ve telephone çıkarır."""

    def _collect_strings(self, val) -> list[str]:
        if isinstance(val, str) and val.strip():
            return [val.strip()]
        if isinstance(val, list):
            return [v.strip() for v in val if isinstance(v, str) and v.strip()]
        return []

    def _walk(self, node, country_code: str | None, results: list[ExtractedContactPointDTO]) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk(item, country_code, results)
            return
        if not isinstance(node, dict):
            return

        for raw_email in self._collect_strings(node.get("email")):
            if norm := normalize_email(raw_email):
                results.append(
                    ExtractedContactPointDTO("email", raw_email, norm, "json_ld_contact", 0.96)
                )

        for key in ("telephone", "phone"):
            for raw_phone in self._collect_strings(node.get(key)):
                if norm := normalize_phone(raw_phone, country_code):
                    results.append(
                        ExtractedContactPointDTO("phone", raw_phone, norm, "json_ld_contact", 0.95)
                    )

        for value in node.values():
            if isinstance(value, (dict, list)):
                self._walk(value, country_code, results)

    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        if not doc.html:
            return []
        selector = Selector(text=doc.html)
        found: list[ExtractedContactPointDTO] = []
        for raw_json in selector.xpath('//script[@type="application/ld+json"]/text()').getall():
            try:
                parsed = json.loads(raw_json.strip())
            except json.JSONDecodeError:
                continue
            self._walk(parsed, doc.country_code, found)
        return found


class TextEmailRegexStrategy(ExtractionStrategy):
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        return [
            ExtractedContactPointDTO("email", m, norm, "regex_text", 0.90)
            for m in EMAIL_REGEX.findall(doc.visible_text)
            if (norm := normalize_email(m))
        ]


class SameDomainHtmlEmailStrategy(ExtractionStrategy):
    """Ham HTML/script/attribute içinde gömülü, yalnızca sitenin kendi domainine ait e-postaları yakalar."""

    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        if not doc.html or not doc.url:
            return []
        host = canonical_host(urlparse(doc.url).netloc).split(":")[0]
        results: list[ExtractedContactPointDTO] = []
        for m in EMAIL_REGEX.findall(doc.html):
            norm = normalize_email(m)
            if not norm:
                continue
            email_domain = norm.split("@", 1)[1]
            if _is_same_domain(email_domain, host):
                results.append(
                    ExtractedContactPointDTO("email", m, norm, "html_same_domain_email", 0.85)
                )
        return results


class TextWhatsAppRegexStrategy(ExtractionStrategy):
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        return [
            ExtractedContactPointDTO("whatsapp", m.strip(), norm, "whatsapp_text", 0.92)
            for m in LABELED_WHATSAPP_REGEX.findall(doc.visible_text)
            if (norm := normalize_phone(m, doc.country_code))
        ]


class TextPhoneRegexStrategy(ExtractionStrategy):
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        return [
            ExtractedContactPointDTO("phone", m.strip(), norm, "regex_text", 0.88)
            for m in LABELED_PHONE_REGEX.findall(doc.visible_text)
            if (norm := normalize_phone(m, doc.country_code))
        ]


class JsonLdPersonStrategy(PersonExtractionStrategy):
    """Schema.org JSON-LD bloklarından yüksek güvenilirlikli kişi ve unvan çıkarır."""

    def _walk(self, node, people: list[ExtractedPersonDTO]) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk(item, people)
            return
        if not isinstance(node, dict):
            return

        node_type = node.get("@type")
        is_person = node_type == "Person" or (isinstance(node_type, list) and "Person" in node_type)
        if is_person:
            raw_name = str(node.get("name", "")).strip()
            parts = raw_name.split()
            if 2 <= len(parts) <= 6 and len(raw_name) <= 80:
                job_title = node.get("jobTitle")
                if isinstance(job_title, list):
                    job_title = job_title[0] if job_title else None
                profile_url = node.get("url") or (
                    node.get("sameAs")[0]
                    if isinstance(node.get("sameAs"), list) and node.get("sameAs")
                    else node.get("sameAs")
                )
                people.append(
                    ExtractedPersonDTO(
                        full_name=raw_name,
                        normalized_name=" ".join(raw_name.lower().split()),
                        job_title=str(job_title).strip() if job_title else None,
                        profile_url=str(profile_url).strip() if profile_url else None,
                        extraction_method="json_ld",
                        raw_value=json.dumps(node, ensure_ascii=False)[:500],
                        confidence=0.95,
                    )
                )

        for key in ("@graph", "founder", "founders", "employee", "employees", "member", "author"):
            if key in node:
                self._walk(node[key], people)

    def extract(self, doc: PageDocument) -> list[ExtractedPersonDTO]:
        if not doc.html:
            return []
        selector = Selector(text=doc.html)
        found: list[ExtractedPersonDTO] = []
        for raw_json in selector.xpath('//script[@type="application/ld+json"]/text()').getall():
            try:
                parsed = json.loads(raw_json.strip())
            except json.JSONDecodeError:
                continue
            self._walk(parsed, found)
        return found
