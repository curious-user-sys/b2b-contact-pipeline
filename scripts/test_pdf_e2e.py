import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

from app.services.pdf_ingest import ingest_pdf_files
from app.services.pdf_parser import PdfParseConfig

SAMPLE_REPORT_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <style>
    body { font-family: Arial, sans-serif; margin: 36px; color: #111; line-height: 1.45; }
    h1 { font-size: 22px; border-bottom: 2px solid #222; padding-bottom: 6px; }
    h2 { font-size: 16px; margin-top: 24px; color: #1f3a5f; }
    table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 13px; }
    th, td { border: 1px solid #333; padding: 6px 8px; text-align: left; }
    th { background-color: #f0f3f7; }
    ul { margin-top: 8px; }
  </style>
</head>
<body>
  <h1>Acme Industrial GmbH — Annual Report &amp; Product Catalog 2026</h1>

  <h2>Board of Directors</h2>
  <p>Geschäftsführer: Dr. Lukas Meyer und Clara Klein (Finanzen)</p>
  <table>
    <thead>
      <tr><th>Name</th><th>Position</th></tr>
    </thead>
    <tbody>
      <tr><td>Markus Weber</td><td>Chief Executive Officer</td></tr>
      <tr><td>Anna Schmidt</td><td>Chief Technology Officer</td></tr>
    </tbody>
  </table>

  <h2>Product Portfolio</h2>
  <ul>
    <li><strong>AX-400 Hydraulic Valve</strong> - High pressure industrial valve</li>
    <li><strong>BX-900 Servo Pump</strong>: Compact variable displacement pump</li>
  </ul>

  <table>
    <thead>
      <tr><th>Product</th><th>SKU</th><th>Category</th><th>Description</th></tr>
    </thead>
    <tbody>
      <tr><td>HydroMax 500</td><td>HM-500</td><td>Pumps</td><td>Heavy-duty axial piston pump</td></tr>
      <tr><td>ThermoGuard Pro</td><td>TG-210</td><td>Sensors</td><td>Digital industrial temperature sensor</td></tr>
    </tbody>
  </table>

  <h2>Contact &amp; Impressum</h2>
  <p>E-Mail: sales@acme-industrial.de</p>
  <p>Tel: +49 30 9876543</p>
  <p>WhatsApp: +49 170 1234567</p>
</body>
</html>
"""


async def generate_sample_pdf(output_path: Path) -> Path:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.set_content(SAMPLE_REPORT_HTML, wait_until="load")
        await page.pdf(path=str(output_path), format="A4", print_background=True)
        await browser.close()
    return output_path


async def main() -> None:
    pdf_path = Path("exports/sample_catalog_2026.pdf")
    dump_dir = Path("exports/pdf_dumps")
    products_jsonl = Path("exports/test_b2b_products.jsonl")
    if products_jsonl.exists():
        products_jsonl.unlink()

    await generate_sample_pdf(pdf_path)
    print(f"[OK] Örnek PDF oluşturuldu: {pdf_path} ({pdf_path.stat().st_size} byte)")

    summary = await ingest_pdf_files(
        files=[pdf_path],
        domain="acme-industrial.de",
        company_name="Acme Industrial GmbH",
        country_code="DE",
        config=PdfParseConfig(ocr_mode="auto"),
        engine_name="docling",
        save_to_db=False,
        products_jsonl=products_jsonl,
        dump_dir=dump_dir,
    )
    print(f"\n[SUMMARY] {summary}")

    assert summary["contact_points"] >= 3, f"Beklenen >=3 iletişim noktası: {summary}"
    assert summary["people"] >= 2, f"Beklenen >=2 yönetici: {summary}"
    assert summary["products"] >= 2, f"Beklenen >=2 ürün: {summary}"

    md_file = dump_dir / f"{pdf_path.stem}.md"
    print(f"\n--- DOCLING MARKDOWN ({md_file}) ---")
    print(md_file.read_text(encoding="utf-8")[:1200])

    print(f"\n--- ÇIKARILAN ÜRÜNLER ({products_jsonl}) ---")
    for line in products_jsonl.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        print(f"  -> {row['name']} | SKU={row['sku_code']} | Kat={row['category']} ({row['extraction_method']})")

    print("\n[OK] Gerçek PDF + Docling uçtan uca testi geçti!")


if __name__ == "__main__":
    asyncio.run(main())