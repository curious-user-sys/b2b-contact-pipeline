import asyncio
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.database import AsyncSessionLocal, dispose_engine
from app.models.entities import Company

PAGES = {
    "/": """
    <html><body>
      <h1>ABC Technologies GmbH</h1>
      <a href="/impressum">Impressum</a>
      <a href="/contact">Kontakt</a>
    </body></html>
    """,
    "/impressum": """
    <html><body>
      <h2>Impressum</h2>
      <p>Geschäftsführer: Markus Weber</p>
      <p>E-Mail: <a href="mailto:m.weber@abctech-live.de">m.weber@abctech-live.de</a></p>
      <p>Zentrale: <a href="tel:+49 30 9876543">+49 30 9876543</a></p>
    </body></html>
    """,
    "/contact": """
    <html><body>
      <h2>Kontakt</h2>
      <p>Vertrieb: sales@abctech-live.de</p>
      <a href="https://wa.me/491701234567">WhatsApp Business</a>
    </body></html>
    """,
}


class MockCompanyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        html = PAGES.get(self.path)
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


async def _verify_db() -> None:
    async with AsyncSessionLocal() as session:
        company = await session.scalar(
            select(Company)
            .options(
                selectinload(Company.contact_points),
                selectinload(Company.evidences),
                selectinload(Company.crawl_jobs),
            )
            .where(Company.domain == "127.0.0.1:8765")
        )
        print("\n--- POSTGRESQL SONUÇ DOĞRULAMA ---")
        print(f"Şirket: {company.name} | Ülke: {company.country_code}")
        for cp in company.contact_points:
            print(
                f"  -> [{cp.type.upper()}] {cp.normalized_value} "
                f"(Ham: {cp.value} | Durum: {cp.verification_status})"
            )
        print(f"Toplam Kanıt (Evidence) Kaydı: {len(company.evidences)}")
        print(f"CrawlJob Durumu: {company.crawl_jobs[-1].status}")
    await dispose_engine()


def main() -> None:
    server = HTTPServer(("127.0.0.1", 8765), MockCompanyHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        subprocess.run(
            [
                sys.executable,
                "-m",
                "scrapy",
                "crawl",
                "company_site",
                "-a",
                "company_name=ABC Technologies GmbH",
                "-a",
                "url=http://127.0.0.1:8765",
                "-a",
                "country_code=DE",
            ],
            check=True,
        )
    finally:
        server.shutdown()

    asyncio.run(_verify_db())


if __name__ == "__main__":
    main()
