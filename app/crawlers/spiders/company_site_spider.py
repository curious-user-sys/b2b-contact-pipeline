from collections import defaultdict, deque
from urllib.parse import urljoin, urlparse

from parsel import Selector
import scrapy

from app.crawlers.crawl4ai_fetcher import Crawl4AIFetcher
from app.crawlers.items import ContactPointScrapyItem, PersonScrapyItem
from app.schemas import CrawlJobDTO, PageExtractionResultDTO
from app.services.extractor_service import ContactExtractorService
from app.services.js_detector import load_js_domains, needs_js_fallback, resolve_crawl_mode
from app.services.normalizers import canonical_host, classify_page_type, is_priority_url
from app.services.pipeline_service import ContactPipelineService

DEFAULT_SEED_PATHS = ("/about", "/about-us", "/team", "/management", "/contact", "/contact-us", "/company/contact-us", "/company/about-us", "/kontakt", "/iletisim", "/impressum")
MAX_PAGES_PER_COMPANY = 15
DEFAULT_MAX_JS_PAGES_PER_COMPANY = 5


class CompanySiteSpider(scrapy.Spider):
    name = "company_site"
    custom_settings = {"DEPTH_LIMIT": 2}

    def __init__(
        self,
        url: str | None = None,
        company_name: str | None = None,
        country_code: str | None = None,
        job_ids: str | None = None,
        crawl_mode: str = "auto",
        max_js_pages: int | str = DEFAULT_MAX_JS_PAGES_PER_COMPANY,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.cli_url = url.strip() if url else None
        self.cli_company_name = company_name
        self.cli_country_code = country_code.upper()[:2] if country_code else None
        self.job_ids_arg = job_ids
        self.requested_crawl_mode = (crawl_mode or "auto").strip().lower()
        self.max_js_pages_per_company = max(1, int(max_js_pages))

        self.visited_urls: set[str] = set()
        self.js_rendered_urls: set[str] = set()
        self.company_page_counts: dict[int, int] = defaultdict(int)
        self.company_js_counts: dict[int, int] = defaultdict(int)
        self.active_job_ids: list[int] = []

        self.js_domains = load_js_domains()
        self.service = ContactPipelineService()
        self.extractor = ContactExtractorService()
        self.js_fetcher: Crawl4AIFetcher | None = None

    def _get_js_fetcher(self) -> Crawl4AIFetcher:
        if self.js_fetcher is None:
            self.js_fetcher = Crawl4AIFetcher(max_concurrency=2)
        return self.js_fetcher

    def _build_items(
        self,
        company_id: int,
        job_id: int,
        source_url: str,
        page_type: str,
        result: PageExtractionResultDTO,
    ) -> list[scrapy.Item]:
        items: list[scrapy.Item] = []
        for cp in result.contact_points:
            items.append(
                ContactPointScrapyItem(
                    company_id=company_id,
                    crawl_job_id=job_id,
                    source_url=source_url,
                    page_type=page_type,
                    point_type=cp.point_type,
                    raw_value=cp.raw_value,
                    normalized_value=cp.normalized_value,
                    extraction_method=cp.extraction_method,
                    confidence=cp.confidence,
                )
            )
        for person in result.people:
            items.append(
                PersonScrapyItem(
                    company_id=company_id,
                    crawl_job_id=job_id,
                    source_url=source_url,
                    page_type=page_type,
                    full_name=person.full_name,
                    normalized_name=person.normalized_name,
                    job_title=person.job_title,
                    department=person.department,
                    profile_url=person.profile_url,
                    extraction_method=person.extraction_method,
                    raw_value=person.raw_value,
                    confidence=person.confidence,
                )
            )
        return items

    def _discover_priority_links(
        self, base_url: str, html: str, target_canonical_host: str
    ) -> list[str]:
        if not html:
            return []
        selector = Selector(text=html)
        discovered: list[str] = []
        for href in selector.css("a::attr(href)").getall():
            next_url = urljoin(base_url, href.strip())
            parsed = urlparse(next_url)
            if (
                parsed.scheme in ("http", "https")
                and canonical_host(parsed.netloc) == target_canonical_host
            ):
                norm = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
                if norm not in self.visited_urls and is_priority_url(norm):
                    self.visited_urls.add(norm)
                    discovered.append(norm)
        return discovered

    async def _crawl_job_direct_crawl4ai(self, job: CrawlJobDTO):
        target_host = canonical_host(urlparse(job.target_url).netloc)
        queue: deque[str] = deque()
        root_norm = job.target_url.rstrip("/")
        if root_norm not in self.visited_urls:
            self.visited_urls.add(root_norm)
            queue.append(job.target_url)

        fetcher = self._get_js_fetcher()
        while queue and self.company_js_counts[job.company_id] < self.max_js_pages_per_company:
            current_url = queue.popleft()
            norm_url = current_url.rstrip("/")
            if norm_url in self.js_rendered_urls:
                continue

            self.js_rendered_urls.add(norm_url)
            self.company_js_counts[job.company_id] += 1
            self.company_page_counts[job.company_id] += 1

            rendered = await fetcher.fetch(current_url)
            if not rendered.success or not rendered.html:
                self.logger.warning(
                    f"[CRAWL4AI-DIRECT] Render başarısız ({current_url}): {rendered.error}"
                )
                continue

            page_type = classify_page_type(current_url)
            result = self.extractor.extract_all(
                url=current_url,
                country_code=job.country_code,
                html=rendered.html,
            )
            for item in self._build_items(job.company_id, job.job_id, current_url, page_type, result):
                yield item

            for next_url in self._discover_priority_links(current_url, rendered.html, target_host):
                queue.append(next_url)

    async def start(self):
        jobs: list[CrawlJobDTO] = []
        if self.job_ids_arg:
            ids = [int(x.strip()) for x in self.job_ids_arg.split(",") if x.strip().isdigit()]
            jobs = await self.service.get_jobs_by_ids(ids)
        elif self.cli_url:
            job = await self.service.start_company_crawl(
                url=self.cli_url,
                company_name=self.cli_company_name,
                country_code=self.cli_country_code,
            )
            jobs = [job]

        allowed: set[str] = set()
        for job in jobs:
            host_only = urlparse(job.target_url).netloc.lower().split(":")[0]
            allowed.add(host_only)
            allowed.add(
                host_only.removeprefix("www.") if host_only.startswith("www.") else f"www.{host_only}"
            )
        self.allowed_domains = list(allowed)

        for job in jobs:
            if job.job_id:
                self.active_job_ids.append(job.job_id)

            target_host = canonical_host(urlparse(job.target_url).netloc)
            effective_mode = resolve_crawl_mode(
                domain=target_host,
                requested_mode=self.requested_crawl_mode,
                js_domains=self.js_domains,
            )
            self.logger.info(f"[{target_host}] Seçilen tarama modu: {effective_mode}")

            if effective_mode == "crawl4ai":
                async for item in self._crawl_job_direct_crawl4ai(job):
                    yield item
                continue

            meta = {
                "company_id": job.company_id,
                "job_id": job.job_id,
                "country_code": job.country_code,
                "canonical_host": target_host,
                "effective_mode": effective_mode,
            }
            root_norm = job.target_url.rstrip("/")
            if root_norm not in self.visited_urls:
                self.visited_urls.add(root_norm)
                yield scrapy.Request(
                    url=job.target_url, callback=self.parse_page, meta=dict(meta), priority=5
                )

            for path in DEFAULT_SEED_PATHS:
                target = urljoin(job.target_url, path)
                if target.rstrip("/") not in self.visited_urls:
                    self.visited_urls.add(target.rstrip("/"))
                    yield scrapy.Request(
                        url=target, callback=self.parse_page, meta=dict(meta), priority=10
                    )

    async def parse_page(self, response):
        company_id = response.meta["company_id"]
        job_id = response.meta["job_id"]
        effective_mode = response.meta.get("effective_mode", "auto")
        if self.company_page_counts[company_id] >= MAX_PAGES_PER_COMPANY:
            return
        self.company_page_counts[company_id] += 1

        content_type = response.headers.get(b"Content-Type", b"").decode("latin1").lower()
        if content_type and "html" not in content_type and "xhtml" not in content_type:
            return

        html = response.text
        page_type = classify_page_type(response.url)
        result = self.extractor.extract_all(
            url=response.url, country_code=response.meta["country_code"], html=html
        )

        norm_url = response.url.rstrip("/")
        if (
            effective_mode == "auto"
            and norm_url not in self.js_rendered_urls
            and self.company_js_counts[company_id] < self.max_js_pages_per_company
        ):
            should_fallback, reason = needs_js_fallback(
                url=response.url, html=html, extraction_result=result
            )
            if should_fallback:
                self.js_rendered_urls.add(norm_url)
                self.company_js_counts[company_id] += 1
                self.logger.info(
                    f"[CRAWL4AI-FALLBACK] {response.url} -> sebep={reason} "
                    f"({self.company_js_counts[company_id]}/{self.max_js_pages_per_company})"
                )
                rendered = await self._get_js_fetcher().fetch(response.url)
                if rendered.success and rendered.html:
                    html = rendered.html
                    result = self.extractor.extract_all(
                        url=response.url,
                        country_code=response.meta["country_code"],
                        html=html,
                    )
                else:
                    self.logger.warning(
                        f"[CRAWL4AI-FALLBACK] Render başarısız ({response.url}): {rendered.error}"
                    )

        for item in self._build_items(company_id, job_id, response.url, page_type, result):
            yield item

        clean_meta = {
            "company_id": company_id,
            "job_id": job_id,
            "country_code": response.meta["country_code"],
            "canonical_host": response.meta["canonical_host"],
            "effective_mode": effective_mode,
        }
        for next_url in self._discover_priority_links(
            response.url, html, clean_meta["canonical_host"]
        ):
            yield scrapy.Request(
                url=next_url, callback=self.parse_page, meta=dict(clean_meta), priority=8
            )

    async def closed(self, reason):
        if self.js_fetcher is not None:
            await self.js_fetcher.aclose()
        for job_id in self.active_job_ids:
            await self.service.complete_company_crawl(job_id=job_id, status="completed")
