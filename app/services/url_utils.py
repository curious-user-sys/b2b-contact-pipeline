import re
from urllib.parse import urlparse

IGNORED_LINK_EXTENSIONS = (
    ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico",
    ".zip", ".rar", ".tar", ".gz", ".mp4", ".mp3", ".avi", ".mov",
    ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".css", ".js", ".xml", ".json",
)

PRIORITY_KEYWORDS_REGEX = re.compile(
    r"(?:^|/|\-)(?:contact|kontakt|iletisim|adres|telefon|impressum|imprint|publisher|kunye|about|ueber-uns|hakkimizda|team|management|leadership|yonetim|ekibimiz)(?:$|/|\-|\.)",
    re.IGNORECASE,
)

NOISE_PATH_SEGMENTS = {
    "blog", "news", "press", "media", "medya", "haberler", "haber", "duyurular",
    "careers", "career", "jobs", "kariyer", "industries", "sektorler",
    "products", "product", "urunler", "solutions", "solution", "cozumler",
    "services", "hizmetler", "inovasyon", "innovation", "events", "webinars",
    "customer-stories", "case-studies", "testimonials", "partners", "partner",
    "privacy", "datenschutz", "cookie", "cookies", "terms", "cerez", "kvkk",
    "login", "signin", "signup", "register", "search", "tag", "tags", "category",
    "docs", "documentation", "support", "help", "faq", "pricing", "download", "downloads",
}

KNOWN_LANG_CODES = {
    "tr", "de", "en", "fr", "es", "it", "pt", "nl", "pl", "ru", "uk", "ar",
    "zh", "ja", "ko", "cs", "sv", "no", "da", "fi", "el", "he", "hi", "id",
    "vi", "th", "ro", "hu", "bg", "sk", "hr", "sr", "sl", "et", "lv", "lt",
}

COUNTRY_DEFAULT_LANG = {
    "TR": "tr", "DE": "de", "AT": "de", "CH": "de", "FR": "fr", "ES": "es",
    "IT": "it", "NL": "nl", "PL": "pl", "BR": "pt", "PT": "pt", "RU": "ru",
    "JP": "ja", "KR": "ko", "CN": "zh",
}

ANCHOR_IMPRESSUM_RE = re.compile(
    r"\b(?:impressum|imprint|publisher|künye|kunye|legal\s+notice|rechtliche\s+hinweise|mentions\s+légales|aviso\s+legal)\b",
    re.IGNORECASE,
)

ANCHOR_CONTACT_RE = re.compile(
    r"\b(?:contact(?:\s+us)?|kontakt|iletişim|iletisim|adres(?:ler)?|telefon(?:lar)?|bize\s+ulaşın|offices|locations|get\s+in\s+touch)\b",
    re.IGNORECASE,
)

ANCHOR_TEAM_RE = re.compile(
    r"\b(?:team|management|leadership|executives?|board(?:\s+of\s+directors)?|founders?|directors?|"
    r"yönetim(?:\s+kurulu)?|üst\s+yönetim|ekibimiz|ekip|geschäftsführung|vorstand)\b",
    re.IGNORECASE,
)

ANCHOR_ABOUT_RE = re.compile(
    r"\b(?:about(?:\s+us)?|über\s+uns|hakkımızda|hakkimizda|kurumsal|company|unternehmen)\b",
    re.IGNORECASE,
)

ANCHOR_CATALOG_RE = re.compile(
    r"\b(?:catalogs?|catalogues?|katalog(?:lar)?|e-?katalog|brochures?|broşür(?:ler)?|"
    r"annual\s+reports?|faaliyet\s+rapor(?:u|ları)?|geschäftsbericht(?:e)?|"
    r"investor\s+relations|yatırımcı\s+ilişkileri|downloads?|doküman(?:lar)?|döküman(?:lar)?|"
    r"publications?|yayınlar|kütüphane|library)\b",
    re.IGNORECASE,
)

PDF_NOISE_RE = re.compile(
    r"(?:privacy|datenschutz|kvkk|cookie|cerez|terms|conditions|agb|gdpr|policy|politika|"
    r"certificate|sertifika|iso[-_ ]?\d+|safety[-_ ]?data|msds|sds|invoice|fatura|form|basvuru)",
    re.IGNORECASE,
)

PDF_HIGH_VALUE_RE = re.compile(
    r"(?:catalog|katalog|brochure|brosur|broşür|annual[-_ ]?report|faaliyet[-_ ]?raporu|"
    r"geschäftsbericht|geschaeftsbericht|company[-_ ]?profile|şirket[-_ ]?profili|"
    r"kurumsal|product[-_ ]?(?:list|range|guide|catalog)|ürün[-_ ]?(?:kataloğu|listesi)|"
    r"impressum|imprint|management|vorstand|yönetim|executive|overview|presentation|tanıtım)",
    re.IGNORECASE,
)

def canonical_host(netloc: str) -> str:
    return netloc.lower().removeprefix("www.")


