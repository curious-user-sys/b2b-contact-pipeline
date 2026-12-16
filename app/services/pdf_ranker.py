import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.services.link_discovery import PdfLinkCandidate

YEAR_RE = re.compile(r"(?<!\d)(199\d|20[0-3]\d)(?!\d)")
PDF_META_YEAR_RE = re.compile(
    rb"(?:/(?:ModDate|CreationDate)\s*\(\s*D:|(?:ModifyDate|CreateDate)>)((?:19|20)\d{2})"
)

CATALOG_CAT_RE = re.compile(
    r"(?:catalog|catalogue|katalog|brochure|brosur|broşür|product|ürün|urun|produkt|pricelist|fiyat)",
    re.IGNORECASE,
)
ANNUAL_REPORT_CAT_RE = re.compile(
    r"(?:annual[-_ ]?report|faaliyet[-_ ]?rapor|geschäftsbericht|geschaeftsbericht|entegre[-_ ]?rapor|uyum[-_ ]?rapor)",
    re.IGNORECASE,
)
PROFILE_CAT_RE = re.compile(
    r"(?:company[-_ ]?profile|şirket[-_ ]?profili|kurumsal|impressum|imprint|management|vorstand|yönetim|tanıtım|presentation)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RankedPdfCandidate:
    url: str
    base_score: int
    final_score: int
    category: str
    year: int | None = None
    date_source: str | None = None
    anchor_text: str = ""


def classify_pdf_category(url: str, anchor_text: str = "") -> str:
    combined = f"{url} {anchor_text}"
    if CATALOG_CAT_RE.search(combined):
        return "catalog"
    if ANNUAL_REPORT_CAT_RE.search(combined):
        return "annual_report"
    if PROFILE_CAT_RE.search(combined):
        return "company_profile"
    return "other"


def extract_year_from_text(text: str, *, current_year: int | None = None) -> int | None:
    max_allowed = (current_year or datetime.now(timezone.utc).year) + 1
    years = [int(y) for y in YEAR_RE.findall(text) if 1995 <= int(y) <= max_allowed]
    return max(years) if years else None


def compute_freshness_bonus(year: int | None, *, current_year: int | None = None) -> int:
    if year is None:
        return 0
    now_year = current_year or datetime.now(timezone.utc).year
    age = now_year - year
    if age <= 0:
        return 30
    if age == 1:
        return 24
    if age == 2:
        return 14
    if age == 3:
        return 6
    if age == 4:
        return 0
    return -15


def probe_pdf_year_sync(
    url: str,
    *,
    timeout_s: float = 4.0,
    user_agent: str = "B2BContactResearchBot/1.0 (+contact@example.com)",
) -> tuple[int | None, str | None]:
    """
    Dosyanın tamamını indirmeden güncellik yılını bulur:
    1. HTTP HEAD -> Last-Modified
    2. Gerekirse son 4 KB Range GET -> PDF /ModDate veya /CreationDate
    """
    max_allowed = datetime.now(timezone.utc).year + 1

    # 1. HTTP HEAD ile Last-Modified kontrolü
    try:
        req = Request(url, method="HEAD", headers={"User-Agent": user_agent})
        with urlopen(req, timeout=timeout_s) as resp:
            last_mod = resp.headers.get("Last-Modified")
            if last_mod:
                dt = parsedate_to_datetime(last_mod)
                if 1995 <= dt.year <= max_allowed:
                    return dt.year, "http_last_modified"
    except (HTTPError, URLError, TimeoutError, ValueError, OSError):
        pass

    # 2. Yedek: Son 4 KB Range isteği ile PDF trailer /ModDate veya /CreationDate kontrolü
    try:
        req = Request(
            url,
            method="GET",
            headers={"User-Agent": user_agent, "Range": "bytes=-4096"},
        )
        with urlopen(req, timeout=timeout_s) as resp:
            chunk = resp.read(8192)
            years = [
                int(m.decode("ascii"))
                for m in PDF_META_YEAR_RE.findall(chunk)
                if 1995 <= int(m.decode("ascii")) <= max_allowed
            ]
            if years:
                return max(years), "pdf_trailer_metadata"
    except (HTTPError, URLError, TimeoutError, ValueError, OSError):
        pass

    return None, None


async def rank_pdf_candidates(
    candidates: list[PdfLinkCandidate],
    *,
    max_metadata_probes: int = 8,
    probe_concurrency: int = 4,
    probe_timeout_s: float = 4.0,
    enable_remote_probe: bool = True,
    current_year: int | None = None,
) -> list[RankedPdfCandidate]:
    """
    PDF adaylarını kategori + güncellik (URL/anchor + opsiyonel HEAD/Range metadata) ile puanlar.
    İsminde zaten yıl olan PDF'ler için ağ isteği atmaz.
    """
    now_year = current_year or datetime.now(timezone.utc).year
    sem = asyncio.Semaphore(max(1, probe_concurrency))

    # Yılı bilinmeyen en yüksek puanlı adaylara sınırlı sayıda metadata probu ayır
    probe_urls: set[str] = set()
    if enable_remote_probe and max_metadata_probes > 0:
        for cand in candidates:
            if extract_year_from_text(f"{cand.url} {cand.anchor_text}", current_year=now_year) is None:
                probe_urls.add(cand.url)
                if len(probe_urls) >= max_metadata_probes:
                    break

    probed_results: dict[str, tuple[int | None, str | None]] = {}
    if probe_urls:
        async def _probe_one(u: str) -> None:
            async with sem:
                probed_results[u] = await asyncio.to_thread(
                    probe_pdf_year_sync, u, timeout_s=probe_timeout_s
                )

        await asyncio.gather(*(_probe_one(u) for u in probe_urls))

    ranked: list[RankedPdfCandidate] = []
    for cand in candidates:
        category = classify_pdf_category(cand.url, cand.anchor_text)
        year = extract_year_from_text(f"{cand.url} {cand.anchor_text}", current_year=now_year)
        date_source = "url_or_anchor" if year is not None else None

        if year is None and cand.url in probed_results:
            year, date_source = probed_results[cand.url]

        bonus = compute_freshness_bonus(year, current_year=now_year)
        final_score = max(1, cand.score + bonus)
        ranked.append(
            RankedPdfCandidate(
                url=cand.url,
                base_score=cand.score,
                final_score=final_score,
                category=category,
                year=year,
                date_source=date_source,
                anchor_text=cand.anchor_text,
            )
        )

    ranked.sort(key=lambda r: (r.final_score, r.year or 0), reverse=True)
    return ranked