import asyncio
from collections.abc import Callable
import heapq
import os
import time
from urllib.parse import urljoin

import scrapy

from app.crawlers.crawl4ai_fetcher import Crawl4AIFetcher
from app.crawlers.crawl_logger import CrawlTelemetryLogger
from app.crawlers.crawl_state import CrawlLimits, CrawlStateTracker, THIRD_PARTY_REDIRECT_HOSTS
from app.crawlers.fetcher_base import PageFetcher
from app.crawlers.items import ContactPointScrapyItem, PersonScrapyItem, ProductScrapyItem
from app.schemas import CrawlJobDTO, PageExtractionResultDTO, RawDocument
from app.services.extractor_service import ContactExtractorService
from app.services.js_detector import load_js_domains, needs_js_fallback, resolve_crawl_mode
from app.services.link_discovery import LinkDiscoveryPolicy, LinkDiscoveryService
from app.services.pipeline_service import ContactPipelineService
from app.services.url_utils import classify_page_type
from app.services.pdf_ranker import rank_pdf_candidates

DEFAULT_SEED_PATHS = ("/contact", "/about", "/team", "/impressum", "/iletisim")
MAX_PAGES_PER_COMPANY = 15
DEFAULT_MAX_JS_PAGES_PER_COMPANY = 5
DEFAULT_MAX_PDFS_PER_COMPANY = 3
MAX_DISCOVERED_LINKS_PER_PAGE = 10
HANDLED_HTTP_STATUSES = [400, 401, 403, 404, 408, 429, 500, 502, 503, 504]
WAF_FALLBACK_PAGE_TYPES = frozenset({"homepage", "contact", "impressum", "team", "catalog"})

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
        max_pdfs: int | str = DEFAULT_MAX_PDFS_PER_COMPANY,
        worker_id: str | int | None = None,
        *,
        service: ContactPipelineService | None = None,
        extractor: ContactExtractorService | None = None,
        link_discovery: LinkDiscoveryService | None = None,
        telemetry: CrawlTelemetryLogger | None = None,
        js_fetcher_factory: Callable[[], PageFetcher] | None = None,
        **kwargs,
    ):
        super().__init__(**kwargs)
        self.cli_url = url.strip() if url else None
        self.cli_company_name = company_name
        self.cli_country_code = country_code.upper()[:2] if country_code else None
        self.job_ids_arg = job_ids
        self.requested_crawl_mode = (crawl_mode or "auto").strip().lower()
        self.max_js_pages_per_company = max(1, int(max_js_pages))
        self.max_pdfs_per_company = max(0, int(max_pdfs))
        raw_worker = str(worker_id or os.environ.get("WORKER_ID") or "CLI").strip()
        self.worker_tag = (
            raw_worker
            if raw_worker.startswith("WORKER-") or raw_worker == "CLI"
            else f"WORKER-{raw_worker}"
        )

        self.state = CrawlStateTracker(
            limits=CrawlLimits(
                max_pages_per_company=MAX_PAGES_PER_COMPANY,
                max_js_pages_per_company=self.max_js_pages_per_company,
                max_pdfs_per_company=self.max_pdfs_per_company,
                third_party_redirect_hosts=THIRD_PARTY_REDIRECT_HOSTS,
            )
        )
        self.js_domains = load_js_domains()
        self.service = service or ContactPipelineService()
        self.extractor = extractor or ContactExtractorService()
        self.link_discovery = link_discovery or LinkDiscoveryService(
            policy=LinkDiscoveryPolicy(max_links_per_page=MAX_DISCOVERED_LINKS_PER_PAGE)
        )
        self.telemetry = telemetry or CrawlTelemetryLogger(logger=self.logger.logger)
        self._js_fetcher_factory = js_fetcher_factory or (lambda: Crawl4AIFetcher(max_concurrency=2))
        self.js_fetcher: PageFetcher | None = None
        self._pdf_semaphore = asyncio.Semaphore(1)

    def _get_js_fetcher(self) -> PageFetcher:
        if self.js_fetcher is None:
            self.js_fetcher = self._js_fetcher_factory()
        return self.js_fetcher

    def _build_request(
        self,
        *,
        url: str,
        company_id: int,
        job_id: int,
        country_code: str | None,
        effective_mode: str,
        priority: int,
        is_seed_guess: bool = False
    ) -> scrapy.Request:
        meta = {
            "company_id": company_id,
            "job_id": job_id,
            "country_code": country_code,
            "effective_mode": effective_mode,
            "handle_httpstatus_list": HANDLED_HTTP_STATUSES,
            "req_started_at": time.perf_counter(),
            "is_seed_guess": is_seed_guess,
        }
        return scrapy.Request(
            url=url,
            callback=self.parse_page,
            errback=self.handle_request_error,
            meta=meta,
            priority=priority,
        )

    def _discover_links(
        self, company_id: int, base_url: str, html: str, country_code: str | None
    ) -> list[tuple[int, str]]:
        return self.link_discovery.discover(
            base_url=base_url,
            html=html,
            preferred_lang=self.state.company_preferred_langs.get(company_id),
            country_code=country_code,
            is_host_allowed=lambda host: self.state.is_host_allowed(company_id, host),
            is_visited=self.state.is_visited,
            mark_visited=self.state.mark_visited,
    )

    async def _schedule_pdf_requests(
        self,
        *,
        company_id: int,
        job_id: int,
        base_url: str,
        html: str,
        country_code: str | None,
        effective_mode: str,
    ) -> list[scrapy.Request]:
        domain = self.state.domain_for(company_id, base_url)
        candidates = self.link_discovery.discover_pdf_links(
            base_url=base_url,
            html=html,
            preferred_lang=self.state.company_preferred_langs.get(company_id),
            country_code=country_code,
            is_host_allowed=lambda host: self.state.is_host_allowed(company_id, host),
            is_seen=self.state.is_pdf_seen,
        )
        if not candidates:
            return []

        ranked = await rank_pdf_candidates(candidates)
        requests: list[scrapy.Request] = []
        for cand in ranked:
            if not self.state.mark_pdf_seen(cand.url):
                continue
            if self.state.can_crawl_pdf(company_id, category=cand.category):
                self.state.record_pdf_crawl(company_id, category=cand.category)
                requests.append(
                    self._build_request(
                        url=cand.url,
                        company_id=company_id,
                        job_id=job_id,
                        country_code=country_code,
                        effective_mode=effective_mode,
                        priority=cand.final_score,
                    )
                )
            else:
                reason = (
                    "max_pdfs_per_company_exceeded"
                    if self.state.company_pdf_counts[company_id] >= self.state.limits.max_pdfs_per_company
                    else f"category_quota_exceeded:{cand.category}"
                )
                self.state.record_skipped_pdf(company_id, cand.url)
                self.telemetry.log_pdf_skipped(
                    worker_id=self.worker_tag,
                    company_id=company_id,
                    domain=domain,
                    url=cand.url,
                    reason=reason,
                    score=cand.final_score,
                    anchor_text=f"{cand.anchor_text} [kat={cand.category}, yıl={cand.year or '-'}, kaynak={cand.date_source or '-'}]".strip(),
                    limit=self.state.limits.max_pdfs_per_company,
                )
        return requests
    def _record_and_build_items(
        self,
        *,
        company_id: int,
        job_id: int,
        source_url: str,
        page_type: str,
        engine: str,
        status_code: int | None,
        duration_s: float,
        result: PageExtractionResultDTO,
    ) -> list[scrapy.Item]:
        domain = self.state.domain_for(company_id, source_url)
        emails = sum(1 for c in result.contact_points if c.point_type == "email")
        phones = sum(1 for c in result.contact_points if c.point_type == "phone")
        whatsapps = sum(1 for c in result.contact_points if c.point_type == "whatsapp")
        people_cnt = len(result.people)
        products_cnt = len(result.products)

        self.telemetry.log_page_fetch(
            worker_id=self.worker_tag,
            company_id=company_id,
            domain=domain,
            url=source_url,
            engine=engine,
            status_code=status_code,
            duration_s=duration_s,
            emails=emails,
            phones=phones,
            whatsapps=whatsapps,
            people=people_cnt,
            products=products_cnt,
        )

        items: list[scrapy.Item] = []
        for cp in result.contact_points:
            self.telemetry.log_extracted_item(
                worker_id=self.worker_tag,
                company_id=company_id,
                domain=domain,
                url=source_url,
                kind=cp.point_type,
                value=cp.normalized_value,
                method=cp.extraction_method,
            )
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
            role_txt = f" [{person.job_title}]" if person.job_title else ""
            self.telemetry.log_extracted_item(
                worker_id=self.worker_tag,
                company_id=company_id,
                domain=domain,
                url=source_url,
                kind="person",
                value=f"{person.full_name}{role_txt}",
                method=person.extraction_method,
            )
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

        for warn in result.warnings:
            self.telemetry.log_warning(
                worker_id=self.worker_tag,
                company_id=company_id,
                domain=domain,
                url=source_url,
                detail=warn,
            )

        for prod in result.products:
            self.telemetry.log_extracted_item(
                worker_id=self.worker_tag,
                company_id=company_id,
                domain=domain,
                url=source_url,
                kind="product",
                value=prod.name,
                method=prod.extraction_method,
            )
            items.append(
                ProductScrapyItem(
                    company_id=company_id,
                    crawl_job_id=job_id,
                    domain=domain,
                    source_url=source_url,
                    name=prod.name,
                    normalized_name=prod.normalized_name,
                    category=prod.category,
                    sku_code=prod.sku_code,
                    description=prod.description,
                    extraction_method=prod.extraction_method,
                    raw_value=prod.raw_value,
                    confidence=prod.confidence,
                )
            )

        return items

    async def _attempt_js_fallback(
        self,
        *,
        company_id: int,
        job_id: int,
        country_code: str | None,
        url: str,
        page_type: str,
        reason: str,
    ) -> tuple[bool, str, str, list[scrapy.Item]]:
        """Tek noktadan yönetilen Crawl4AI fallback akışı (WAF 403/429 ve SPA kabukları için ortak)."""
        domain = self.state.domain_for(company_id, url)
        js_count = self.state.record_js_render(company_id, url)
        self.telemetry.log_fallback_trigger(
            worker_id=self.worker_tag,
            company_id=company_id,
            domain=domain,
            url=url,
            reason=reason,
            count=js_count,
            limit=self.max_js_pages_per_company,
        )

        rendered = await self._get_js_fetcher().fetch(url)
        if not rendered.success or not rendered.html:
            self.telemetry.log_error(
                worker_id=self.worker_tag,
                company_id=company_id,
                domain=domain,
                url=url,
                engine="CRAWL4AI-FALLBACK",
                error_type="CRAWL4AI_RENDER_ERROR",
                detail=rendered.error or "empty_html",
                duration_s=rendered.duration_s,
            )
            return False, url, "", []

        eff_url = rendered.url or url
        self.state.register_company_host(company_id, eff_url, rendered.html)
        result = self.extractor.extract_all(
            url=eff_url, country_code=country_code, html=rendered.html
        )
        items = self._record_and_build_items(
            company_id=company_id,
            job_id=job_id,
            source_url=eff_url,
            page_type=page_type,
            engine="CRAWL4AI-FALLBACK",
            status_code=rendered.status_code,
            duration_s=rendered.duration_s,
            result=result,
        )
        return True, eff_url, rendered.html, items

    async def _crawl_job_direct_crawl4ai(self, job: CrawlJobDTO):
        domain = self.state.domain_for(job.company_id, job.target_url)
        heap: list[tuple[int, int, str]] = []
        seq = 0
        if self.state.mark_visited(job.target_url):
            heapq.heappush(heap, (-1000, seq, job.target_url))
            seq += 1

        fetcher = self._get_js_fetcher()
        while heap and self.state.company_js_counts[job.company_id] < self.max_js_pages_per_company:
            _, _, current_url = heapq.heappop(heap)
            if not self.state.can_use_js(job.company_id, current_url):
                continue

            self.state.record_js_render(job.company_id, current_url)
            self.state.record_page_crawl(job.company_id)

            rendered = await fetcher.fetch(current_url)
            if not rendered.success or not rendered.html:
                self.telemetry.log_error(
                    worker_id=self.worker_tag,
                    company_id=job.company_id,
                    domain=domain,
                    url=current_url,
                    engine="CRAWL4AI-DIRECT",
                    error_type="CRAWL4AI_RENDER_ERROR",
                    detail=rendered.error or "empty_html",
                    duration_s=rendered.duration_s,
                )
                continue

            effective_url = rendered.url or current_url
            self.state.register_company_host(job.company_id, effective_url, rendered.html)
            page_type = classify_page_type(effective_url)
            result = self.extractor.extract_all(
                url=effective_url,
                country_code=job.country_code,
                html=rendered.html,
            )
            for item in self._record_and_build_items(
                company_id=job.company_id,
                job_id=job.job_id,
                source_url=effective_url,
                page_type=page_type,
                engine="CRAWL4AI-DIRECT",
                status_code=rendered.status_code,
                duration_s=rendered.duration_s,
                result=result,
            ):
                yield item

            for score, next_url in self._discover_links(
                job.company_id, effective_url, rendered.html, job.country_code
            ):
                heapq.heappush(heap, (-score, seq, next_url))
                seq += 1

    async def _load_jobs(self) -> list[CrawlJobDTO]:
        if self.job_ids_arg:
            ids = [int(x.strip()) for x in self.job_ids_arg.split(",") if x.strip().isdigit()]
            return await self.service.get_jobs_by_ids(ids)
        if self.cli_url:
            job = await self.service.start_company_crawl(
                url=self.cli_url,
                company_name=self.cli_company_name,
                country_code=self.cli_country_code,
            )
            return [job]
        return []

    async def start(self):
        jobs = await self._load_jobs()
        for job in jobs:
            target_host = self.state.track_job(job.company_id, job.job_id, job.target_url)
            effective_mode = resolve_crawl_mode(
                domain=target_host,
                requested_mode=self.requested_crawl_mode,
                js_domains=self.js_domains,
            )
            mode_reason = (
                "js_domains.json"
                if self.requested_crawl_mode == "auto" and effective_mode == "crawl4ai"
                else f"requested={self.requested_crawl_mode}"
            )
            self.telemetry.register_company(
                worker_id=self.worker_tag,
                company_id=job.company_id,
                job_id=job.job_id,
                domain=target_host,
                target_url=job.target_url,
                crawl_mode=effective_mode,
            )
            self.telemetry.log_mode_selected(
                worker_id=self.worker_tag,
                company_id=job.company_id,
                domain=target_host,
                mode=effective_mode,
                reason=mode_reason,
            )

            if effective_mode == "crawl4ai":
                async for item in self._crawl_job_direct_crawl4ai(job):
                    yield item
                continue

            if self.state.mark_visited(job.target_url):
                yield self._build_request(
                    url=job.target_url,
                    company_id=job.company_id,
                    job_id=job.job_id,
                    country_code=job.country_code,
                    effective_mode=effective_mode,
                    priority=100,
                )

            for path in DEFAULT_SEED_PATHS:
                target = urljoin(job.target_url, path)
                if self.state.mark_visited(target):
                    yield self._build_request(
                        url=target,
                        company_id=job.company_id,
                        job_id=job.job_id,
                        country_code=job.country_code,
                        effective_mode=effective_mode,
                        priority=10,
                        is_seed_guess=True,
                    )

    async def handle_request_error(self, failure):
        req = failure.request
        company_id = req.meta.get("company_id")
        domain = self.state.domain_for(company_id, req.url)
        started_at = req.meta.get("req_started_at")
        elapsed = round(time.perf_counter() - started_at, 3) if started_at else 0.0
        err_type = (
            failure.type.__name__ if getattr(failure, "type", None) else "SCRAPY_REQUEST_ERROR"
        )
        self.telemetry.log_error(
            worker_id=self.worker_tag,
            company_id=company_id or 0,
            domain=domain,
            url=req.url,
            engine="SCRAPY",
            error_type=err_type,
            detail=failure.getErrorMessage(),
            duration_s=elapsed,
        )

    async def parse_page(self, response):
        company_id = response.meta["company_id"]
        job_id = response.meta["job_id"]
        country_code = response.meta["country_code"]
        effective_mode = response.meta.get("effective_mode", "auto")
        domain = self.state.domain_for(company_id, response.url)
        started_at = response.meta.get("req_started_at")
        download_lat = response.meta.get("download_latency")
        scrapy_elapsed = (
            round(float(download_lat), 3)
            if download_lat is not None
            else (round(time.perf_counter() - started_at, 3) if started_at else 0.0)
        )

        if not self.state.can_crawl_page(company_id):
            return
        self.state.record_page_crawl(company_id)

        page_type = classify_page_type(response.url)
    
        # HTTP 4xx / 5xx durumlarını logla; 403/429 WAF engelinde öncelikli sayfaysa Crawl4AI fallback dene
        if response.status >= 400:
            self.telemetry.log_error(
                worker_id=self.worker_tag,
                company_id=company_id,
                domain=domain,
                url=response.url,
                engine="SCRAPY",
                error_type=f"HTTP_{response.status}",
                detail=f"HTTP status {response.status}",
                duration_s=scrapy_elapsed,
            )
            if (
                response.status in (403, 429)
                and effective_mode == "auto"
                and page_type in WAF_FALLBACK_PAGE_TYPES
                and self.state.can_use_js(company_id, response.url)
                and not response.meta.get("is_seed_guess", False)
            ):
                ok, eff_url, rendered_html, items = await self._attempt_js_fallback(
                    company_id=company_id,
                    job_id=job_id,
                    country_code=country_code,
                    url=response.url,
                    page_type=page_type,
                    reason=f"http_{response.status}_blocked",
                )
                for item in items:
                    yield item
                if ok and rendered_html:
                    for score, next_url in self._discover_links(
                        company_id, eff_url, rendered_html, country_code
                    ):
                        yield self._build_request(
                            url=next_url,
                            company_id=company_id,
                            job_id=job_id,
                            country_code=country_code,
                            effective_mode=effective_mode,
                            priority=score,
                        )
                    for req in await self._schedule_pdf_requests(
                        company_id=company_id,
                        job_id=job_id,
                        base_url=eff_url,
                        html=rendered_html,
                        country_code=country_code,
                        effective_mode=effective_mode,
                    ):
                        yield req
            return

        content_type = response.headers.get(b"Content-Type", b"").decode("latin1").lower()
        if not self.extractor.supports_content_type(content_type, response.url):
            return

        is_pdf = "pdf" in content_type or response.url.lower().endswith(".pdf")
        is_html = (not is_pdf) and (
            not content_type or "html" in content_type or "xhtml" in content_type
        )
        if not is_html:
            raw_doc = RawDocument(
                url=response.url,
                country_code=country_code,
                content_type=content_type or ("application/pdf" if is_pdf else "application/octet-stream"),
                raw_bytes=response.body,
            )
            async with self._pdf_semaphore:
                t0 = time.perf_counter()
                result = await asyncio.to_thread(self.extractor.extract_document, raw_doc)
                parse_elapsed = round(scrapy_elapsed + (time.perf_counter() - t0), 3)
            
            for item in self._record_and_build_items(
                company_id=company_id,
                job_id=job_id,
                source_url=response.url,
                page_type="pdf_catalog" if is_pdf else page_type,
                engine="PDF-DOCLING" if is_pdf else "SCRAPY",
                status_code=response.status,
                duration_s=parse_elapsed,
                result=result,
            ):
                yield item
            return

        html = response.text
        effective_url = response.url
        self.state.register_company_host(company_id, effective_url, html)
        doc = self.extractor.build_document(
            url=effective_url,
            country_code=country_code,
            html=html,
            content_type=content_type or "text/html",
        )
        result = self.extractor.extract_from_document(doc)

        used_fallback = False
        if effective_mode == "auto" and self.state.can_use_js(company_id, effective_url):
            should_fallback, reason = needs_js_fallback(
                url=effective_url,
                html=html,
                extraction_result=result,
                visible_text=doc.visible_text,
                link_count=len(doc.links),
            )
            if should_fallback:
                ok, fb_url, fb_html, fb_items = await self._attempt_js_fallback(
                    company_id=company_id,
                    job_id=job_id,
                    country_code=country_code,
                    url=effective_url,
                    page_type=page_type,
                    reason=reason,
                )
                if ok:
                    used_fallback = True
                    effective_url = fb_url
                    html = fb_html
                    for item in fb_items:
                        yield item

        if not used_fallback:
            for item in self._record_and_build_items(
                company_id=company_id,
                job_id=job_id,
                source_url=effective_url,
                page_type=page_type,
                engine="SCRAPY",
                status_code=response.status,
                duration_s=scrapy_elapsed,
                result=result,
            ):
                yield item

        # 1. Normal HTML linklerini kuyruğa al
        for score, next_url in self._discover_links(company_id, effective_url, html, country_code):
            yield self._build_request(
                url=next_url,
                company_id=company_id,
                job_id=job_id,
                country_code=country_code,
                effective_mode=effective_mode,
                priority=score,
            )

        # 2. Aynı sayfadaki PDF katalog/rapor linklerini kuyruğa al (kota aşılırsa uyar)
        for req in self._schedule_pdf_requests(
            company_id=company_id,
            job_id=job_id,
            base_url=effective_url,
            html=html,
            country_code=country_code,
            effective_mode=effective_mode,
        ):
            yield req

    async def closed(self, reason):
        try:
            if self.js_fetcher is not None:
                await self.js_fetcher.aclose()
            for company_id in self.state.tracked_company_ids:
                self.telemetry.log_company_summary(worker_id=self.worker_tag, company_id=company_id)

            final_status = "completed" if reason == "finished" else "failed"
            error_msg = None if final_status == "completed" else f"Spider closed with reason: {reason}"
            for job_id in self.state.active_job_ids:
                await self.service.complete_company_crawl(
                    job_id=job_id, status=final_status, error_message=error_msg
                )
        finally:
            await self.service.aclose()