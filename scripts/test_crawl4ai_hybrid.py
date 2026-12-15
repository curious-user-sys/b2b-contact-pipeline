import asyncio
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from sqlalchemy import delete, select
from sqlalchemy.orm import selectinload

from app.database import AsyncSessionLocal, dispose_engine
from app.models.entities import Company
from app.services.js_detector import resolve_crawl_mode

SPA_SITE_1_PAGES = {
    "/": """
    <html><head><title>SPA Fallback Corp</title></head>
    <body>
      <div id="root"></div>
      <noscript>Please enable JavaScript to view this site.</noscript>
      <script>
        const ld = document.createElement("script");
        ld.type = "application/ld+json";
        ld.textContent = JSON.stringify({
          "@context": "https://schema.org",
          "@type": "Person",
          "name": "Lukas Meyer",
          "jobTitle": "CEO"
        });
        document.head.appendChild(ld);
        document.getElementById("root").innerHTML =
          '<h1>SPA Fallback Corp</h1><a href="/contact">Kontakt</a>';
      </script>
    </body></html>
    """,
    "/contact": """
    <html><head><title>Kontakt</title></head>
    <body>
      <div id="app"></div>
      <noscript>JavaScript is required.</noscript>
      <script>
        document.getElementById("app").innerHTML =
          '<p>E-Mail: <a href="mailto:l.meyer@spa-fallback.de">l.meyer@spa-fallback.de</a></p>' +
          '<p>Tel.: +49 30 5556677</p>';
      </script>
    </body></html>
    """,
}

SPA_SITE_2_PAGES = {
    "/": """
    <html><head><title>Direct JS Ltd</title></head>
    <body>
      <div id="root"></div>
      <script>
        const ld = document.createElement("script");
        ld.type = "application/ld+json";
        ld.textContent = JSON.stringify({
          "@context": "https://schema.org",
          "@type": "Person",
          "name": "Mert Demir",
          "jobTitle": "Head of Sales"
        });
        document.head.appendChild(ld);
        document.getElementById("root").innerHTML =
          '<h1>Direct JS Ltd</h1><a href="/iletisim">İletişim</a>';
      </script>
    </body></html>
    """,
    "/iletisim": """
    <html><head><title>İletişim</title></head>
    <body>
      <div id="root"></div>
      <script>
        document.getElementById("root").innerHTML =
          '<p>WhatsApp Hattı: 0533 444 55 66</p>' +
          '<p>sales@direct-js-test.com.tr</p>';
      </script>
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


async def _cleanup() -> None:
    async with AsyncSessionLocal() as session:
        await session.execute(
            delete(Company).where(Company.domain.in_(["127.0.0.1:8771", "127.0.0.1:8772"]))
        )
        await session.commit()


async def _fetch_company(domain: str) -> Company | None:
    async with AsyncSessionLocal() as session:
        return await session.scalar(
            select(Company)
            .options(
                selectinload(Company.contacts),
                selectinload(Company.contact_points),
                selectinload(Company.crawl_jobs),
            )
            .where(Company.domain == domain)
        )


def _run_spider(url: str, name: str, country_code: str, crawl_mode: str) -> None:
    subprocess.run(
        [
            sys.executable,
            "-m",
            "scrapy",
            "crawl",
            "company_site",
            "-a",
            f"url={url}",
            "-a",
            f"company_name={name}",
            "-a",
            f"country_code={country_code}",
            "-a",
            f"crawl_mode={crawl_mode}",
        ],
        check=True,
    )


def main() -> None:
    # 1. Domain modu çözümleme doğrulaması
    assert resolve_crawl_mode("myshop.wixsite.com", "auto") == "crawl4ai"
    assert resolve_crawl_mode("normal-company.de", "auto") == "auto"
    assert resolve_crawl_mode("myshop.wixsite.com", "scrapy") == "scrapy"
    assert resolve_crawl_mode("normal-company.de", "crawl4ai") == "crawl4ai"
    print("[OK 1/4] Domain bazlı crawl_mode çözümlemesi geçti.")

    asyncio.run(_cleanup())

    srv1 = HTTPServer(("127.0.0.1", 8771), _make_handler(SPA_SITE_1_PAGES))
    srv2 = HTTPServer(("127.0.0.1", 8772), _make_handler(SPA_SITE_2_PAGES))
    threading.Thread(target=srv1.serve_forever, daemon=True).start()
    threading.Thread(target=srv2.serve_forever, daemon=True).start()

    try:
        # 2. Yalnızca Scrapy modu -> JS içeriğini görmemeli
        _run_spider("http://127.0.0.1:8771", "SPA Fallback Corp", "DE", "scrapy")
        c1_scrapy = asyncio.run(_fetch_company("127.0.0.1:8771"))
        assert len(c1_scrapy.contacts) == 0 and len(c1_scrapy.contact_points) == 0
        print("[OK 2/4] crawl_mode=scrapy JS/SPA içeriğine fallback tetiklemedi (0 kayıt).")

        # 3. Auto fallback modu -> Boş kabuğu algılayıp Crawl4AI ile doldurmalı
        _run_spider("http://127.0.0.1:8771", "SPA Fallback Corp", "DE", "auto")
        c1_auto = asyncio.run(_fetch_company("127.0.0.1:8771"))
        assert any(ct.full_name == "Lukas Meyer" for ct in c1_auto.contacts)
        assert {cp.normalized_value for cp in c1_auto.contact_points} >= {
            "l.meyer@spa-fallback.de",
            "+49305556677",
        }
        assert c1_auto.crawl_jobs[-1].status == "completed"
        print("[OK 3/4] crawl_mode=auto boş SPA kabuğunu yakalayıp Crawl4AI fallback ile çözdü.")

        # 4. Doğrudan crawl4ai modu -> Scrapy HTTP adımını atlayarak taramalı
        _run_spider("http://127.0.0.1:8772", "Direct JS Ltd", "TR", "crawl4ai")
        c2_direct = asyncio.run(_fetch_company("127.0.0.1:8772"))
        assert any(ct.full_name == "Mert Demir" for ct in c2_direct.contacts)
        assert {cp.normalized_value for cp in c2_direct.contact_points} >= {
            "+905334445566",
            "sales@direct-js-test.com.tr",
        }
        assert c2_direct.crawl_jobs[-1].status == "completed"
        print("[OK 4/4] crawl_mode=crawl4ai doğrudan tarayıcı modunda çalıştı ve DB'ye kaydetti.")
    finally:
        srv1.shutdown()
        srv2.shutdown()
        asyncio.run(dispose_engine())


if __name__ == "__main__":
    main()
