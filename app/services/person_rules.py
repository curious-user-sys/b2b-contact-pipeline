import re

ACADEMIC_PREFIX_RE = re.compile(
    r"^(?:Prof\.|Doç\.|Yrd\.|Dr\.|Av\.|Müh\.|Dipl\.-Ing\.|Dipl\.-Kfm\.|Mag\.)\s*",
    re.IGNORECASE,
)

NAME_PARTICLES = {"von", "van", "de", "der", "den", "del", "la", "le", "al", "el", "bin", "ibn"}

NAME_WORD_RE = re.compile(
    r"^(?:"
    r"(?:[A-ZÇĞİÖŞÜÄÖÜẞ]'[A-ZÇĞİÖŞÜÄÖÜẞ][a-zçğıöşüäöüß]+|[A-ZÇĞİÖŞÜÄÖÜẞ][a-zçğıöşüäöüß']+)"
    r"(?:['\-][A-ZÇĞİÖŞÜÄÖÜẞ]?[a-zçğıöşüäöüß']+)*"
    r"|"
    r"[A-ZÇĞİÖŞÜÄÖÜẞ]{2,}(?:['\-][A-ZÇĞİÖŞÜÄÖÜẞ]{2,})*"
    r")$"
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
    "değerli", "sayın", "paydaşlarımız", "hissedarlarımız", "müşterilerimiz",
    "mesajı", "mesaj", "raporu", "rapor", "dear", "stakeholders", "shareholders",
}

IMPRESSUM_ROLE_LABEL_RE = re.compile(
    r"^(?:Vertretungsberechtigte[r]?\s+)?"
    r"(Geschäftsführer(?:in)?|Geschäftsführung|Vorstandsmitglieder|Vorstand(?:svorsitzender)?|"
    r"Inhaber(?:in)?|Managing\s+Director[s]?|Vertreten\s+durch)"
    r"\s*[:\-–]\s*(.+)$",
    re.IGNORECASE,
)

IMPRESSUM_STANDALONE_ROLE_RE = re.compile(
    r"^(?:Vertretungsberechtigte[r]?\s+)?(?:Geschäftsführer(?:in)?|Geschäftsführung|Vorstandsmitglieder|Vorstand|Vertreten\s+durch)\s*:?$",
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

THIRD_PARTY_ORG_SUFFIX_RE = re.compile(r"^(.+?)(?:,\s*|\s+at\s+)([^,]{2,40})$", re.IGNORECASE)

REGION_OR_ROLE_TAIL_RE = re.compile(
    r"\b(?:global|emea|apac|americas|europe|dach|turkey|türkiye|germany|deutschland|international|group|board)\b",
    re.IGNORECASE,
)

ROLE_NAME_SPLIT_RE = re.compile(r"\s*(?:,|;|\bund\b|\band\b|&|\|)\s*")
PAREN_ROLE_SUFFIX_RE = re.compile(r"^(.+?)\s*\(([^()]{2,50})\)$")


def is_valid_person_name(raw_name: str) -> bool:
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

    for word in words:
        wl = word.lower()
        if wl in BLOCKED_NAME_TOKENS:
            return False
        if wl in NAME_PARTICLES:
            continue
        if not NAME_WORD_RE.match(word):
            return False
    return True


def is_third_party_testimonial_title(cleaned: str, host: str) -> bool:
    """'CEO, Klarna' veya 'Head of Localization, Alza' gibi müşteri referansı unvanlarını eler."""
    match = THIRD_PARTY_ORG_SUFFIX_RE.match(cleaned)
    if not match:
        return False
    head, tail = match.group(1).strip(), match.group(2).strip()
    if not EXECUTIVE_TITLE_RE.search(head):
        return False
    if EXECUTIVE_TITLE_RE.search(tail) or REGION_OR_ROLE_TAIL_RE.search(tail):
        return False
    brand = host.split(":")[0].split(".")[0].lower() if host else ""
    if brand and len(brand) >= 3 and brand in tail.lower():
        return False
    return len(tail.split()) <= 4



def is_executive_title_line(raw_line: str, host: str = "") -> bool:
    cleaned = " ".join(raw_line.strip().split()).rstrip(":")
    if not (2 <= len(cleaned) <= 85):
        return False
    if "@" in cleaned or "http" in cleaned.lower():
        return False
    if cleaned.endswith((".", "?", "!")):
        return False
    if len(cleaned.split()) > 9:
        return False
    if re.search(r"\b(?:mesaj[ıi]|message|letter|mektub[uı]|konuşmas[ıi])\b", cleaned, re.IGNORECASE):
        return False
    match = EXECUTIVE_TITLE_RE.search(cleaned)
    if not match:
        return False
    # Satırın başında başka bir kişinin adı varsa (ör. "İlker CENGİZ Yönetim Kurulu Başkanı")
    # bu satır üstteki satırın unvanı değildir.
    if match.start() >= 5:
        prefix = cleaned[: match.start()].strip(" -–:|,")
        if is_valid_person_name(prefix):
            return False
    if is_third_party_testimonial_title(cleaned, host):
        return False
    return True


def split_inline_name_and_title(raw_line: str, host: str = "") -> tuple[str, str] | None:
    """'İlker CENGİZ Yönetim Kurulu Başkanı' gibi tek satırda birleşen İsim + Unvanı ayırır."""
    cleaned = " ".join(raw_line.strip().split()).rstrip(":")
    match = EXECUTIVE_TITLE_RE.search(cleaned)
    if not match or match.start() < 5:
        return None
    prefix = cleaned[: match.start()].strip(" -–:|,")
    title_part = cleaned[match.start() :].strip()
    if is_valid_person_name(prefix) and is_executive_title_line(title_part, host):
        return prefix, title_part
    return None