def extract_lang_prefix(url: str) -> str | None:
    path = urlparse(url).path.strip("/")
    if not path:
        return None
    first = path.split("/", 1)[0].lower()
    if first in KNOWN_LANG_CODES:
        return first
    if "-" in first:
        base, region = first.split("-", 1)
        if base in KNOWN_LANG_CODES and len(region) == 2:
            return base
    return None


def allowed_languages_for_job(
    preferred_lang: str | None, country_code: str | None
) -> set[str]:
    if preferred_lang:
        return {preferred_lang.lower()}
    langs = {"en"}
    if country_code:
        mapped = COUNTRY_DEFAULT_LANG.get(country_code.upper())
        if mapped:
            langs.add(mapped)
    return langs


def classify_page_type(url: str) -> str:
    path = urlparse(url).path.lower().strip("/")
    if not path:
        return "homepage"
    if any(kw in path for kw in ("impressum", "imprint", "publisher", "kunye")):
        return "impressum"
    if any(
        kw in path
        for kw in ("team", "management", "leadership", "yonetim", "ekibimiz", "executive", "board", "kurulu")
    ):
        return "team"
    if any(kw in path for kw in ("contact", "kontakt", "iletisim", "adres", "telefon", "offices")):
        return "contact"
    if any(kw in path for kw in ("about", "ueber-uns", "hakkimizda")):
        return "about"
    if any(
        kw in path
        for kw in (
            "katalog", "catalog", "brochure", "brosur", "faaliyet-rapor",
            "annual-report", "geschaeftsbericht", "yatirimci", "investor",
            "dokuman", "download", "publication", "yayinlar",
        )
    ):
        return "catalog"
    return "other"

def is_priority_url(url: str) -> bool:
    return bool(PRIORITY_KEYWORDS_REGEX.search(urlparse(url).path.lower()))


def score_candidate_link(
    url: str,
    anchor_text: str = "",
    in_footer: bool = False,
    in_nav: bool = False,
    allowed_langs: set[str] | None = None,
    ignored_extensions: tuple[str, ...] = IGNORED_LINK_EXTENSIONS,
) -> int:
    """URL, görünen anchor metni, DOM konumu ve dil önekine göre genel öncelik skoru üretir."""
    parsed = urlparse(url)
    path_lower = parsed.path.lower()
    if not path_lower or path_lower == "/":
        return 0
    if path_lower.endswith(ignored_extensions):
        return 0

    segments = [seg for seg in path_lower.strip("/").split("/") if seg]
    if any(seg in NOISE_PATH_SEGMENTS for seg in segments):
        return 0

    link_lang = extract_lang_prefix(url)
    if link_lang and allowed_langs and link_lang not in allowed_langs:
        return 0

    anchor_clean = " ".join(anchor_text.split()).strip()
    if len(anchor_clean) > 80:
        anchor_clean = ""

    score = 0
    # 1. Anchor metni puanlaması (URL yolundan bağımsız)
    if anchor_clean:
        if ANCHOR_IMPRESSUM_RE.search(anchor_clean):
            score = max(score, 75)
        if ANCHOR_CONTACT_RE.search(anchor_clean):
            score = max(score, 70)
        if ANCHOR_TEAM_RE.search(anchor_clean):
            score = max(score, 65)
        if ANCHOR_ABOUT_RE.search(anchor_clean):
            score = max(score, 35)
        if ANCHOR_CATALOG_RE.search(anchor_clean):
            score = max(score, 45)

    # 2. URL yolu puanlaması
    page_type = classify_page_type(url)
    if page_type == "impressum":
        score = max(score, 70)
    elif page_type == "contact":
        score = max(score, 60)
    elif page_type == "team":
        score = max(score, 55)
    elif page_type == "about":
        score = max(score, 30)
    elif page_type == "catalog":
        score = max(score, 40)

    if score <= 0:
        return 0

    # 3. DOM konumu bonusu ve derinlik cezası
    if in_footer:
        score += 25
    elif in_nav:
        score += 15

    if len(segments) > 3:
        score -= 15

    return max(score, 1)

def score_pdf_link(
    url: str,
    anchor_text: str = "",
    in_footer: bool = False,
    in_nav: bool = False,
    allowed_langs: set[str] | None = None,
) -> int:
    """Katalog, broşür ve faaliyet raporu PDF linklerini puanlar; KVKK/politika PDF'lerini eler."""
    parsed = urlparse(url)
    path_lower = parsed.path.lower()
    if not path_lower.endswith(".pdf"):
        return 0

    link_lang = extract_lang_prefix(url)
    if link_lang and allowed_langs and link_lang not in allowed_langs:
        return 0

    combined = f"{path_lower} {' '.join(anchor_text.split()).lower()}"
    if PDF_NOISE_RE.search(combined):
        return 0

    score = 25  # Temel geçerli PDF taban puanı
    if PDF_HIGH_VALUE_RE.search(combined):
        score = 80
    if in_footer:
        score += 10
    elif in_nav:
        score += 10
    return score