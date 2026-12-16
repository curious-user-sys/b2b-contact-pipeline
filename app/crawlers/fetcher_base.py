from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class RenderedPageResult:
    url: str
    html: str = ""
    success: bool = False
    error: str | None = None
    status_code: int | None = None
    duration_s: float = 0.0
    content_type: str = "text/html"
    raw_bytes: bytes | None = None


class PageFetcher(ABC):
    """JS render veya alternatif harici indirme istemcileri için soyut arayüz."""

    @abstractmethod
    async def start(self) -> None:
        raise NotImplementedError

    @abstractmethod
    async def fetch(self, url: str) -> RenderedPageResult:
        raise NotImplementedError

    @abstractmethod
    async def aclose(self) -> None:
        raise NotImplementedError