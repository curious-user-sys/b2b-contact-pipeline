from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlparse

from parsel import Selector

from app.services.url_utils import canonical_host, extract_lang_prefix

THIRD_PARTY_REDIRECT_HOSTS = frozenset(
    {
        "linkedin.com", "facebook.com", "instagram.com", "twitter.com", "x.com",
        "youtube.com", "google.com", "apple.com", "microsoft.com",
    }
)

@dataclass(frozen=True)
class CrawlLimits:
    max_pages_per_company: int = 15
    max_js_pages_per_company: int = 5
    max_pdfs_per_company: int = 3
    max_pdfs_per_category: int = 1
    third_party_redirect_hosts: frozenset[str] = THIRD_PARTY_REDIRECT_HOSTS

class CrawlStateTracker:
    """Tarama oturumu boyunca ziyaret edilen URL, host izinleri, dil ve sayfa kotalarını yönetir."""

    def __init__(self, limits: CrawlLimits | None = None) -> None:
        self.limits = limits or CrawlLimits()
        self.visited_urls: set[str] = set()
        self.js_rendered_urls: set[str] = set()
        self.company_page_counts: dict[int, int] = defaultdict(int)
        self.company_js_counts: dict[int, int] = defaultdict(int)
        self.company_allowed_hosts: dict[int, set[str]] = defaultdict(set)
        self.company_preferred_langs: dict[int, str | None] = {}
        self.company_domains: dict[int, str] = {}
        self.active_job_ids: list[int] = []
        self.tracked_company_ids: list[int] = []
        self.seen_pdf_urls: set[str] = set()
        self.company_pdf_counts: dict[int, int] = defaultdict(int)
        self.company_skipped_pdfs: dict[int, list[str]] = defaultdict(list)
        self.company_pdf_category_counts: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
        
    @staticmethod
    def normalize_url_key(url: str) -> str:
        return url.rstrip("/")

    def track_job(self, company_id: int, job_id: int | None, target_url: str) -> str:
        if job_id:
            self.active_job_ids.append(job_id)
        if company_id not in self.tracked_company_ids:
            self.tracked_company_ids.append(company_id)
        target_host = canonical_host(urlparse(target_url).netloc)
        self.company_domains[company_id] = target_host
        self.register_company_host(company_id, target_url)
        return target_host

    def domain_for(self, company_id: int | None, fallback_url: str) -> str:
        if company_id is not None and company_id in self.company_domains:
            return self.company_domains[company_id]
        return canonical_host(urlparse(fallback_url).netloc)

    def mark_visited(self, url: str) -> bool:
        key = self.normalize_url_key(url)
        if key in self.visited_urls:
            return False
        self.visited_urls.add(key)
        return True

    def is_visited(self, url: str) -> bool:
        return self.normalize_url_key(url) in self.visited_urls

    def can_crawl_page(self, company_id: int) -> bool:
        return self.company_page_counts[company_id] < self.limits.max_pages_per_company

    def record_page_crawl(self, company_id: int) -> int:
        self.company_page_counts[company_id] += 1
        return self.company_page_counts[company_id]

    def can_use_js(self, company_id: int, url: str) -> bool:
        key = self.normalize_url_key(url)
        return (
            key not in self.js_rendered_urls
            and self.company_js_counts[company_id] < self.limits.max_js_pages_per_company
        )

    def record_js_render(self, company_id: int, url: str) -> int:
        self.js_rendered_urls.add(self.normalize_url_key(url))
        self.company_js_counts[company_id] += 1
        return self.company_js_counts[company_id]

    def register_company_host(self, company_id: int, url: str, html: str = "") -> None:
        host = canonical_host(urlparse(url).netloc)
        if host and host.split(":")[0] not in self.limits.third_party_redirect_hosts:
            self.company_allowed_hosts[company_id].add(host)

        if not self.company_preferred_langs.get(company_id):
            lang = extract_lang_prefix(url)
            if lang:
                self.company_preferred_langs[company_id] = lang

        if not html:
            return

        sel = Selector(text=html)
        canonical_href = sel.css('link[rel="canonical"]::attr(href)').get() or sel.css(
            'meta[property="og:url"]::attr(content)'
        ).get()
        if not canonical_href:
            return

        can_parsed = urlparse(urljoin(url, canonical_href.strip()))
        can_host = canonical_host(can_parsed.netloc)
        if can_host and can_host.split(":")[0] not in self.limits.third_party_redirect_hosts:
            self.company_allowed_hosts[company_id].add(can_host)
            if not self.company_preferred_langs.get(company_id):
                can_lang = extract_lang_prefix(canonical_href)
                if can_lang:
                    self.company_preferred_langs[company_id] = can_lang

    def is_host_allowed(self, company_id: int, candidate_host: str) -> bool:
        allowed = self.company_allowed_hosts[company_id]
        if candidate_host in allowed:
            return True
        cand_no_port = candidate_host.split(":")[0]
        cand_label = cand_no_port.split(".")[0]
        for ah in allowed:
            ah_no_port = ah.split(":")[0]
            if cand_no_port == ah_no_port or cand_no_port.endswith(f".{ah_no_port}"):
                return True
            if len(cand_label) >= 4 and ah_no_port.split(".")[0] == cand_label:
                return True
        return False

    def is_pdf_seen(self, url: str) -> bool:
        return self.normalize_url_key(url) in self.seen_pdf_urls

    def mark_pdf_seen(self, url: str) -> bool:
        key = self.normalize_url_key(url)
        if key in self.seen_pdf_urls:
            return False
        self.seen_pdf_urls.add(key)
        return True

    def can_crawl_pdf(self, company_id: int, category: str | None = None) -> bool:
        if self.company_pdf_counts[company_id] >= self.limits.max_pdfs_per_company:
            return False
        if category is not None and self.limits.max_pdfs_per_category > 0:
            if self.company_pdf_category_counts[company_id][category] >= self.limits.max_pdfs_per_category:
                return False
        return True

    def record_pdf_crawl(self, company_id: int, category: str | None = None) -> int:
        self.company_pdf_counts[company_id] += 1
        if category is not None:
            self.company_pdf_category_counts[company_id][category] += 1
        return self.company_pdf_counts[company_id]

    def record_skipped_pdf(self, company_id: int, url: str) -> int:
        self.company_skipped_pdfs[company_id].append(url)
        return len(self.company_skipped_pdfs[company_id])