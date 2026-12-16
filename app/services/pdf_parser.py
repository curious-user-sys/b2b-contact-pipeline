from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import gc
from io import BytesIO
from pathlib import Path
import re
import tempfile
import threading
from typing import Any
from urllib.parse import urlparse

from app.schemas import PageDocument, RawDocument
from app.services.document_parsers import DocumentParser

TRIAGE_SIGNAL_RE = re.compile(
    r"(?:@|mailto:|tel(?:efon)?|phone|fax|whatsapp|impressum|imprint|"
    r"geschäftsführer|vorstand|managing\s+director|board\s+of\s+directors|"
    r"yönetim\s+kurulu|genel\s+müdür|executive|leadership|ceo|cto|cfo|"
    r"product(?:s|\s+range|\s+list)?|ürün(?:ler)?|produkt(?:e)?|catalog|katalog|sku|model)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class PdfParseConfig:
    """Büyük PDF, disk/RAM eşiği, parçalı sayfa tarama ve hedefli OCR ayarları."""

    spool_to_disk_threshold_bytes: int = 10 * 1024 * 1024  # 10 MB üstü RAM yerine geçici diskten okunur
    max_auto_pages: int = 30  # Otomatik taramada Docling'e gönderilecek üst sayfa bütçesi
    chunk_pages: int = 8  # Her Docling convert çağrısında işlenecek sayfa bloğu (RAM koruması)
    head_pages: int = 8  # Büyük PDF'te her zaman alınacak ilk sayfalar (kapak, içindekiler, yönetim)
    tail_pages: int = 5  # Büyük PDF'te her zaman alınacak son sayfalar (iletişim, künye, arka kapak)
    full_parse: bool = False  # True ise max_auto_pages sınırı uygulanmadan tüm sayfalar chunk'lanarak okunur
    ocr_mode: str = "auto"  # "auto" (yalnızca gömülü resim/taranmış alanlara OCR), "force", "off"
    bitmap_area_threshold: float = 0.05  # Sayfa alanının %5+ kadarını kaplayan resimlere OCR uygula
    do_table_structure: bool = True
    document_timeout_s: float = 180.0


@dataclass(frozen=True)
class PdfParseOutput:
    markdown: str
    lines: tuple[str, ...]
    tables: tuple[list[list[str]], ...] = ()
    docling_json: dict[str, Any] | None = None
    page_count: int = 0
    parsed_pages: tuple[int, ...] = ()
    partial_parse: bool = False
    engine_name: str = "docling"
    warnings: tuple[str, ...] = ()


def compress_page_numbers(pages: list[int], chunk_size: int = 15) -> list[tuple[int, int]]:
    """Sıralı 1-bazlı sayfa numaralarını chunk_size'ı aşmayan (start, end) aralıklarına gruplar."""
    if not pages:
        return []
    ordered = sorted(set(p for p in pages if p >= 1))
    ranges: list[tuple[int, int]] = []
    start = prev = ordered[0]
    for p in ordered[1:]:
        if p == prev + 1 and (p - start + 1) <= chunk_size:
            prev = p
        else:
            ranges.append((start, prev))
            start = prev = p
    ranges.append((start, prev))
    return ranges


def select_priority_pages(
    *,
    total_pages: int,
    signal_pages: list[int],
    config: PdfParseConfig,
) -> tuple[list[int], bool]:
    """
    Sayfa sayısı bütçeyi aşıyorsa PDF'i atmak yerine kritik sayfaları seçer:
    ilk N sayfa + son M sayfa + ön taramada sinyal bulunan sayfalar.
    """
    if total_pages <= 0:
        return [], False
    if config.full_parse or total_pages <= config.max_auto_pages:
        return list(range(1, total_pages + 1)), False

    selected: list[int] = []
    seen: set[int] = set()

    def _add(page_no: int) -> None:
        if 1 <= page_no <= total_pages and page_no not in seen and len(selected) < config.max_auto_pages:
            seen.add(page_no)
            selected.append(page_no)

    for p in range(1, min(config.head_pages, total_pages) + 1):
        _add(p)
    for p in range(max(1, total_pages - config.tail_pages + 1), total_pages + 1):
        _add(p)
    for p in signal_pages:
        _add(p)

    selected.sort()
    return selected, len(selected) < total_pages


def _clean_markdown_lines(markdown: str) -> tuple[str, ...]:
    lines: list[str] = []
    for raw_line in markdown.splitlines():
        cleaned = " ".join(raw_line.split()).strip()
        if cleaned:
            lines.append(cleaned)
    return tuple(lines)


def _fast_pdfplumber_triage(
    source_path: Path | None,
    raw_bytes: bytes | None,
) -> tuple[int, list[int], set[int]]:
    import pdfplumber

    opener = pdfplumber.open(str(source_path)) if source_path else pdfplumber.open(BytesIO(raw_bytes or b""))
    signal_pages: list[int] = []
    low_text_image_pages: set[int] = set()
    total_chars = 0

    with opener as pdf:
        total_pages = len(pdf.pages)
        for idx, page in enumerate(pdf.pages, start=1):
            text = (page.extract_text() or "").strip()
            total_chars += len(text)
            if TRIAGE_SIGNAL_RE.search(text):
                signal_pages.append(idx)
            # Neredeyse hiç metni olmayan ama görsel barındıran sayfaları işaretle
            if page.images and len(text) < 80:
                low_text_image_pages.add(idx)

    # PDF genel olarak taranmışsa (sayfa başı ortalama <80 karakter) görsel sayfaları sinyale kat
    is_scanned_pdf = total_pages > 0 and (total_chars / total_pages) < 80
    if is_scanned_pdf:
        signal_pages = sorted(set(signal_pages) | low_text_image_pages)

    return total_pages, signal_pages, low_text_image_pages

class PdfEngine(ABC):
    """PDF'i yapılandırılmış Markdown, satır ve tablolara çeviren değiştirilebilir motor arayüzü."""

    name: str = "base"

    @abstractmethod
    def parse(
        self,
        *,
        filename: str,
        raw_bytes: bytes | None = None,
        file_path: Path | None = None,
        config: PdfParseConfig | None = None,
    ) -> PdfParseOutput:
        raise NotImplementedError


class PdfPlumberEngine(PdfEngine):
    """Hafif, ML modelsiz MIT lisanslı PDF motoru (yedek veya hızlı mod için)."""

    name = "pdfplumber"

    def parse(
        self,
        *,
        filename: str,
        raw_bytes: bytes | None = None,
        file_path: Path | None = None,
        config: PdfParseConfig | None = None,
    ) -> PdfParseOutput:
        import pdfplumber

        cfg = config or PdfParseConfig()
        warnings: list[str] = []
        total_pages, signal_pages, _ = _fast_pdfplumber_triage(file_path, raw_bytes)
        selected_pages, is_partial = select_priority_pages(
            total_pages=total_pages, signal_pages=signal_pages, config=cfg
        )
        if is_partial:
            warnings.append(
                f"PDF_PARTIAL_PARSE: {filename} ({total_pages} sayfadan {len(selected_pages)} kritik sayfa tarandı)"
            )

        opener = pdfplumber.open(str(file_path)) if file_path else pdfplumber.open(BytesIO(raw_bytes or b""))
        md_parts: list[str] = []
        extracted_tables: list[list[list[str]]] = []

        with opener as pdf:
            for p_no in selected_pages:
                page = pdf.pages[p_no - 1]
                text = (page.extract_text() or "").strip()
                if text:
                    md_parts.append(text)
                for raw_table in page.extract_tables() or []:
                    clean_table = [
                        [" ".join(str(cell or "").split()) for cell in row]
                        for row in raw_table
                        if row and any(str(cell or "").strip() for cell in row)
                    ]
                    if len(clean_table) >= 2:
                        extracted_tables.append(clean_table)

        markdown = "\n\n".join(md_parts)
        return PdfParseOutput(
            markdown=markdown,
            lines=_clean_markdown_lines(markdown),
            tables=tuple(extracted_tables),
            docling_json=None,
            page_count=total_pages,
            parsed_pages=tuple(selected_pages),
            partial_parse=is_partial,
            engine_name=self.name,
            warnings=tuple(warnings),
        )


class DoclingPdfEngine(PdfEngine):
    """
    MIT lisanslı Docling motoru:
    - Lazy tekil DocumentConverter (model bir kez yüklenir)
    - 10 MB üstü dosyalarda otomatik geçici disk dosyası
    - Uzun PDF'lerde pdfplumber ön tarama + page_range parçalı tarama
    - Metin+resim karışık PDF'lerde bitmap_area_threshold ile hedefli OCR
    """

    name = "docling"

    def __init__(self, fallback_engine: PdfEngine | None = None) -> None:
        self._lock = threading.Lock()
        self._parse_lock = threading.Lock()
        self._active_converter_key: tuple[str, float, bool, float] | None = None
        self._active_converter: Any = None
        self._fallback_engine = fallback_engine or PdfPlumberEngine()

    def _get_converter(self, cfg: PdfParseConfig):
        key = (cfg.ocr_mode, cfg.bitmap_area_threshold, cfg.do_table_structure, cfg.document_timeout_s)
        if self._active_converter is not None and self._active_converter_key == key:
            return self._active_converter

        with self._lock:
            if self._active_converter is not None and self._active_converter_key == key:
                return self._active_converter

            # Farklı OCR moduna geçilirse önceki PyTorch modellerini bellekten bırak (RAM yarıya iner)
            if self._active_converter is not None:
                self._active_converter = None
                self._active_converter_key = None
                gc.collect()

            from docling.datamodel.base_models import InputFormat
            from docling.datamodel.pipeline_options import PdfPipelineOptions
            from docling.document_converter import DocumentConverter, PdfFormatOption

            do_ocr = cfg.ocr_mode in ("auto", "force")
            pipeline_options = PdfPipelineOptions(
                do_ocr=do_ocr,
                do_table_structure=cfg.do_table_structure,
                document_timeout=cfg.document_timeout_s,
            )
            if do_ocr and getattr(pipeline_options, "ocr_options", None) is not None:
                if hasattr(pipeline_options.ocr_options, "bitmap_area_threshold"):
                    pipeline_options.ocr_options.bitmap_area_threshold = cfg.bitmap_area_threshold
                if hasattr(pipeline_options.ocr_options, "force_full_page_ocr"):
                    pipeline_options.ocr_options.force_full_page_ocr = cfg.ocr_mode == "force"

            converter = DocumentConverter(
                allowed_formats=[InputFormat.PDF],
                format_options={
                    InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options),
                },
            )
            self._active_converter_key = key
            self._active_converter = converter
            return converter

    @staticmethod
    def _extract_tables_from_doc(doc: Any) -> list[list[list[str]]]:
        tables: list[list[list[str]]] = []
        for tbl in getattr(doc, "tables", None) or []:
            grid = getattr(getattr(tbl, "data", None), "grid", None)
            if grid:
                clean_rows: list[list[str]] = []
                for row in grid:
                    cells = [" ".join(str(getattr(c, "text", "") or "").split()) for c in row]
                    if any(cells):
                        clean_rows.append(cells)
                if len(clean_rows) >= 2:
                    tables.append(clean_rows)
                continue
            if hasattr(tbl, "export_to_dataframe"):
                try:
                    df = tbl.export_to_dataframe(doc=doc)
                    rows = [[str(col) for col in df.columns.tolist()]]
                    for _, r in df.iterrows():
                        rows.append([" ".join(str(v or "").split()) for v in r.tolist()])
                    if len(rows) >= 2:
                        tables.append(rows)
                except Exception:
                    continue
        return tables

    def _convert_range(
        self,
        converter: Any,
        *,
        filename: str,
        disk_path: Path | None,
        raw_bytes: bytes | None,
        page_range: tuple[int, int],
    ):
        from docling.datamodel.base_models import DocumentStream

        if disk_path is not None:
            return converter.convert(disk_path, page_range=page_range, raises_on_error=True)
        stream = DocumentStream(name=filename, stream=BytesIO(raw_bytes or b""))
        return converter.convert(stream, page_range=page_range, raises_on_error=True)

    def parse(
        self,
        *,
        filename: str,
        raw_bytes: bytes | None = None,
        file_path: Path | None = None,
        config: PdfParseConfig | None = None,
    ) -> PdfParseOutput:
        with self._parse_lock:
            return self._parse_unlocked(
                filename=filename,
                raw_bytes=raw_bytes,
                file_path=file_path,
                config=config,
            )

    def _parse_unlocked(
        self,
        *,
        filename: str,
        raw_bytes: bytes | None = None,
        file_path: Path | None = None,
        config: PdfParseConfig | None = None,
    ) -> PdfParseOutput:
        cfg = config or PdfParseConfig()
        warnings: list[str] = []
        temp_file_path: Path | None = None
        disk_path: Path | None = file_path

        try:
            # 10 MB üstü RAM akışlarını geçici diske aktar (RAM patlamasını önle)
            if disk_path is None and raw_bytes is not None and len(raw_bytes) > cfg.spool_to_disk_threshold_bytes:
                tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                try:
                    tmp.write(raw_bytes)
                    tmp.flush()
                    temp_file_path = Path(tmp.name)
                    disk_path = temp_file_path
                finally:
                    tmp.close()

            total_pages, signal_pages, ocr_pages = _fast_pdfplumber_triage(
                disk_path, None if disk_path else raw_bytes
            )
            selected_pages, is_partial = select_priority_pages(
                total_pages=total_pages, signal_pages=signal_pages, config=cfg
            )
            if is_partial:
                warnings.append(
                    f"PDF_PARTIAL_PARSE: {filename} ({total_pages} sayfadan {len(selected_pages)} kritik sayfa tarandı; tamamı için --full-pdf kullanın)"
                )

            ranges = compress_page_numbers(selected_pages, chunk_size=cfg.chunk_pages)
            active_cfg = cfg

            md_parts: list[str] = []
            tables: list[list[list[str]]] = []
            json_chunks: list[dict[str, Any]] = []

            for page_range in ranges:
                range_needs_ocr = any(
                    p in ocr_pages for p in range(page_range[0], page_range[1] + 1)
                )
                if active_cfg.ocr_mode == "force" or (
                    active_cfg.ocr_mode == "auto" and range_needs_ocr
                ):
                    chunk_cfg = active_cfg
                else:
                    chunk_cfg = PdfParseConfig(**{**active_cfg.__dict__, "ocr_mode": "off"})

                converter = self._get_converter(chunk_cfg)
                try:
                    res = self._convert_range(
                        converter,
                        filename=filename,
                        disk_path=disk_path,
                        raw_bytes=raw_bytes,
                        page_range=page_range,
                    )
                except Exception as exc:
                    # OCR motoru kurulu değilse sessizce çökme; OCR kapalı tekrar dene
                    if chunk_cfg.ocr_mode != "off" and "ocr" in str(exc).lower():
                        warnings.append(f"PDF_OCR_UNAVAILABLE: OCR devre dışı bırakılarak devam edildi ({exc})")
                        active_cfg = PdfParseConfig(
                            **{**active_cfg.__dict__, "ocr_mode": "off"}
                        )
                        converter = self._get_converter(active_cfg)
                        res = self._convert_range(
                            converter,
                            filename=filename,
                            disk_path=disk_path,
                            raw_bytes=raw_bytes,
                            page_range=page_range,
                        )
                    else:
                        raise

                doc = res.document
                md_chunk = (doc.export_to_markdown() or "").strip()
                if md_chunk:
                    md_parts.append(md_chunk)
                tables.extend(self._extract_tables_from_doc(doc))
                if hasattr(doc, "export_to_dict"):
                    json_chunks.append(doc.export_to_dict())

            markdown = "\n\n".join(md_parts)
            merged_json = (
                json_chunks[0]
                if len(json_chunks) == 1
                else ({"chunks": json_chunks} if json_chunks else None)
            )
            return PdfParseOutput(
                markdown=markdown,
                lines=_clean_markdown_lines(markdown),
                tables=tuple(tables),
                docling_json=merged_json,
                page_count=total_pages,
                parsed_pages=tuple(selected_pages),
                partial_parse=is_partial,
                engine_name=self.name,
                warnings=tuple(warnings),
            )
        except Exception as exc:
            # Docling beklenmedik bir PDF hatası verirse MIT lisanslı pdfplumber yedeğine düş
            fallback_out = self._fallback_engine.parse(
                filename=filename,
                raw_bytes=raw_bytes,
                file_path=disk_path,
                config=cfg,
            )
            combined_warnings = (
                *warnings,
                f"PDF_DOCLING_FALLBACK_PDFPLUMBER: {type(exc).__name__}: {exc}",
                *fallback_out.warnings,
            )
            return PdfParseOutput(
                markdown=fallback_out.markdown,
                lines=fallback_out.lines,
                tables=fallback_out.tables,
                docling_json=None,
                page_count=fallback_out.page_count,
                parsed_pages=fallback_out.parsed_pages,
                partial_parse=fallback_out.partial_parse,
                engine_name=fallback_out.engine_name,
                warnings=combined_warnings,
            )
        finally:
            if temp_file_path is not None and temp_file_path.exists():
                temp_file_path.unlink(missing_ok=True)

