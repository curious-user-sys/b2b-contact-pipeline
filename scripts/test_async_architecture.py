import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.crawlers.worker import run_worker_batch
from app.database import AsyncSessionLocal, dispose_engine
from app.exports.exporter import export_records
from app.models.entities import Company
from app.repositories.contact_repo import ContactRepository
from app.services.extractor_service import ContactExtractorService
from app.services.pipeline_service import ContactPipelineService

SITE_1_PAGES = {
    "/": """
    <html><head>
      <script type="application/ld+json">
      {"@context":"https://schema.org","@type":"Organization","name":"Alpha GmbH",
       "founder":{"@type":"Person","name":"Markus Weber","jobTitle":"Managing Director"}}
      </script>
    </head><body>
      <a href="/impressum">Impressum</a>
    </body></html>
    """,
    "/impressum": """
    <html><body>
      <p>E-Mail: <a href="mailto:m.weber@alpha-test.de">m.weber@alpha-test.de</a></p>
      <p>Tel.: +49 30 9876543</p>
    </body></html>
    """,
}

SITE_2_PAGES = {
    "/": """
    <html><head>
      <script type="application/ld+json">
      {"@context":"https://schema.org","@type":"Person","name":"Ayse Yilmaz","jobTitle":"CTO"}
      </script>
    </head><body>
      <a href="/iletisim">İletişim</a>
    </body></html>
    """,
    "/iletisim": """
    <html><body>
      <p>WhatsApp Hattı: 0532 111 22 33</p>
      <p>info@beta-test.com.tr</p>
    </body></html>
    """,
}


def _make_handler(pages: dict[str, str]):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            html = pages.get(self.path)
            if html is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode("utf-8"))

        def log_message(self, format, *args):
            pass

    return Handler


async def run_all_tests() -> None:
    # 1. Saf Extractor + JSON-LD kişi testi
    extractor = ContactExtractorService()
    res = extractor.extract_all(
        url="http://127.0.0.1:8765/", country_code="DE", html=SITE_1_PAGES["/"]
    )
    assert len(res.people) == 1 and res.people[0].full_name == "Markus Weber"
    print("[OK 1/6] JSON-LD kişi çıkarım stratejisi geçti.")

    # Test şirketlerini temizle
    test_domains = ["127.0.0.1:8765", "127.0.0.1:8766", "skip-lock-a.test", "skip-lock-b.test"]
    async with AsyncSessionLocal() as session:
        await session.execute(delete(Company).where(Company.domain.in_(test_domains)))
        await session.commit()

    # 2. DI + Partial Unique Index testi
    service = ContactPipelineService(session_factory=AsyncSessionLocal)
    _, job_a1 = await service.enqueue_company("https://skip-lock-a.test", "Skip A", "DE")
    _, job_a2 = await service.enqueue_company("https://skip-lock-a.test", "Skip A", "DE")
    _, job_b1 = await service.enqueue_company("https://skip-lock-b.test", "Skip B", "TR")
    assert job_a1 is not None and job_a2 is None and job_b1 is not None
    print("[OK 2/6] Partial Unique Index aynı şirket için 2. aktif işi engelledi.")

    # 3. Eşzamanlı FOR UPDATE SKIP LOCKED testi (2 ayrı açık transaction)
    async with AsyncSessionLocal() as s1, AsyncSessionLocal() as s2:
        w1_jobs = await ContactRepository(s1).claim_pending_jobs(batch_size=1)
        w2_jobs = await ContactRepository(s2).claim_pending_jobs(batch_size=1)
        assert len(w1_jobs) == 1 and len(w2_jobs) == 1
        assert w1_jobs[0].job_id != w2_jobs[0].job_id
        await s1.rollback()
        await s2.rollback()
    # Skip-lock test şirketlerini temizle ki worker sadece yerel sunucuları alsın
    async with AsyncSessionLocal() as session:
        await session.execute(
            delete(Company).where(Company.domain.in_(["skip-lock-a.test", "skip-lock-b.test"]))
        )
        await session.commit()
    print("[OK 3/6] FOR UPDATE SKIP LOCKED ile 2 eşzamanlı worker farklı işleri çakışmadan aldı.")

    # 4. İki sahte yerel sunucu ayağa kaldır, kuyruğa ekle ve Worker + Async Scrapy çalıştır
    srv1 = HTTPServer(("127.0.0.1", 8765), _make_handler(SITE_1_PAGES))
    srv2 = HTTPServer(("127.0.0.1", 8766), _make_handler(SITE_2_PAGES))
    threading.Thread(target=srv1.serve_forever, daemon=True).start()
    threading.Thread(target=srv2.serve_forever, daemon=True).start()

    try:
        await service.enqueue_company("http://127.0.0.1:8765", "Alpha GmbH", "DE")
        await service.enqueue_company("http://127.0.0.1:8766", "Beta Teknoloji", "TR")
        worker_stats = await run_worker_batch(batch_size=5)
        assert worker_stats["claimed"] == 2 and worker_stats["status"] == 0
    finally:
        srv1.shutdown()
        srv2.shutdown()
    print(f"[OK 4/6] Multi-company Worker + Async Scrapy tamamlandı: {worker_stats}")

    # 5. Veritabanında contacts, contact_points ve crawl_jobs doğrulaması
    async with AsyncSessionLocal() as session:

        companies = (
            await session.scalars(
                select(Company)
                .options(
                    selectinload(Company.contacts),
                    selectinload(Company.contact_points),
                    selectinload(Company.crawl_jobs),
                )
                .where(Company.domain.in_(["127.0.0.1:8765", "127.0.0.1:8766"]))
            )
        ).all()

        by_domain = {c.domain: c for c in companies}
        alpha = by_domain["127.0.0.1:8765"]
        beta = by_domain["127.0.0.1:8766"]

        assert any(ct.full_name == "Markus Weber" for ct in alpha.contacts)
        assert {cp.normalized_value for cp in alpha.contact_points} >= {
            "m.weber@alpha-test.de",
            "+49309876543",
        }
        assert alpha.crawl_jobs[-1].status == "completed"

        assert any(ct.full_name == "Ayse Yilmaz" for ct in beta.contacts)
        assert {cp.normalized_value for cp in beta.contact_points} >= {
            "+905321112233",
            "info@beta-test.com.tr",
        }
        assert beta.crawl_jobs[-1].status == "completed"
    print("[OK 5/6] PostgreSQL contacts, contact_points ve completed crawl_jobs doğrulandı.")

    # 6. Streaming Exporter testi
    export_stats = await export_records()
    assert export_stats["exported_rows"] > 0
    print(f"[OK 6/6] Streaming Async Exporter geçti: {export_stats}")


async def main() -> None:
    try:
        await run_all_tests()
    finally:
        await dispose_engine()


if __name__ == "__main__":
    asyncio.run(main())
