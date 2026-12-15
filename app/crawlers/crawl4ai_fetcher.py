import asyncio
from dataclasses import dataclass
import os

os.environ.setdefault("CRAWL4AI_NO_CLOUD_NOTICE", "1")


@dataclass(frozen=True)
class RenderedPageResult:
    url: str
    html: str = ""
    success: bool = False
    error: str | None = None


class Crawl4AIFetcher:
    """Playwright/Chromium yaşam döngüsünü ve eşzamanlılık sınırını yöneten Crawl4AI istemcisi."""

    def __init__(
        self,
        max_concurrency: int = 2,
        page_timeout_ms: int = 30000,
        delay_before_return_html: float = 1.5,
        headless: bool = True,
    ) -> None:
        self._semaphore = asyncio.Semaphore(max(1, max_concurrency))
        self._start_lock = asyncio.Lock()
        self._page_timeout_ms = page_timeout_ms
        self._delay_before_return_html = delay_before_return_html
        self._headless = headless
        self._crawler = None
        self._run_config = None

    async def start(self) -> None:
        if self._crawler is not None:
            return
        async with self._start_lock:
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
            try:
                result = await self._crawler.arun(url=url, config=self._run_config)
                html = getattr(result, "html", None) or ""
                final_url = getattr(result, "redirected_url", None) or getattr(result, "url", None) or url
                status_code = getattr(result, "status_code", None)
                err = str(getattr(result, "error_message", None) or "")

                if getattr(result, "success", False) and html:
                    return RenderedPageResult(url=final_url, html=html, success=True)

                # Küçük ama geçerli HTML sayfalarda Tier-3 Structural false-positive kurtarması
                is_structural_fp = "Blocked by anti-bot protection: Structural:" in err
                if is_structural_fp and html and (status_code is None or status_code < 400):
                    return RenderedPageResult(url=final_url, html=html, success=True)

                return RenderedPageResult(
                    url=final_url,
                    html=html,
                    success=False,
                    error=err or "empty_rendered_html",
                )
            except Exception as exc:
                return RenderedPageResult(url=url, html="", success=False, error=str(exc))

    async def aclose(self) -> None:
        if self._crawler is not None:
            await self._crawler.close()
            self._crawler = None
