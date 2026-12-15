import json
import re
from abc import ABC, abstractmethod
from urllib.parse import urlparse

from parsel import Selector

from app.schemas import ExtractedContactPointDTO, ExtractedPersonDTO, PageDocument
from app.services.normalizers import (
    canonical_host,
    classify_page_type,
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

ACADEMIC_PREFIX_RE = re.compile(
    r"^(?:Prof\.|Doç\.|Yrd\.|Dr\.|Av\.|Müh\.|Dipl\.-Ing\.|Dipl\.-Kfm\.|Mag\.)\s*",
    re.IGNORECASE,
)
NAME_PARTICLES = {"von", "van", "de", "der", "den", "del", "la", "le", "al", "el", "bin", "ibn"}
NAME_WORD_RE = re.compile(
    r"^(?:[A-ZÇĞİÖŞÜÄÖÜẞ][a-zçğıöşüäöüß'\-]+|[A-ZÇĞİÖŞÜÄÖÜẞ]{2,}(?:['\-][A-ZÇĞİÖŞÜÄÖÜẞ]{2,})?)$"
)
BLOCKED_NAME_TOKENS = {
    "gmbh", "ag", "se", "kg", "ohg", "ltd", "inc", "corp", "holding", "group", "gruppe",
    "kontakt", "contact", "impressum", "imprint", "datenschutz", "privacy", "cookie", "çerez",
    "amtsgericht", "registergericht", "handelsregister", "straße", "strasse", "platz",
    "weg", "allee", "bulvarı", "caddesi", "mahallesi", "ankara", "istanbul", "münchen",
    "berlin", "hamburg", "köln", "telefon", "telefonlar", "adres", "fax", "email", "e-mail",
    "vorsitzender", "aufsichtsrat", "geschäftsführer", "geschäftsführerin", "geschäftsführung",
    "vorstand", "vorstandsmitglieder", "director", "directors", "manager", "ceo", "cto", "cfo",
    "coo", "cmo", "cio", "ciso", "chief", "officer", "president", "vice", "founder", "head",
    "genel", "müdür", "müdürü", "yardımcısı", "kurul", "kurulu", "başkan", "başkanı", "vekili",
    "üyesi", "üst", "yönetim", "ekibimiz", "hakkımızda", "kurumsal", "iletişim", "savunma",
    "teknoloji", "sistemleri", "hizmetleri", "çözümler", "ürünler", "medya", "inovasyon",
    "kariyer", "bülten", "dergi", "politikalar", "ayarları", "about", "team", "leadership",
    "executive", "management", "company", "services", "products", "solutions", "legal",
    "notice", "publisher", "register", "deutschland", "türkiye", "turkey", "germany",
    "board", "partner", "global", "senior", "corporate", "financial", "technical", "operating",
    "marketing", "sales", "human", "resources", "strategy", "operations", "information",
    "security", "digital", "research", "development", "engineering", "more", "read", "view",
    "learn", "discover", "explore", "contact", "detay", "detaylar", "özgeçmiş", "bio", "cv",
}

IMPRESSUM_ROLE_LABEL_RE = re.compile(
    r"^(?:Vertretungsberechtigte[r]?\s+)?"
    r"(Geschäftsführer(?:in)?|Geschäftsführung|Vorstandsmitglieder|Vorstand(?:svorsitzender)?|"
    r"Inhaber(?:in)?|Managing\s+Director[s]?|Vertreten\s+durch)"
    r"\s*[:\-–]\s*(.+)$",
    re.IGNORECASE,
)

EXECUTIVE_TITLE_RE = re.compile(
    r"\b(?:"
    r"CEO|CTO|CFO|COO|CMO|CIO|CISO|CPO|CRO|"
    r"Chief\s+[A-Za-z]+\s+Officer|"
    r"(?:Co-)?Founder|Managing\s+Director|General\s+Manager|"
    r"(?:Vice\s+)?President|VP\s+of\s+[A-Za-z\s]+|"
    r"Head\s+of\s+[A-Za-z\s]+|Chairman|"
    r"Geschäftsführer(?:in)?|Geschäftsführung|Vorstandsmitglieder|Vorstand(?:svorsitzender)?|Aufsichtsratsvorsitzender|"
    r"(?:Mit)?Gründer(?:in)?|Prokurist(?:in)?|"
    r"Genel\s+Müdür(?:\s+Yardımcısı)?|Yönetim\s+Kurulu\s+(?:Başkanı|Başkan\s+Vekili|Üyesi)|"
    r"Kurucu(?:\s+Ortak)?|Direktör|İcra\s+Kurulu\s+(?:Başkanı|Üyesi)"
    r")\b",
    re.IGNORECASE,
)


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
    return re.sub(r"\s*(?:\[at\]|\(at\))\s*", "@", cleaned, flags=re.IGNORECASE)


def _is_valid_person_name(raw_name: str) -> bool:
    candidate = " ".join(raw_name.strip().split())
    if not (5 <= len(candidate) <= 65):
        return False
    if any(ch in candidate for ch in ("@", "/", ":", "|", "(", ")", "[", "]", "{", "}", ",", ";")):
        return False
    if any(ch.isdigit() for ch in candidate):
        return False

    stripped = candidate
    while True:
        updated = ACADEMIC_PREFIX_RE.sub("", stripped).strip()
        if updated == stripped:
            break
        stripped = updated

    words = stripped.split()
    if not (2 <= len(words) <= 4):
        return False

    for w in words:
        wl = w.lower()
        if wl in BLOCKED_NAME_TOKENS:
            return False
        if wl in NAME_PARTICLES:
            continue
        if not NAME_WORD_RE.match(w):
            return False
    return True


THIRD_PARTY_ORG_SUFFIX_RE = re.compile(r"^(.+?)(?:,\s*|\s+at\s+)([^,]{2,40})$", re.IGNORECASE)
REGION_OR_ROLE_TAIL_RE = re.compile(
    r"\b(?:global|emea|apac|americas|europe|dach|turkey|türkiye|germany|deutschland|international|group|board)\b",
    re.IGNORECASE,
)


def _is_third_party_testimonial_title(cleaned: str, host: str) -> bool:
    """'CEO, Klarna' veya 'Head of Localization, Alza' gibi müşteri referansı unvanlarını eler."""
    m = THIRD_PARTY_ORG_SUFFIX_RE.match(cleaned)
    if not m:
        return False
    head, tail = m.group(1).strip(), m.group(2).strip()
    if not EXECUTIVE_TITLE_RE.search(head):
        return False
    if EXECUTIVE_TITLE_RE.search(tail) or REGION_OR_ROLE_TAIL_RE.search(tail):
        return False
    brand = host.split(":")[0].split(".")[0].lower() if host else ""
    if brand and len(brand) >= 3 and brand in tail.lower():
        return False
    return len(tail.split()) <= 4


def _is_executive_title_line(raw_line: str, host: str = "") -> bool:
    cleaned = " ".join(raw_line.strip().split()).rstrip(":")
    if not (2 <= len(cleaned) <= 85):
        return False
    if "@" in cleaned or "http" in cleaned.lower():
        return False
    if cleaned.endswith((".", "?", "!")):
        return False
    if len(cleaned.split()) > 9:
        return False
    if not EXECUTIVE_TITLE_RE.search(cleaned):
        return False
    if _is_third_party_testimonial_title(cleaned, host):
        return False
    return True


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
        cleaned_text = _deobfuscate_emails(doc.visible_text)
        return [
            ExtractedContactPointDTO("email", m, norm, "regex_text", 0.90)
            for m in EMAIL_REGEX.findall(cleaned_text)
            if (norm := normalize_email(m))
        ]


class SameDomainHtmlEmailStrategy(ExtractionStrategy):
    """Ham HTML/script/attribute içinde gömülü, yalnızca sitenin kendi domainine ait e-postaları yakalar."""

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


class HtmlDecisionMakerStrategy(PersonExtractionStrategy):
    """Impressum yasal temsilci satırları ve etiket-bağımsız ana gövde komşu satır eşleşmesiyle karar verici çıkarır."""

    def _parse_role_and_names(
        self, role: str, names_blob: str, method: str, confidence: float
    ) -> list[ExtractedPersonDTO]:
        people: list[ExtractedPersonDTO] = []
        candidates = re.split(r"\s*(?:,|;|\bund\b|\band\b|&|\|)\s*", names_blob)
        for cand in candidates:
            cand = cand.strip(" .")
            effective_role = role
            paren_match = re.match(r"^(.+?)\s*\(([^()]{2,50})\)$", cand)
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

    def _extract_main_lines(self, selector: Selector) -> list[str]:
        root = selector.xpath("//main")
        scope = root[0] if root else selector.xpath("//body")
        if not scope:
            return []
        texts = scope.xpath(
            ".//text()[not(ancestor::script or ancestor::style or ancestor::noscript "
            "or ancestor::header or ancestor::nav or ancestor::footer)]"
        ).getall()
        return [" ".join(t.split()) for t in texts if t.strip()]

    def _extract_from_impressum_lines(self, lines: list[str]) -> list[ExtractedPersonDTO]:
        people: list[ExtractedPersonDTO] = []
        for idx, line in enumerate(lines):
            match = IMPRESSUM_ROLE_LABEL_RE.match(line)
            if match:
                people.extend(
                    self._parse_role_and_names(
                        match.group(1).strip(), match.group(2).strip(), "html_impressum", 0.88
                    )
                )
            elif (
                re.match(
                    r"^(?:Vertretungsberechtigte[r]?\s+)?(?:Geschäftsführer(?:in)?|Geschäftsführung|Vorstandsmitglieder|Vorstand|Vertreten\s+durch)\s*:?$",
                    line,
                    re.IGNORECASE,
                )
                and idx + 1 < len(lines)
            ):
                people.extend(
                    self._parse_role_and_names(
                        line.rstrip(":").strip(), lines[idx + 1], "html_impressum", 0.88
                    )
                )
        return people

    def _extract_from_adjacent_lines(self, lines: list[str], host: str = "") -> list[ExtractedPersonDTO]:
        """Kartlar arası çapraz eşleşmeyi önleyerek (i += 2 + lookahead) komşu Unvan <-> İsim satırlarını eşler."""
        people: list[ExtractedPersonDTO] = []
        i = 0
        n = len(lines)
        while i < n - 1:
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
                matched = self._parse_role_and_names(curr.rstrip(":"), nxt, "html_adjacent_role", 0.84)
                if matched:
                    people.extend(matched)
                    i += 2
                    continue

            i += 1
        return people

    def extract(self, doc: PageDocument) -> list[ExtractedPersonDTO]:
        if not doc.html:
            return []
        page_type = classify_page_type(doc.url)
        text_lower = doc.visible_text.lower()
        is_relevant_page = page_type in {"team", "about", "impressum", "contact"} or any(
            k in text_lower for k in ("impressum", "geschäftsführer", "vorstandsmitglieder")
        )
        if not is_relevant_page:
            return []

        selector = Selector(text=doc.html)
        lines = self._extract_main_lines(selector)
        if not lines:
            return []

        results: list[ExtractedPersonDTO] = []
        results.extend(self._extract_from_impressum_lines(lines))
        host = canonical_host(urlparse(doc.url).netloc) if doc.url else ""
        results.extend(self._extract_from_adjacent_lines(lines, host=host))
        return results
