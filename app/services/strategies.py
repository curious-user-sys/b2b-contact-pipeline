from abc import ABC, abstractmethod
import json
import re
from typing import Any
from urllib.parse import urlparse

from parsel import Selector

from app.schemas import ExtractedContactPointDTO, ExtractedPersonDTO, PageDocument
from app.services.document_parsers import extract_main_text_lines, parse_json_ld_blocks
from app.services.normalizers import (
    canonical_host,
    classify_page_type,
    extract_whatsapp_number,
    normalize_email,
    normalize_phone,
)
from app.services.person_rules import (  # noqa: F401
    ACADEMIC_PREFIX_RE,
    BLOCKED_NAME_TOKENS,
    EXECUTIVE_TITLE_RE,
    IMPRESSUM_ROLE_LABEL_RE,
    IMPRESSUM_STANDALONE_ROLE_RE,
    NAME_PARTICLES,
    NAME_WORD_RE,
    PAREN_ROLE_SUFFIX_RE,
    REGION_OR_ROLE_TAIL_RE,
    ROLE_NAME_SPLIT_RE,
    THIRD_PARTY_ORG_SUFFIX_RE,
    is_executive_title_line as _is_executive_title_line,
    is_third_party_testimonial_title as _is_third_party_testimonial_title,
    is_valid_person_name as _is_valid_person_name,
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
DEOBFUSCATE_AT_RE = re.compile(r"\s*(?:\[at\]|\(at\))\s*", re.IGNORECASE)
COMMON_SECOND_LEVEL_TLDS = {
    "com.tr", "org.tr", "net.tr", "gov.tr", "co.uk", "org.uk", "com.au", "com.br",
}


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


def _deobfuscate_emails(raw: str) -> str:
    cleaned = (
        raw.replace("\\u003e", ">")
        .replace("\\u003c", "<")
        .replace("\\u0022", '"')
        .replace("\\u002f", "/")
        .replace("\\u0040", "@")
        .replace("&#64;", "@")
        .replace("\\n", " ")
        .replace("\\r", " ")
        .replace("\\t", " ")
    )
    return DEOBFUSCATE_AT_RE.sub("@", cleaned)


def _get_json_ld_blocks(doc: PageDocument) -> tuple[Any, ...]:
    if doc.json_ld_blocks:
        return doc.json_ld_blocks
    if not doc.html:
        return ()
    return parse_json_ld_blocks(Selector(text=doc.html))


def _get_main_lines(doc: PageDocument) -> tuple[str, ...]:
    if doc.main_text_lines:
        return doc.main_text_lines
    if not doc.html:
        return ()
    return extract_main_text_lines(Selector(text=doc.html))


class ExtractionStrategy(ABC):
    """İletişim noktası çıkarma stratejisi. supported_source_kinds=None ise tüm kaynak tiplerinde çalışır."""

    supported_source_kinds: frozenset[str] | None = None

    def supports(self, doc: PageDocument) -> bool:
        if self.supported_source_kinds is None:
            return True
        return doc.source_kind in self.supported_source_kinds

    @abstractmethod
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        raise NotImplementedError


class PersonExtractionStrategy(ABC):
    """Kişi/karar verici çıkarma stratejisi. supported_source_kinds=None ise tüm kaynak tiplerinde çalışır."""

    supported_source_kinds: frozenset[str] | None = None

    def supports(self, doc: PageDocument) -> bool:
        if self.supported_source_kinds is None:
            return True
        return doc.source_kind in self.supported_source_kinds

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
        results: list[ExtractedContactPointDTO] = []
        for href in doc.links:
            hl = href.lower()
            if ("wa.me/" in hl or "whatsapp.com" in hl or hl.startswith("whatsapp://")) and (
                norm := extract_whatsapp_number(href, doc.country_code)
            ):
                results.append(
                    ExtractedContactPointDTO("whatsapp", href, norm, "whatsapp_link", 0.97)
                )
        return results


class JsonLdContactStrategy(ExtractionStrategy):
    """Schema.org JSON-LD bloklarından (Organization, ContactPoint, Person) email ve telephone çıkarır."""

    supported_source_kinds = frozenset({"html"})

    @staticmethod
    def _collect_strings(val: Any) -> list[str]:
        if isinstance(val, str) and val.strip():
            return [val.strip()]
        if isinstance(val, list):
            return [v.strip() for v in val if isinstance(v, str) and v.strip()]
        return []

    def _walk(
        self, node: Any, country_code: str | None, results: list[ExtractedContactPointDTO]
    ) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk(item, country_code, results)
            return
        if not isinstance(node, dict):
            return

        for raw_email in self._collect_strings(node.get("email")):
            if norm := normalize_email(_deobfuscate_emails(raw_email)):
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
        found: list[ExtractedContactPointDTO] = []
        for parsed in _get_json_ld_blocks(doc):
            self._walk(parsed, doc.country_code, found)
        return found


class TextEmailRegexStrategy(ExtractionStrategy):
    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        cleaned_text = _deobfuscate_emails(doc.visible_text)
        return [
            ExtractedContactPointDTO("email", m, norm, "regex_text", 0.90)
            for m in EMAIL_REGEX.findall(cleaned_text)
            if (norm := normalize_email(m))
        ]


class SameDomainHtmlEmailStrategy(ExtractionStrategy):
    """Ham HTML/script/attribute içinde gömülü, yalnızca sitenin kendi domainine ait e-postaları yakalar."""

    supported_source_kinds = frozenset({"html"})

    def extract(self, doc: PageDocument) -> list[ExtractedContactPointDTO]:
        if not doc.html or not doc.url:
            return []
        host = canonical_host(urlparse(doc.url).netloc).split(":")[0]
        results: list[ExtractedContactPointDTO] = []
        for m in EMAIL_REGEX.findall(_deobfuscate_emails(doc.html)):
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

    supported_source_kinds = frozenset({"html"})

    def _walk(self, node: Any, people: list[ExtractedPersonDTO]) -> None:
        if isinstance(node, list):
            for item in node:
                self._walk(item, people)
            return
        if not isinstance(node, dict):
            return

        node_type = node.get("@type")
        is_person = node_type == "Person" or (
            isinstance(node_type, list) and "Person" in node_type
        )
        if is_person:
            raw_name = str(node.get("name", "")).strip()
            parts = raw_name.split()
            if 2 <= len(parts) <= 6 and len(raw_name) <= 80:
                job_title = node.get("jobTitle")
                if isinstance(job_title, list):
                    job_title = job_title[0] if job_title else None
                same_as = node.get("sameAs")
                profile_url = node.get("url") or (
                    same_as[0] if isinstance(same_as, list) and same_as else same_as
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
        found: list[ExtractedPersonDTO] = []
        for parsed in _get_json_ld_blocks(doc):
            self._walk(parsed, found)
        return found


class HtmlDecisionMakerStrategy(PersonExtractionStrategy):
    """Impressum yasal temsilci satırları ve etiket-bağımsız ana gövde komşu satır eşleşmesiyle karar verici çıkarır."""

    supported_source_kinds = frozenset({"html"})

    def _parse_role_and_names(
        self, role: str, names_blob: str, method: str, confidence: float
    ) -> list[ExtractedPersonDTO]:
        people: list[ExtractedPersonDTO] = []
        candidates = ROLE_NAME_SPLIT_RE.split(names_blob)
        for cand in candidates:
            cand = cand.strip(" .")
            effective_role = role
            paren_match = PAREN_ROLE_SUFFIX_RE.match(cand)
            if paren_match:
                cand = paren_match.group(1).strip()
                effective_role = f"{role} - {paren_match.group(2).strip()}"
            if _is_valid_person_name(cand):
                people.append(
                    ExtractedPersonDTO(
                        full_name=cand,
                        normalized_name=" ".join(cand.lower().split()),
                        job_title=effective_role[:90],
                        profile_url=None,
                        extraction_method=method,
                        raw_value=f"{effective_role}: {cand}"[:500],
                        confidence=confidence,
                    )
                )
        return people

    def _extract_from_impressum_lines(
        self, lines: tuple[str, ...], host: str = ""
    ) -> tuple[list[ExtractedPersonDTO], set[int]]:
        people: list[ExtractedPersonDTO] = []
        consumed: set[int] = set()
        for idx, line in enumerate(lines):
            match = IMPRESSUM_ROLE_LABEL_RE.match(line)
            if match:
                matched = self._parse_role_and_names(
                    match.group(1).strip(), match.group(2).strip(), "html_impressum", 0.88
                )
                if matched:
                    people.extend(matched)
                    consumed.add(idx)
            elif IMPRESSUM_STANDALONE_ROLE_RE.match(line) and idx + 1 < len(lines):
                next_has_own_title = (idx + 2 < len(lines)) and _is_executive_title_line(
                    lines[idx + 2], host
                )
                if not next_has_own_title:
                    matched = self._parse_role_and_names(
                        line.rstrip(":").strip(), lines[idx + 1], "html_impressum", 0.88
                    )
                    if matched:
                        people.extend(matched)
                        consumed.update((idx, idx + 1))
        return people, consumed

    def _extract_from_adjacent_lines(
        self,
        lines: tuple[str, ...],
        host: str = "",
        consumed_indices: set[int] | None = None,
    ) -> list[ExtractedPersonDTO]:
        """Kartlar arası çapraz eşleşmeyi önleyerek (i += 2 + lookahead) komşu Unvan <-> İsim satırlarını eşler."""
        people: list[ExtractedPersonDTO] = []
        consumed = consumed_indices or set()
        i = 0
        n = len(lines)
        while i < n - 1:
            if i in consumed or (i + 1) in consumed:
                i += 1
                continue

            curr, nxt = lines[i], lines[i + 1]

            # 1. Öncelik: Üstte İsim, altta Unvan (kart listelerinde standart düzen)
            if _is_valid_person_name(curr) and _is_executive_title_line(nxt, host):
                people.append(
                    ExtractedPersonDTO(
                        full_name=curr,
                        normalized_name=" ".join(curr.lower().split()),
                        job_title=nxt.rstrip(":")[:90],
                        profile_url=None,
                        extraction_method="html_adjacent_role",
                        raw_value=f"{curr} - {nxt}"[:500],
                        confidence=0.84,
                    )
                )
                i += 2
                continue

            # 2. Üstte Unvan, altta İsim (ör. Impressum: "CEO" -> "Dr. Jaroslaw Kutylowski")
            # Sonraki satırın (i+2) kendisi bir unvansa, curr yalnızca bölüm başlığıdır (ör. "Vorstand") -> atla.
            next_has_own_title = (i + 2 < n) and _is_executive_title_line(lines[i + 2], host)
            if (
                not next_has_own_title
                and _is_executive_title_line(curr, host)
                and not _is_valid_person_name(curr)
            ):
                matched = self._parse_role_and_names(
                    curr.rstrip(":"), nxt, "html_adjacent_role", 0.84
                )
                if matched:
                    people.extend(matched)
                    i += 2
                    continue

            i += 1
        return people

    def extract(self, doc: PageDocument) -> list[ExtractedPersonDTO]:
        if not doc.html and not doc.main_text_lines:
            return []
        page_type = classify_page_type(doc.url)
        text_lower = doc.visible_text.lower()
        is_relevant_page = page_type in {"team", "about", "impressum", "contact"} or any(
            k in text_lower for k in ("impressum", "geschäftsführer", "vorstandsmitglieder")
        )
        if not is_relevant_page:
            return []

        lines = _get_main_lines(doc)
        if not lines:
            return []

        host = canonical_host(urlparse(doc.url).netloc) if doc.url else ""
        impressum_people, consumed_indices = self._extract_from_impressum_lines(lines, host=host)
        adjacent_people = self._extract_from_adjacent_lines(
            lines, host=host, consumed_indices=consumed_indices
        )
        return [*impressum_people, *adjacent_people]