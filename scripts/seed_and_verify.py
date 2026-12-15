import asyncio
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload

from app.database import AsyncSessionLocal, dispose_engine
from app.models.entities import Company, Contact, ContactPoint, CrawlJob, Evidence


async def run_seed() -> None:
    async with AsyncSessionLocal() as session:
        existing = await session.scalar(
            select(Company).where(Company.domain == "abctech.example.com")
        )
        if existing:
            await session.delete(existing)
            await session.commit()

        company = Company(
            name="ABC Technologies",
            country_code="DE",
            website="https://abctech.example.com",
            domain="abctech.example.com",
        )
        session.add(company)
        await session.flush()

        job = CrawlJob(
            company_id=company.id,
            target_url="https://abctech.example.com/impressum",
            status="completed",
            attempts=1,
        )

        contact = Contact(
            company_id=company.id,
            full_name="Markus Weber",
            normalized_name="markus weber",
            job_title="Managing Director",
            department="Executive",
            profile_url="https://abctech.example.com/team",
        )
        session.add(contact)
        await session.flush()

        personal_email = ContactPoint(
            company_id=company.id,
            contact_id=contact.id,
            type="email",
            value="M.Weber@abctech.example.com",
            normalized_value="m.weber@abctech.example.com",
            is_primary=True,
            verification_status="discovered",
        )
        switchboard_phone = ContactPoint(
            company_id=company.id,
            contact_id=None,
            type="phone",
            value="+49 30 1234567",
            normalized_value="+49301234567",
            is_primary=False,
            verification_status="discovered",
        )
        session.add_all([job, personal_email, switchboard_phone])
        await session.flush()

        evidence = Evidence(
            company_id=company.id,
            contact_id=contact.id,
            contact_point_id=personal_email.id,
            source_url="https://abctech.example.com/impressum",
            source_type="website",
            extraction_method="manual_seed",
            raw_value="Geschäftsführer: Markus Weber (m.weber@abctech.example.com)",
            confidence=Decimal("0.980"),
        )
        session.add(evidence)
        await session.commit()

    async with AsyncSessionLocal() as session:
        saved = await session.scalar(
            select(Company)
            .options(
                selectinload(Company.contacts),
                selectinload(Company.contact_points),
                selectinload(Company.evidences),
                selectinload(Company.crawl_jobs),
            )
            .where(Company.domain == "abctech.example.com")
        )
        print(f"[OK] Şirket: {saved.name} ({saved.country_code}) - Domain: {saved.domain}")
        print(f"[OK] Kişiler: {[(c.full_name, c.job_title) for c in saved.contacts]}")
        print(
            f"[OK] İletişim Noktaları: "
            f"{[(cp.type, cp.normalized_value, cp.contact_id) for cp in saved.contact_points]}"
        )
        print(
            f"[OK] Kanıt: {len(saved.evidences)} kayıt | "
            f"Crawl İşi Durumu: {saved.crawl_jobs[0].status}"
        )

    async with AsyncSessionLocal() as session:
        comp = await session.scalar(
            select(Company).where(Company.domain == "abctech.example.com")
        )
        duplicate_cp = ContactPoint(
            company_id=comp.id,
            contact_id=None,
            type="email",
            value="m.weber@abctech.example.com",
            normalized_value="m.weber@abctech.example.com",
        )
        session.add(duplicate_cp)
        try:
            await session.commit()
            print("[HATA] UniqueConstraint çalışmadı!")
        except IntegrityError:
            await session.rollback()
            print("[OK] UniqueConstraint tekrarlanan e-posta kaydını başarıyla engelledi.")


async def main() -> None:
    try:
        await run_seed()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
