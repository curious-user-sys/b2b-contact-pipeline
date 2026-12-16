from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from parsel import Selector

from app.services.url_utils import (
    IGNORED_LINK_EXTENSIONS,
    allowed_languages_for_job,
    canonical_host,
    score_candidate_link,
    score_pdf_link,
)


@dataclass(frozen=True)
class PdfLinkCandidate:
    url: str
    score: int
    anchor_text: str = ""


@dataclass(frozen=True)
class LinkDiscoveryPolicy:
    """Link keşfi sınırları ve dosya uzantı politikası."""

    max_links_per_page: int = 10
    ignored_extensions: tuple[str, ...] = IGNORED_LINK_EXTENSIONS
    ignored_href_prefixes: tuple[str, ...] = ("#", "mailto:", "tel:", "javascript:")
    allowed_schemes: tuple[str, ...] = ("http", "https")
    discover_pdfs: bool = True


class LinkDiscoveryService:
    """HTML içerikten öncelikli aday HTML ve PDF linklerini keşfeder ve puanlar."""

    def __init__(self, policy: LinkDiscoveryPolicy | None = None) -> None:
        self.policy = policy or LinkDiscoveryPolicy()

    def discover(
        self,
        *,
        base_url: str,
        html: str,
        preferred_lang: str | None,
        country_code: str | None,
        is_host_allowed: Callable[[str], bool],
        is_visited: Callable[[str], bool],
        mark_visited: Callable[[str], None],
    ) -> list[tuple[int, str]]:
        if not html:
            return []

        selector = Selector(text=html)
        allowed_langs = allowed_languages_for_job(preferred_lang, country_code)
        best_scores: dict[str, int] = {}

        for anchor in selector.xpath("//a[@href]"):
            href = (anchor.attrib.get("href") or "").strip()
            if not href or href.startswith(self.policy.ignored_href_prefixes):
                continue

            next_url = urljoin(base_url, href)
            parsed = urlparse(next_url)
            if parsed.scheme not in self.policy.allowed_schemes:
                continue

            cand_host = canonical_host(parsed.netloc)
            if not is_host_allowed(cand_host):
                continue

            norm = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
            if is_visited(norm):
                continue

            anchor_text = " ".join(anchor.xpath(".//text()").getall()).strip()
            if not anchor_text:
                anchor_text = (
                    anchor.attrib.get("aria-label") or anchor.attrib.get("title") or ""
                ).strip()

            in_footer = bool(anchor.xpath("ancestor::footer"))
            in_nav = bool(anchor.xpath("ancestor::nav or ancestor::header"))

            score = score_candidate_link(
                url=norm,
                anchor_text=anchor_text,
                in_footer=in_footer,
                in_nav=in_nav,
                allowed_langs=allowed_langs,
                ignored_extensions=self.policy.ignored_extensions,
            )
            if score > best_scores.get(norm, 0):
                best_scores[norm] = score

        ranked = sorted(best_scores.items(), key=lambda kv: kv[1], reverse=True)
        selected: list[tuple[int, str]] = []
        for norm_url, score in ranked[: self.policy.max_links_per_page]:
            mark_visited(norm_url)
            selected.append((score, norm_url))
        return selected

    def discover_pdf_links(
        self,
        *,
        base_url: str,
        html: str,
        preferred_lang: str | None,
        country_code: str | None,
        is_host_allowed: Callable[[str], bool],
        is_seen: Callable[[str], bool],
    ) -> list[PdfLinkCandidate]:
        """HTML içindeki tüm aday PDF linklerini puana göre sıralı döndürür (kota kontrolü üst katmanda yapılır)."""
        if not html or not self.policy.discover_pdfs:
            return []

        selector = Selector(text=html)
        allowed_langs = allowed_languages_for_job(preferred_lang, country_code)
        best: dict[str, PdfLinkCandidate] = {}

        for anchor in selector.xpath("//a[@href]"):
            href = (anchor.attrib.get("href") or "").strip()
            if not href or href.startswith(self.policy.ignored_href_prefixes):
                continue

            next_url = urljoin(base_url, href)
            parsed = urlparse(next_url)
            if parsed.scheme not in self.policy.allowed_schemes:
                continue
            if not parsed.path.lower().endswith(".pdf"):
                continue

            cand_host = canonical_host(parsed.netloc)
            if not is_host_allowed(cand_host):
                continue

            norm = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
            if is_seen(norm):
                continue

            anchor_text = " ".join(anchor.xpath(".//text()").getall()).strip()
            if not anchor_text:
                anchor_text = (
                    anchor.attrib.get("aria-label") or anchor.attrib.get("title") or ""
                ).strip()

            in_footer = bool(anchor.xpath("ancestor::footer"))
            in_nav = bool(anchor.xpath("ancestor::nav or ancestor::header"))

            score = score_pdf_link(
                url=norm,
                anchor_text=anchor_text,
                in_footer=in_footer,
                in_nav=in_nav,
                allowed_langs=allowed_langs,
            )
            if score <= 0:
                continue

            prev = best.get(norm)
            if prev is None or score > prev.score:
                best[norm] = PdfLinkCandidate(url=norm, score=score, anchor_text=anchor_text[:120])

        return sorted(best.values(), key=lambda c: c.score, reverse=True)