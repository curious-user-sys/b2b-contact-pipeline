from collections import defaultdict
from urllib.parse import urljoin, urlparse

import scrapy

from app.crawlers.items import ContactPointScrapyItem, PersonScrapyItem
from app.schemas import CrawlJobDTO
from app.services.extractor_service import ContactExtractorService
from app.services.normalizers import canonical_host, classify_page_type, is_priority_url
from app.services.pipeline_service import ContactPipelineService

DEFAULT_SEED_PATHS = ("/about", "/team", "/management", "/contact", "/kontakt", "/iletisim", "/impressum")
MAX_PAGES_PER_COMPANY = 15


class CompanySiteSpider(scrapy.Spider):
    name = "company_site"
    custom_settings = {"DEPTH_LIMIT": 2}

    def __init__(
        self,
        url: str | None = None,
        company_name: str | None = None,
        country_code: str | None = None,
        job_ids: str | None = None,
        *args,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.cli_url = url.strip() if url else None
        self.cli_company_name = company_name
        self.cli_country_code = country_code.upper()[:2] if country_code else None
        self.job_ids_arg = job_ids
        self.visited_urls: set[str] = set()
        self.company_page_counts: dict[int, int] = defaultdict(int)
        self.active_job_ids: list[int] = []
        self.service = ContactPipelineService()
        self.extractor = ContactExtractorService()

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
            meta = {
                "company_id": job.company_id,
                "job_id": job.job_id,
                "country_code": job.country_code,
                "canonical_host": canonical_host(urlparse(job.target_url).netloc),
            }
            root_norm = job.target_url.rstrip("/")
            if root_norm not in self.visited_urls:
                self.visited_urls.add(root_norm)
                yield scrapy.Request(url=job.target_url, callback=self.parse_page, meta=dict(meta), priority=5)

            for path in DEFAULT_SEED_PATHS:
                target = urljoin(job.target_url, path)
                if target.rstrip("/") not in self.visited_urls:
                    self.visited_urls.add(target.rstrip("/"))
                    yield scrapy.Request(url=target, callback=self.parse_page, meta=dict(meta), priority=10)

    def parse_page(self, response):
        company_id = response.meta["company_id"]
        job_id = response.meta["job_id"]
        if self.company_page_counts[company_id] >= MAX_PAGES_PER_COMPANY:
            return
        self.company_page_counts[company_id] += 1

        page_type = classify_page_type(response.url)
        result = self.extractor.extract_all(
            url=response.url, country_code=response.meta["country_code"], html=response.text
        )

        for cp in result.contact_points:
            yield ContactPointScrapyItem(
                company_id=company_id,
                crawl_job_id=job_id,
                source_url=response.url,
                page_type=page_type,
                point_type=cp.point_type,
                raw_value=cp.raw_value,
                normalized_value=cp.normalized_value,
                extraction_method=cp.extraction_method,
                confidence=cp.confidence,
            )

        for person in result.people:
            yield PersonScrapyItem(
                company_id=company_id,
                crawl_job_id=job_id,
                source_url=response.url,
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

        clean_meta = {
            "company_id": company_id,
            "job_id": job_id,
            "country_code": response.meta["country_code"],
            "canonical_host": response.meta["canonical_host"],
        }
        for href in response.css("a::attr(href)").getall():
            next_url = urljoin(response.url, href.strip())
            parsed = urlparse(next_url)
            if parsed.scheme in ("http", "https") and canonical_host(parsed.netloc) == clean_meta["canonical_host"]:
                norm = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
                if norm not in self.visited_urls and is_priority_url(norm):
                    self.visited_urls.add(norm)
                    yield scrapy.Request(url=norm, callback=self.parse_page, meta=dict(clean_meta), priority=8)

    async def closed(self, reason):
        for job_id in self.active_job_ids:
            await self.service.complete_company_crawl(job_id=job_id, status="completed")