class PdfDocumentParser(DocumentParser):
    """DocumentParserRegistry'ye takılan PDF parser'ı (OCP)."""

    source_kind = "pdf"

    def __init__(
        self,
        engine: PdfEngine | None = None,
        config: PdfParseConfig | None = None,
    ) -> None:
        self.engine = engine or DoclingPdfEngine()
        self.config = config or PdfParseConfig()

    def supports(self, content_type: str, url: str = "") -> bool:
        ct = (content_type or "").lower()
        if "application/pdf" in ct or "application/x-pdf" in ct:
            return True
        path = urlparse(url).path.lower() if url else ""
        return path.endswith(".pdf")

    def parse(self, raw: RawDocument) -> PageDocument:
        file_path_meta = raw.metadata.get("file_path")
        file_path = Path(file_path_meta) if file_path_meta else None
        filename = (
            file_path.name
            if file_path is not None
            else (Path(urlparse(raw.url).path).name or "document.pdf")
        )
        if not filename.lower().endswith(".pdf"):
            filename = f"{filename}.pdf"

        cfg = raw.metadata.get("pdf_config") or self.config
        parsed = self.engine.parse(
            filename=filename,
            raw_bytes=raw.raw_bytes,
            file_path=file_path,
            config=cfg,
        )

        metadata = {
            **raw.metadata,
            "pdf_engine": parsed.engine_name,
            "page_count": parsed.page_count,
            "parsed_pages": list(parsed.parsed_pages),
            "partial_parse": parsed.partial_parse,
            "tables": list(parsed.tables),
            "docling_json": parsed.docling_json,
            "warnings": list(parsed.warnings),
        }
        return PageDocument(
            url=raw.url,
            country_code=raw.country_code,
            html=None,
            visible_text=parsed.markdown,
            links=[],
            content_type=raw.content_type or "application/pdf",
            source_kind=self.source_kind,
            raw_bytes=None,  # Parse sonrası ham byte'ları referansta tutup RAM'i şişirme
            main_text_lines=parsed.lines,
            metadata=metadata,
        )