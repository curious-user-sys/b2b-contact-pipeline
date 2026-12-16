from collections.abc import AsyncGenerator
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import and_, exists, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.models.entities import Company, Contact, ContactPoint, CrawlJob, Evidence
from app.schemas import CrawlJobDTO, ExportRowDTO


class ContactRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def upsert_company(
        self, name: str, domain: str, website: str, country_code: str | None = None
    ) -> int:
        cc = country_code.upper()[:2] if country_code else None
        stmt = (
            pg_insert(Company)
            .values(
                name=name.strip(),
                domain=domain.lower().strip(),
                website=website.strip(),
                country_code=cc,
            )
            .on_conflict_do_update(
                constraint="uq_companies_domain",
                set_={
                    "website": website.strip(),
                    "country_code": func.coalesce(Company.country_code, cc),
                },
            )
            .returning(Company.id)
        )
        company_id = await self.session.scalar(stmt)
        if company_id is None:
            raise RuntimeError(f"Company upsert kimlik döndürmedi: domain={domain}")
        return company_id

    async def enqueue_crawl_job(
        self, company_id: int, target_url: str, status: str = "pending"
    ) -> int | None:
        now = datetime.now(timezone.utc)
        stmt = (
            pg_insert(CrawlJob)
            .values(
                company_id=company_id,
                target_url=target_url.strip(),
                status=status,
                attempts=1 if status == "running" else 0,
                started_at=now if status == "running" else None,
            )
            .on_conflict_do_nothing(
                index_elements=[CrawlJob.company_id],
                index_where=text("status IN ('pending', 'running')"),
            )
            .returning(CrawlJob.id)
        )
        return await self.session.scalar(stmt)

    async def claim_pending_jobs(self, batch_size: int = 5) -> list[CrawlJobDTO]:
        now = datetime.now(timezone.utc)
        active_job = aliased(CrawlJob)
        stmt = (
            select(CrawlJob, Company)
            .join(Company, Company.id == CrawlJob.company_id)
            .where(
                or_(
                    CrawlJob.status == "pending",
                    and_(
                        CrawlJob.status == "failed",
                        CrawlJob.attempts < CrawlJob.max_attempts,
                        or_(CrawlJob.scheduled_at.is_(None), CrawlJob.scheduled_at <= now),
                        ~exists(
                            select(1).where(
                                active_job.company_id == CrawlJob.company_id,
                                active_job.status.in_(("pending", "running")),
                            )
                        ),
                    ),
                )
            )
            .order_by(CrawlJob.created_at.asc(), CrawlJob.id.asc())
            .limit(batch_size)
            .with_for_update(of=CrawlJob, skip_locked=True)
        )
        rows = (await self.session.execute(stmt)).all()
        claimed: list[CrawlJobDTO] = []
        # Aynı batch içinde bir şirkete ait birden fazla failed kayıt seçilirse
        # uq_crawl_jobs_active_company ihlalini önlemek için şirket başına yalnızca ilkini al.
        claimed_company_ids: set[int] = set()
        for job, company in rows:
            if company.id in claimed_company_ids:
                continue
            claimed_company_ids.add(company.id)
            job.status = "running"
            job.attempts += 1
            job.started_at = now
            job.error_message = None
            claimed.append(
                CrawlJobDTO(
                    job_id=job.id,
                    company_id=company.id,
                    company_name=company.name,
                    domain=company.domain or "",
                    target_url=job.target_url or company.website or "",
                    country_code=company.country_code,
                )
            )
        await self.session.flush()
        return claimed

    async def get_jobs_by_ids(self, job_ids: list[int]) -> list[CrawlJobDTO]:
        if not job_ids:
            return []
        stmt = (
            select(CrawlJob, Company)
            .join(Company, Company.id == CrawlJob.company_id)
            .where(CrawlJob.id.in_(job_ids))
            .order_by(CrawlJob.id.asc())
        )
        rows = (await self.session.execute(stmt)).all()
        return [
            CrawlJobDTO(
                job_id=job.id,
                company_id=company.id,
                company_name=company.name,
                domain=company.domain or "",
                target_url=job.target_url or company.website or "",
                country_code=company.country_code,
            )
            for job, company in rows
        ]

    async def finish_crawl_job(
        self, job_id: int, status: str = "completed", error_message: str | None = None
    ) -> None:
        job = await self.session.get(CrawlJob, job_id)
        if not job:
            return
        now = datetime.now(timezone.utc)
        job.status = status
        job.finished_at = now
        job.error_message = error_message
        if status == "failed" and job.attempts < job.max_attempts:
            delay_minutes = 15 * (2 ** max(job.attempts - 1, 0))
            job.scheduled_at = now + timedelta(minutes=delay_minutes)

    async def upsert_contact(
        self,
        company_id: int,
        full_name: str,
        normalized_name: str,
        job_title: str | None = None,
        department: str | None = None,
        profile_url: str | None = None,
    ) -> int:
        clean_name = full_name.strip()
        clean_title = job_title.strip() if job_title else None
        stmt = (
            pg_insert(Contact)
            .values(
                company_id=company_id,
                full_name=clean_name,
                normalized_name=normalized_name.strip(),
                job_title=clean_title,
                department=department.strip() if department else None,
                profile_url=profile_url.strip() if profile_url else None,
            )
            .on_conflict_do_nothing(constraint="uq_contacts_company_name_title")
            .returning(Contact.id)
        )
        contact_id = await self.session.scalar(stmt)
        if contact_id is None:
            title_cond = (
                Contact.job_title.is_(None)
                if clean_title is None
                else Contact.job_title == clean_title
            )
            contact_id = await self.session.scalar(
                select(Contact.id).where(
                    Contact.company_id == company_id,
                    Contact.full_name == clean_name,
                    title_cond,
                )
            )
        if contact_id is None:
            raise RuntimeError(f"Contact upsert kimlik döndürmedi: {clean_name}")
        return contact_id

    async def upsert_contact_point(
        self,
        company_id: int,
        point_type: str,
        raw_value: str,
        normalized_value: str,
        contact_id: int | None = None,
        is_primary: bool = False,
        verification_status: str = "discovered",
    ) -> int:
        stmt = (
            pg_insert(ContactPoint)
            .values(
                company_id=company_id,
                contact_id=contact_id,
                type=point_type,
                value=raw_value,
                normalized_value=normalized_value,
                is_primary=is_primary,
                verification_status=verification_status,
            )
            .on_conflict_do_nothing(constraint="uq_contact_points_company_type_value")
            .returning(ContactPoint.id)
        )
        cp_id = await self.session.scalar(stmt)
        if cp_id is None:
            cp_id = await self.session.scalar(
                select(ContactPoint.id).where(
                    ContactPoint.company_id == company_id,
                    ContactPoint.type == point_type,
                    ContactPoint.normalized_value == normalized_value,
                )
            )
        if cp_id is None:
            raise RuntimeError(f"ContactPoint upsert kimlik döndürmedi: {normalized_value}")
        return cp_id

    def add_evidence(
        self,
        company_id: int,
        source_url: str,
        source_type: str,
        extraction_method: str,
        raw_value: str,
        confidence: float,
        contact_id: int | None = None,
        contact_point_id: int | None = None,
    ) -> Evidence:
        ev = Evidence(
            company_id=company_id,
            contact_id=contact_id,
            contact_point_id=contact_point_id,
            source_url=source_url,
            source_type=source_type,
            extraction_method=extraction_method,
            raw_value=raw_value,
            confidence=Decimal(str(round(confidence, 3))),
        )
        self.session.add(ev)
        return ev

    async def iter_export_rows(
        self, batch_size: int = 1000
    ) -> AsyncGenerator[ExportRowDTO, None]:
        latest_ev = (
            select(
                Evidence.contact_point_id,
                func.max(Evidence.fetched_at).label("fetched_at"),
            )
            .group_by(Evidence.contact_point_id)
            .subquery()
        )
        stmt = (
            select(
                Company.name.label("company_name"),
                Company.domain.label("domain"),
                Company.country_code.label("country_code"),
                Contact.full_name.label("full_name"),
                Contact.job_title.label("job_title"),
                Contact.department.label("department"),
                ContactPoint.type.label("contact_type"),
                ContactPoint.normalized_value.label("value"),
                ContactPoint.verification_status.label("verification_status"),
                latest_ev.c.fetched_at.label("fetched_at"),
            )
            .join(ContactPoint, ContactPoint.company_id == Company.id)
            .outerjoin(Contact, Contact.id == ContactPoint.contact_id)
            .outerjoin(latest_ev, latest_ev.c.contact_point_id == ContactPoint.id)
            .order_by(Company.id.asc(), ContactPoint.id.asc())
            .execution_options(yield_per=batch_size)
        )
        stream = await self.session.stream(stmt)
        async for r in stream:
            yield ExportRowDTO(
                company_name=r.company_name,
                domain=r.domain or "",
                country_code=r.country_code or "",
                full_name=r.full_name or "",
                job_title=r.job_title or "",
                department=r.department or "",
                contact_type=r.contact_type,
                value=r.value,
                verification_status=r.verification_status,
                fetched_at=r.fetched_at,
            )