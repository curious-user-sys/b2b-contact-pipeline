import re
from urllib.parse import parse_qs, unquote, urlparse

import phonenumbers

from app.services.url_utils import (  # noqa: F401 (geriye dönük uyumluluk)
    ANCHOR_ABOUT_RE,
    ANCHOR_CONTACT_RE,
    ANCHOR_IMPRESSUM_RE,
    ANCHOR_TEAM_RE,
    COUNTRY_DEFAULT_LANG,
    IGNORED_LINK_EXTENSIONS,
    KNOWN_LANG_CODES,
    NOISE_PATH_SEGMENTS,
    PRIORITY_KEYWORDS_REGEX,
    allowed_languages_for_job,
    canonical_host,
    classify_page_type,
    extract_lang_prefix,
    is_priority_url,
    score_candidate_link,
)

IGNORED_EMAIL_DOMAINS = {"example.com", "sentry.io", "wixpress.com", "w3.org", "schema.org"}
IGNORED_EMAIL_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")
EMAIL_UNICODE_PREFIX_RE = re.compile(r"^(?:u003e|u003c|u0022)+")


def normalize_email(raw_email: str) -> str | None:
    cleaned = unquote(raw_email).strip().lower()
    if cleaned.startswith("mailto:"):
        cleaned = cleaned[7:].split("?")[0].strip()
    cleaned = EMAIL_UNICODE_PREFIX_RE.sub("", cleaned)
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