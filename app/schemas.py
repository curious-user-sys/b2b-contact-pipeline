from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class RawDocument:
    """Parser katmanına giren ham kaynak temsili (HTML, düz metin veya PDF gibi binary dokümanlar)."""

    url: str
    country_code: str | None = None
    content_type: str = "text/html"
    html: str | None = None
    text: str | None = None
    raw_bytes: bytes | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class PageDocument:
    """Stratejilerin tükettiği normalize edilmiş doküman temsili."""

    url: str
    country_code: str | None = None
    html: str | None = None
    visible_text: str = ""
    links: list[str] = field(default_factory=list)
    content_type: str = "text/html"
    source_kind: str = "html"
    raw_bytes: bytes | None = None
    json_ld_blocks: tuple[Any, ...] = ()
    main_text_lines: tuple[str, ...] = ()
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExtractedContactPointDTO:
    point_type: str
    raw_value: str
    normalized_value: str
    extraction_method: str
    confidence: float


@dataclass(frozen=True)
class ExtractedPersonDTO:
    full_name: str
    normalized_name: str
    job_title: str | None = None
    department: str | None = None
    profile_url: str | None = None
    extraction_method: str = "json_ld"
    raw_value: str = ""
    confidence: float = 0.92


@dataclass(frozen=True)
class ExtractedProductDTO:
    name: str
    normalized_name: str
    category: str | None = None
    sku_code: str | None = None
    description: str | None = None
    extraction_method: str = "pdf_catalog"
    raw_value: str = ""
    confidence: float = 0.80


@dataclass(frozen=True)
class PageExtractionResultDTO:
    contact_points: list[ExtractedContactPointDTO] = field(default_factory=list)
    people: list[ExtractedPersonDTO] = field(default_factory=list)
    products: list[ExtractedProductDTO] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CrawlJobDTO:
    job_id: int
    company_id: int
    company_name: str
    domain: str
    target_url: str
    country_code: str | None = None


@dataclass(frozen=True)
class ExportRowDTO:
    company_name: str
    domain: str
    country_code: str
    full_name: str
    job_title: str
    department: str
    contact_type: str
    value: str
    verification_status: str
    fetched_at: datetime | None


@dataclass(frozen=True)
class VerificationResultDTO:
    email: str
    status: str
    provider: str
    raw_response: str = ""


@dataclass(frozen=True)
class MobileEnrichmentResultDTO:
    phone_e164: str
    provider: str
    confidence: float = 0.90
    raw_response: str = ""