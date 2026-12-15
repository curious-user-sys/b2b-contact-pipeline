import re
from urllib.parse import parse_qs, unquote, urlparse

import phonenumbers

IGNORED_EMAIL_DOMAINS = {"example.com", "sentry.io", "wixpress.com", "w3.org", "schema.org"}
IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
PRIORITY_KEYWORDS_REGEX = re.compile(
    r"(?:^|/|\-)(?:contact|kontakt|iletisim|impressum|imprint|about|ueber-uns|hakkimizda|team|management|leadership|yonetim|ekibimiz)(?:$|/|\-|\.)",
    re.IGNORECASE,
)

#Ham e-posta, telefon -> E164 format
#URL yoluna bakarak sayfa türünü (/impressum, /contact, /team) belirler

def canonical_host(netloc: str) -> str:
    return netloc.lower().removeprefix("www.")


def classify_page_type(url: str) -> str:
    path = urlparse(url).path.lower().strip("/")
    if not path:
        return "homepage"
    if any(kw in path for kw in ("impressum", "imprint")):
        return "impressum"
    if any(kw in path for kw in ("team", "management", "leadership", "yonetim", "ekibimiz")):
        return "team"
    if any(kw in path for kw in ("contact", "kontakt", "iletisim")):
        return "contact"
    if any(kw in path for kw in ("about", "ueber-uns", "hakkimizda")):
        return "about"
    return "other"


def is_priority_url(url: str) -> bool:
    return bool(PRIORITY_KEYWORDS_REGEX.search(urlparse(url).path.lower()))


def normalize_email(raw_email: str) -> str | None:
    cleaned = unquote(raw_email).strip().lower()
    if cleaned.startswith("mailto:"):
        cleaned = cleaned[7:].split("?")[0].strip()
    if "@" not in cleaned or cleaned.endswith(IGNORED_EMAIL_EXTENSIONS):
        return None
    if cleaned.split("@", 1)[1] in IGNORED_EMAIL_DOMAINS:
        return None
    return cleaned


def normalize_phone(raw_phone: str, country_code: str | None) -> str | None:
    cleaned = unquote(raw_phone).strip()
    if cleaned.startswith("tel:"):
        cleaned = cleaned[4:].strip()
    region = country_code.upper() if country_code else None
    try:
        parsed = phonenumbers.parse(cleaned, region)
        if phonenumbers.is_valid_number(parsed):
            return phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    except phonenumbers.NumberParseException:
        return None
    return None


def extract_whatsapp_number(href: str, country_code: str | None) -> str | None:
    parsed = urlparse(unquote(href))
    scheme, host = parsed.scheme.lower(), parsed.netloc.lower()
    candidate = None
    if "wa.me" in host:
        candidate = parsed.path.strip("/").split("/")[0]
    elif "whatsapp.com" in host or scheme == "whatsapp":
        qs = parse_qs(parsed.query)
        if qs.get("phone"):
            candidate = qs["phone"][0]
    if not candidate:
        return None
    digits = re.sub(r"\D", "", candidate)
    if not digits:
        return None
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0") and len(digits) > 11:
        digits = digits[1:]
    return normalize_phone(f"+{digits}", country_code) or normalize_phone(digits, country_code)
