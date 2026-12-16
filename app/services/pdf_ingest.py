import argparse
import asyncio
import json
from pathlib import Path

from app.exports.product_jsonl import ProductJsonlSink
from app.schemas import RawDocument
from app.services.extractor_service import ContactExtractorService
from app.services.pdf_parser import DoclingPdfEngine, PdfDocumentParser, PdfParseConfig, PdfPlumberEngine
from app.services.pipeline_service import ContactPipelineService
from app.services.url_utils import canonical_host


async def ingest_pdf_files(
    *,
    files: list[Path],
    domain: str,
    company_name: str | None = None,
    country_code: str | None = None,
    config: PdfParseConfig | None = None,
    engine_name: str = "docling",
    save_to_db: bool = True,
    products_jsonl: Path = Path("exports/b2b_products.jsonl"),
    dump_dir: Path | None = None,
) -> dict[str, int]:
    cfg = config or PdfParseConfig()
    engine = PdfPlumberEngine() if engine_name == "pdfplumber" else DoclingPdfEngine()
    pdf_parser = PdfDocumentParser(engine=engine, config=cfg)

    extractor = ContactExtractorService()
    extractor.parser_registry.register(pdf_parser, prepend=True)
    product_sink = ProductJsonlSink(products_jsonl)

    clean_domain = canonical_host(domain)
    totals = {"files": 0, "contact_points": 0, "people": 0, "products": 0, "warnings": 0}

    service = ContactPipelineService.create_isolated() if save_to_db else None
    try:
        company_id: int | None = None
        if service is not None:
            company_id, _ = await service.enqueue_company(
                url=f"https://{clean_domain}",
                company_name=company_name or clean_domain,
                country_code=country_code,
            )

        for pdf_path in files:
            raw = RawDocument(
                url=f"file://{pdf_path.resolve()}",
                country_code=country_code,
                content_type="application/pdf",
                metadata={"file_path": str(pdf_path.resolve()), "pdf_config": cfg},
            )
            doc = await asyncio.to_thread(extractor.parser_registry.parse, raw)
            result = extractor.extract_from_document(doc)

            if dump_dir is not None:
                dump_dir.mkdir(parents=True, exist_ok=True)
                (dump_dir / f"{pdf_path.stem}.md").write_text(doc.visible_text, encoding="utf-8")
                if doc.metadata.get("docling_json") is not None:
                    (dump_dir / f"{pdf_path.stem}.json").write_text(
                        json.dumps(doc.metadata["docling_json"], ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )

            for warn in result.warnings:
                print(f"[PDF-WARN] {pdf_path.name}: {warn}")
                totals["warnings"] += 1

            if service is not None and company_id is not None:
                for cp in result.contact_points:
                    await service.save_contact_point(
                        company_id=company_id,
                        source_url=raw.url,
                        page_type="pdf_document",
                        point_type=cp.point_type,
                        raw_value=cp.raw_value,
                        normalized_value=cp.normalized_value,
                        extraction_method=cp.extraction_method,
                        confidence=cp.confidence,
                    )
                for person in result.people:
                    await service.save_person(
                        company_id=company_id,
                        source_url=raw.url,
                        page_type="pdf_document",
                        full_name=person.full_name,
                        normalized_name=person.normalized_name,
                        job_title=person.job_title,
                        department=person.department,
                        profile_url=person.profile_url,
                        extraction_method=person.extraction_method,
                        raw_value=person.raw_value,
                        confidence=person.confidence,
                    )

            for prod in result.products:
                product_sink.write(
                    company_id=company_id,
                    domain=clean_domain,
                    source_url=raw.url,
                    name=prod.name,
                    normalized_name=prod.normalized_name,
                    category=prod.category,
                    sku_code=prod.sku_code,
                    description=prod.description,
                    extraction_method=prod.extraction_method,
                    raw_value=prod.raw_value,
                    confidence=prod.confidence,
                )

            totals["files"] += 1
            totals["contact_points"] += len(result.contact_points)
            totals["people"] += len(result.people)
            totals["products"] += len(result.products)
            print(
                f"[PDF-INGEST] {pdf_path.name} ({doc.metadata.get('pdf_engine')}, "
                f"sayfa={len(doc.metadata.get('parsed_pages', []))}/{doc.metadata.get('page_count', 0)}) -> "
                f"iletişim={len(result.contact_points)}, kişi={len(result.people)}, ürün={len(result.products)}"
            )
    finally:
        if service is not None:
            await service.aclose()

    return totals


def main() -> None:
    parser = argparse.ArgumentParser(description="Docling/pdfplumber Sicil & Katalog PDF Ayrıştırıcı")
    parser.add_argument("target", help="PDF dosyası veya PDF klasörü yolu")
    parser.add_argument("--domain", required=True, help="Şirket domaini (ör. acme.de)")
    parser.add_argument("--company-name", default=None, help="Şirket adı")
    parser.add_argument("--country-code", default=None, help="Ülke kodu (DE, TR, ...)")
    parser.add_argument("--engine", choices=("docling", "pdfplumber"), default="docling")
    parser.add_argument("--ocr-mode", choices=("auto", "force", "off"), default="auto")
    parser.add_argument("--full-pdf", action="store_true", help="Büyük PDF'lerde tüm sayfaları chunk'layarak tara")
    parser.add_argument("--max-auto-pages", type=int, default=30)
    parser.add_argument("--no-db", action="store_true", help="DB'ye yazmadan yalnızca çıkarım & JSONL/Markdown üret")
    parser.add_argument("--dump-dir", default=None, help="Temiz Markdown/JSON çıktı klasörü")
    parser.add_argument("--products-jsonl", default="exports/b2b_products.jsonl")
    args = parser.parse_args()

    target_path = Path(args.target)
    if target_path.is_dir():
        files = sorted(target_path.glob("*.pdf"))
    elif target_path.is_file():
        files = [target_path]
    else:
        raise FileNotFoundError(f"Hedef bulunamadı: {target_path}")

    cfg = PdfParseConfig(
        full_parse=args.full_pdf,
        max_auto_pages=args.max_auto_pages,
        ocr_mode=args.ocr_mode,
    )
    summary = asyncio.run(
        ingest_pdf_files(
            files=files,
            domain=args.domain,
            company_name=args.company_name,
            country_code=args.country_code,
            config=cfg,
            engine_name=args.engine,
            save_to_db=not args.no_db,
            products_jsonl=Path(args.products_jsonl),
            dump_dir=Path(args.dump_dir) if args.dump_dir else None,
        )
    )
    print(f"[PDF-INGEST] Özet: {summary}")


if __name__ == "__main__":
    main()