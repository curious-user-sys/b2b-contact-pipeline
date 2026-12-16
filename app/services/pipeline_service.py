from collections.abc import AsyncGenerator, Callable
from urllib.parse import urlparse

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.database import AsyncSessionLocal, build_async_engine_and_sessionmaker
from app.repositories.contact_repo import ContactRepository
from app.schemas import CrawlJobDTO, ExportRowDTO
from app.services.url_utils import canonical_host


class ContactPipelineService:
    """Asenkron oturum (AsyncSession) yaşam döngüsünü yönetir ve DB katmanını dışarıdan izole eder."""

    def __init__(
        self,
        session_factory: Callable[[], AsyncSession] = AsyncSessionLocal,
        owned_engine: AsyncEngine | None = None,
        repository_factory: Callable[[AsyncSession], ContactRepository] = ContactRepository,
    ) -> None:
        self._session_factory = session_factory
        self._owned_engine = owned_engine
        self._repository_factory = repository_factory

    @classmethod
    def create_isolated(cls, pool_size: int = 2) -> "ContactPipelineService":
        engine, factory = build_async_engine_and_sessionmaker(pool_size=pool_size)
        return cls(session_factory=factory, owned_engine=engine)

    async def aclose(self) -> None:
        if self._owned_engine is not None:
            await self._owned_engine.dispose()
            self._owned_engine = None

    async def __aenter__(self) -> "ContactPipelineService":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.aclose()

    async def enqueue_company(
        self, url: str, company_name: str | None = None, country_code: str | None = None
    ) -> tuple[int, int | None]:
        clean_url = url.strip()
        domain = canonical_host(urlparse(clean_url).netloc)
        async with self._session_factory() as session:
            repo = self._repository_factory(session)
            company_id = await repo.upsert_company(
                name=company_name or domain,
                domain=domain,
                website=clean_url,
                country_code=country_code,
            )
            job_id = await repo.enqueue_crawl_job(
                company_id=company_id, target_url=clean_url, status="pending"
            )
            await session.commit()
            return company_id, job_id

    async def start_company_crawl(
        self, url: str, company_name: str | None = None, country_code: str | None = None
    ) -> CrawlJobDTO:
        clean_url = url.strip()
        domain = canonical_host(urlparse(clean_url).netloc)
        async with self._session_factory() as session:
            repo = self._repository_factory(session)
            company_id = await repo.upsert_company(
                name=company_name or domain,
                domain=domain,
                website=clean_url,
                country_code=country_code,
            )
            job_id = await repo.enqueue_crawl_job(
                company_id=company_id, target_url=clean_url, status="running"
            )
            await session.commit()
            return CrawlJobDTO(
                job_id=job_id or 0,
                company_id=company_id,
                company_name=company_name or domain,
                domain=domain,
                target_url=clean_url,
                country_code=country_code.upper()[:2] if country_code else None,
            )

    async def claim_pending_jobs(self, batch_size: int = 5) -> list[CrawlJobDTO]:
        async with self._session_factory() as session:
            repo = self._repository_factory(session)
            jobs = await repo.claim_pending_jobs(batch_size=batch_size)
            await session.commit()
            return jobs

    async def get_jobs_by_ids(self, job_ids: list[int]) -> list[CrawlJobDTO]:
        async with self._session_factory() as session:
            return await self._repository_factory(session).get_jobs_by_ids(job_ids)

    async def save_contact_point(
        self,
        company_id: int,
        source_url: str,
        page_type: str,
        point_type: str,
        raw_value: str,
        normalized_value: str,
        extraction_method: str,
        confidence: float,
    ) -> int:
        async with self._session_factory() as session:
            repo = self._repository_factory(session)
            cp_id = await repo.upsert_contact_point(
                company_id=company_id,
                point_type=point_type,
                raw_value=raw_value,
                normalized_value=normalized_value,
            )
            repo.add_evidence(
                company_id=company_id,
                contact_point_id=cp_id,
                source_url=source_url,
                source_type=page_type,
                extraction_method=extraction_method,
                raw_value=raw_value,
                confidence=confidence,
            )
            await session.commit()
            return cp_id

    async def save_person(
        self,
        company_id: int,
        source_url: str,
        page_type: str,
        full_name: str,
        normalized_name: str,
        job_title: str | None,
        department: str | None,
        profile_url: str | None,
        extraction_method: str,
        raw_value: str,
        confidence: float,
    ) -> int:
        async with self._session_factory() as session:
            repo = self._repository_factory(session)
            contact_id = await repo.upsert_contact(
                company_id=company_id,
                full_name=full_name,
                normalized_name=normalized_name,
                job_title=job_title,
                department=department,
                profile_url=profile_url,
            )
            repo.add_evidence(
                company_id=company_id,
                contact_id=contact_id,
                source_url=source_url,
                source_type=page_type,
                extraction_method=extraction_method,
                raw_value=raw_value,
                confidence=confidence,
            )
            await session.commit()
            return contact_id

    async def complete_company_crawl(
        self, job_id: int, status: str = "completed", error_message: str | None = None
    ) -> None:
        if not job_id:
            return
        async with self._session_factory() as session:
            await self._repository_factory(session).finish_crawl_job(
                job_id=job_id, status=status, error_message=error_message
            )
            await session.commit()

    async def iter_export_rows(
        self, batch_size: int = 1000
    ) -> AsyncGenerator[ExportRowDTO, None]:
        async with self._session_factory() as session:
            repo = self._repository_factory(session)
            async for row in repo.iter_export_rows(batch_size=batch_size):
                yield row