import json
from pathlib import Path
import re

from parsel import Selector

from app.schemas import PageExtractionResultDTO
from app.services.normalizers import canonical_host, classify_page_type

DEFAULT_JS_DOMAINS_PATH = Path(__file__).resolve().parents[2] / "config" / "js_domains.json"

VALID_CRAWL_MODES = {"auto", "scrapy", "crawl4ai"}
PRIORITY_PAGE_TYPES = {"homepage", "contact", "impressum", "team", "about"}

SPA_SHELL_PATTERNS = (
    re.compile(r'<div[^>]+id=["\'](?:root|app|__next|__nuxt)["\'][^>]*>\s*</div>', re.IGNORECASE),
    re.compile(r"__NEXT_DATA__|__NUXT__|ng-version=|data-reactroot", re.IGNORECASE),
    re.compile(
        r"<noscript[^>]*>.*?(?:enable\s+javascript|javascript\s+(?:is\s+required|must\s+be\s+enabled)|tarayıcınızda\s+javascript).*?</noscript>",
        re.IGNORECASE | re.DOTALL,
    ),
)


def load_js_domains(config_path: Path | None = None) -> set[str]:
    path = config_path or DEFAULT_JS_DOMAINS_PATH
    if not path.exists():
        return set()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    raw_domains = payload.get("domains", []) if isinstance(payload, dict) else payload
    return {
        canonical_host(str(d).strip())
        for d in raw_domains
        if isinstance(d, str) and d.strip()
    }


def resolve_crawl_mode(
    domain: str,
    requested_mode: str = "auto",
    js_domains: set[str] | None = None,
) -> str:
    mode = (requested_mode or "auto").strip().lower()
    if mode not in VALID_CRAWL_MODES:
        mode = "auto"
    if mode in ("scrapy", "crawl4ai"):
        return mode

    configured = js_domains if js_domains is not None else load_js_domains()
    host = canonical_host(domain)
    host_no_port = host.split(":")[0]
    if (
        host in configured
        or host_no_port in configured
        or any(host_no_port.endswith(f".{entry}") for entry in configured)
    ):
        return "crawl4ai"
    return "auto"


def needs_js_fallback(
    url: str,
    html: str,
    extraction_result: PageExtractionResultDTO,
    visible_text: str | None = None,
    link_count: int | None = None,
) -> tuple[bool, str]:
    if not html or not html.strip():
        return True, "empty_html"

    # Zaten iletişim noktası veya kişi çıkarıldıysa ağır tarayıcı açmaya gerek yok
    if extraction_result.contact_points or extraction_result.people:
        return False, "already_extracted"

    if visible_text is None or link_count is None:
        selector = Selector(text=html)
        if visible_text is None:
            visible_text = " ".join(
                selector.xpath("//body//*[not(self::script or self::style or self::noscript)]/text()").getall()
            )
        if link_count is None:
            link_count = len([h for h in selector.css("a::attr(href)").getall() if h.strip()])

    clean_text = " ".join(visible_text.split())
    has_script = "<script" in html.lower()

    if len(clean_text) < 400 and any(p.search(html) for p in SPA_SHELL_PATTERNS):
        return True, "spa_shell_detected"

    if len(clean_text) < 200 and len(html) >= 120 and has_script:
        return True, "short_visible_text_with_script"

    page_type = classify_page_type(url)
    if page_type in PRIORITY_PAGE_TYPES and link_count < 2 and has_script:
        return True, "priority_page_no_links_with_script"

    if page_type in {"contact", "impressum"} and has_script:
        return True, "contact_page_zero_extraction_with_script"

    return False, "ok"
