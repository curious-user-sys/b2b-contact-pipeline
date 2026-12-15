from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class PageDocument:
    url: str
    country_code: str | None = None
    html: str | None = None
    visible_text: str = ""
    links: list[str] = field(default_factory=list)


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
class PageExtractionResultDTO:
    contact_points: list[ExtractedContactPointDTO] = field(default_factory=list)
    people: list[ExtractedPersonDTO] = field(default_factory=list)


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
