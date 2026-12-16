import asyncio
import os
import time

from app.crawlers.fetcher_base import PageFetcher, RenderedPageResult

os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")

__all__ = ["Crawl4AIFetcher", "PageFetcher", "RenderedPageResult"]


class Crawl4AIFetcher(PageFetcher):
    """Playwright/Chromium yaşam döngüsünü ve eşzamanlılık sınırını yöneten Crawl4AI istemcisi."""

    def __init__(
        self,
        max_concurrency: int = 2,
        page_timeout_ms: int = 30000,
        delay_before_return_html: float = 1.5,
        headless: bool = True,
    ) -> None:
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._lifecycle_lock = asyncio.Lock()
        self._page_timeout_ms = page_timeout_ms
        self._delay_before_return_html = delay_before_return_html
        self._headless = headless
        self._crawler = None
        self._run_config = None

    async def start(self) -> None:
        if self._crawler is not None:
            return
        async with self._lifecycle_lock:
            if self._crawler is not None:
                return
            from crawl4ai import AsyncWebCrawler, BrowserConfig, CacheMode, CrawlerRunConfig

            browser_cfg = BrowserConfig(
                browser_type="chromium",
                headless=self._headless,
                verbose=False,
            )
            self._run_config = CrawlerRunConfig(
                cache_mode=CacheMode.BYPASS,
                wait_until="domcontentloaded",
                page_timeout=self._page_timeout_ms,
                delay_before_return_html=self._delay_before_return_html,
                verbose=False,
            )
            crawler = AsyncWebCrawler(config=browser_cfg)
            await crawler.start()
            self._crawler = crawler

    async def fetch(self, url: str) -> RenderedPageResult:
        await self.start()
        async with self._semaphore:
            t0 = time.perf_counter()
            try:
                result = await self._crawler.arun(url=url, config=self._run_config)
                elapsed = round(time.perf_counter() - t0, 3)
                html = getattr(result, "html", None) or ""
                final_url = (
                    getattr(result, "redirected_url", None)
                    or getattr(result, "url", None)
                    or url
                )
                status_code = getattr(result, "status_code", None)
                err = str(getattr(result, "error_message", None) or "")

                if getattr(result, "success", False) and html:
                    return RenderedPageResult(
                        url=final_url,
                        html=html,
                        success=True,
                        status_code=status_code or 200,
                        duration_s=elapsed,
                    )

                is_structural_fp = "Blocked by anti-bot protection: Structural:" in err
                if is_structural_fp and html and (status_code is None or status_code < 400):
                    return RenderedPageResult(
                        url=final_url,
                        html=html,
                        success=True,
                        status_code=status_code or 200,
                        duration_s=elapsed,
                    )

                return RenderedPageResult(
                    url=final_url,
                    html=html,
                    success=False,
                    error=err or "empty_rendered_html",
                    status_code=status_code,
                    duration_s=elapsed,
                )
            except Exception as exc:
                elapsed = round(time.perf_counter() - t0, 3)
                return RenderedPageResult(
                    url=url,
                    html="",
                    success=False,
                    error=f"{type(exc).__name__}: {exc}",
                    duration_s=elapsed,
                )

    async def aclose(self) -> None:
        async with self._lifecycle_lock:
            if self._crawler is not None:
                await self._crawler.close()
                self._crawler = None