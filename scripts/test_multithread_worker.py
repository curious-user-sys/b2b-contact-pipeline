import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.crawlers.worker import run_threaded_workers
from app.database import AsyncSessionLocal, dispose_engine
from app.models.entities import Company
from app.services.pipeline_service import ContactPipelineService

MOCK_SITES = [
    (
        8765,
        "Alpha DE GmbH",
        "DE",
        "Markus Weber",
        "m.weber@alpha-mt.de",
        "+49 30 1111111",
    ),
    (
        8766,
        "Beta TR A.S.",
        "TR",
        "Ayse Yilmaz",
        "ayse@beta-mt.com.tr",
        "0532 222 33 44",
    ),
    (
        8767,
        "Gamma UK Ltd",
        "GB",
        "John Carter",
        "j.carter@gamma-mt.co.uk",
        "+44 20 7946 0958",
    ),
    (
        8768,
        "Delta FR SAS",
        "FR",
        "Claire Moreau",
        "c.moreau@delta-mt.fr",
        "+33 1 42 68 53 00",
    ),
]


def _make_handler(company_name: str, person: str, email: str, phone: str):
    pages = {
        "/": f"""
        <html><head>
          <script type="application/ld+json">
          {{"@context":"https://schema.org","@type":"Person","name":"{person}","jobTitle":"Managing Director"}}
          </script>
        </head><body>
          <h1>{company_name}</h1>
          <a href="/contact">Contact</a>
        </body></html>
        """,
        "/contact": f"""
        <html><body>
          <p>E-Mail: <a href="mailto:{email}">{email}</a></p>
          <p>Tel.: {phone}</p>
        </body></html>
        """,
    }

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


async def _prepare_queue() -> None:
    domains = [f"127.0.0.1:{port}" for port, *_ in MOCK_SITES]
    async with AsyncSessionLocal() as session:
        await session.execute(delete(Company).where(Company.domain.in_(domains)))
        await session.commit()

    async with ContactPipelineService.create_isolated() as service:
        for port, name, cc, *_ in MOCK_SITES:
            await service.enqueue_company(f"http://127.0.0.1:{port}", name, cc)


async def _verify_results() -> None:
    domains = [f"127.0.0.1:{port}" for port, *_ in MOCK_SITES]
    async with AsyncSessionLocal() as session:
        companies = (
            await session.scalars(
                select(Company)
                .options(
                    selectinload(Company.contacts),
                    selectinload(Company.contact_points),
                    selectinload(Company.crawl_jobs),
                )
                .where(Company.domain.in_(domains))
            )
        ).all()

    by_domain = {c.domain: c for c in companies}
    assert len(by_domain) == 4, f"Beklenen 4 şirket, bulunan: {len(by_domain)}"

    for port, _, _, person, email, _ in MOCK_SITES:
        comp = by_domain[f"127.0.0.1:{port}"]
        assert comp.crawl_jobs[-1].status == "completed", f"{comp.domain} tamamlanmadı!"
        assert comp.crawl_jobs[-1].attempts == 1, f"{comp.domain} birden fazla kez alındı!"
        assert any(ct.full_name == person for ct in comp.contacts), f"{person} bulunamadı!"
        assert any(cp.normalized_value == email for cp in comp.contact_points), f"{email} bulunamadı!"

    await dispose_engine()


def main() -> None:
    asyncio.run(_prepare_queue())

    servers = []
    for port, name, _, person, email, phone in MOCK_SITES:
        srv = HTTPServer(("127.0.0.1", port), _make_handler(name, person, email, phone))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)

    try:
        summary = run_threaded_workers(workers=2, batch_size=1, poll=False)
        print(f"\n[SUMMARY] {summary}")
        assert summary["total_claimed_jobs"] == 4
        assert summary["total_failed_batches"] == 0
        assert all(w["claimed_jobs"] >= 1 for w in summary["per_worker"]), "Her iki worker da iş almalıydı!"
    finally:
        for srv in servers:
            srv.shutdown()

    asyncio.run(_verify_results())
    print("[OK] 2 paralel thread, 4 şirketi çakışmadan (attempts=1) ve Redis/Celery olmadan tamamladı!")


if __name__ == "__main__":
    main()
