from abc import ABC, abstractmethod
import re
from urllib.parse import urlparse

from app.schemas import ExtractedPersonDTO, ExtractedProductDTO, PageDocument
from app.services.person_rules import (
    IMPRESSUM_ROLE_LABEL_RE,
    IMPRESSUM_STANDALONE_ROLE_RE,
    PAREN_ROLE_SUFFIX_RE,
    ROLE_NAME_SPLIT_RE,
    is_executive_title_line,
    is_valid_person_name,
    split_inline_name_and_title,
)
from app.services.strategies import PersonExtractionStrategy
from app.services.url_utils import canonical_host

MARKDOWN_PREFIX_RE = re.compile(r"^(?:#{1,6}\s+|[-*•+]\s+|\d+\.\s+)")
MARKDOWN_INLINE_RE = re.compile(r"[*_`~]+")
MARKDOWN_TABLE_SEP_RE = re.compile(r"^[\|\s:\-]+$")

PRODUCT_SECTION_HEADING_RE = re.compile(
    r"\b(?:products?|product\s+(?:range|portfolio|list|catalog(?:ue)?|lines?|overview)|"
    r"our\s+products|solutions?\s*(?:&|and)\s*products?|"
    r"ürün(?:ler|lerimiz|portföyü|gamı|kataloğu|listesi)?|"
    r"produkt(?:e|portfolio|übersicht|programm|katalog)?|"
    r"produits?|productos?|prodotti)\b",
    re.IGNORECASE,
)

NON_PRODUCT_SECTION_HEADING_RE = re.compile(
    r"\b(?:contact|kontakt|iletişim|impressum|imprint|about|hakkımızda|über\s+uns|"
    r"management|leadership|board|yönetim|vorstand|geschäftsführung|"
    r"financial|balance\s+sheet|income\s+statement|disclaimer|legal|privacy|kvkk|"
    r"table\s+of\s+contents|içindekiler|inhaltsverzeichnis|references|clients|partners)\b",
    re.IGNORECASE,
)

PRODUCT_COL_RE = re.compile(
    r"\b(?:product|ürün|produkt|model|item|series|seri|system|sistem|name|ad[ıi]|bezeichnung|article)\b",
    re.IGNORECASE,
)
SKU_COL_RE = re.compile(r"\b(?:sku|code|kod|art\.?\s*no|part\s*no|ref|order\s*no|artikelnummer)\b", re.IGNORECASE)
CATEGORY_COL_RE = re.compile(r"\b(?:category|kategori|kategorie|type|tip|group|grup|segment)\b", re.IGNORECASE)
DESC_COL_RE = re.compile(r"\b(?:desc|description|açıklama|beschreibung|spec|özellik|details?|application)\b", re.IGNORECASE)

SKU_INLINE_RE = re.compile(r"\b([A-Z]{1,4}[-_]?[0-9]{2,6}[A-Z0-9\-]{0,6})\b")
BLOCKED_PRODUCT_PHRASES = {
    "total", "toplam", "sum", "subtotal", "note", "not", "page", "sayfa", "figure", "table",
    "tablo", "contact", "email", "phone", "address", "website", "copyright", "all rights reserved",
}


def _strip_markdown(text: str) -> str:
    cleaned = MARKDOWN_PREFIX_RE.sub("", text.strip())
    cleaned = MARKDOWN_INLINE_RE.sub("", cleaned)
    return " ".join(cleaned.split()).strip()


def _parse_markdown_table_row(line: str) -> list[str] | None:
    stripped = line.strip()
    if "|" not in stripped or MARKDOWN_TABLE_SEP_RE.match(stripped):
        return None
    parts = [MARKDOWN_INLINE_RE.sub("", p).strip() for p in stripped.strip("|").split("|")]
    return parts if len(parts) >= 2 and any(parts) else None


class ProductExtractionStrategy(ABC):
    """Ürün/katalog çıkarma stratejisi arayüzü."""

    supported_source_kinds: frozenset[str] | None = None

    def supports(self, doc: PageDocument) -> bool:
        if self.supported_source_kinds is None:
            return True
        return doc.source_kind in self.supported_source_kinds

    @abstractmethod
    def extract(self, doc: PageDocument) -> list[ExtractedProductDTO]:
        raise NotImplementedError


class PdfDecisionMakerStrategy(PersonExtractionStrategy):
    """PDF Markdown satırlarından ve yapısal tablolarından yönetici/karar verici çıkarır."""

    supported_source_kinds = frozenset({"pdf"})

    @staticmethod
    def _parse_role_and_names(
        role: str, names_blob: str, method: str, confidence: float
    ) -> list[ExtractedPersonDTO]:
        people: list[ExtractedPersonDTO] = []
        for cand in ROLE_NAME_SPLIT_RE.split(names_blob):
            cand = _strip_markdown(cand).strip(" .")
            effective_role = _strip_markdown(role)
            paren_match = PAREN_ROLE_SUFFIX_RE.match(cand)
            if paren_match:
                cand = paren_match.group(1).strip()
                effective_role = f"{effective_role} - {paren_match.group(2).strip()}"
            if is_valid_person_name(cand):
                people.append(
                    ExtractedPersonDTO(
                        full_name=cand,
                        normalized_name=" ".join(cand.lower().split()),
                        job_title=effective_role[:90],
                        profile_url=None,
                        extraction_method=method,
                        raw_value=f"{effective_role}: {cand}"[:500],
                        confidence=confidence,
                    )
                )
        return people

    def _extract_from_tables(
        self, tables: list[list[list[str]]], host: str
    ) -> list[ExtractedPersonDTO]:
        people: list[ExtractedPersonDTO] = []
        for table in tables:
            for row in table:
                clean_cells = [_strip_markdown(c) for c in row if _strip_markdown(c)]
                if len(clean_cells) < 2:
                    continue
                for idx in range(len(clean_cells) - 1):
                    left, right = clean_cells[idx], clean_cells[idx + 1]
                    if is_valid_person_name(left) and is_executive_title_line(right, host):
                        people.append(
                            ExtractedPersonDTO(
                                full_name=left,
                                normalized_name=" ".join(left.lower().split()),
                                job_title=right.rstrip(":")[:90],
                                extraction_method="pdf_table_role",
                                raw_value=f"{left} | {right}"[:500],
                                confidence=0.87,
                            )
                        )
                    elif is_executive_title_line(left, host) and is_valid_person_name(right):
                        people.append(
                            ExtractedPersonDTO(
                                full_name=right,
                                normalized_name=" ".join(right.lower().split()),
                                job_title=left.rstrip(":")[:90],
                                extraction_method="pdf_table_role",
                                raw_value=f"{left} | {right}"[:500],
                                confidence=0.87,
                            )
                        )
        return people

    def extract(self, doc: PageDocument) -> list[ExtractedPersonDTO]:
        host = canonical_host(urlparse(doc.url).netloc) if doc.url else ""
        results: list[ExtractedPersonDTO] = []

        # 1. Docling/pdfplumber tablolarından yönetici eşleşmeleri
        raw_tables = doc.metadata.get("tables") or []
        results.extend(self._extract_from_tables(raw_tables, host))

        # 2. Markdown içindeki düz satır ve markdown tablo satırları
        plain_lines: list[str] = []
        for raw_line in doc.main_text_lines:
            row_cells = _parse_markdown_table_row(raw_line)
            if row_cells:
                results.extend(self._extract_from_tables([[row_cells]], host))
                continue
            cleaned = _strip_markdown(raw_line)
            if cleaned:
                plain_lines.append(cleaned)

        # 3. Impressum / rol etiketli satırlar ("Geschäftsführer: Dr. Lukas Meyer ...")
        consumed: set[int] = set()
        for idx, line in enumerate(plain_lines):
            match = IMPRESSUM_ROLE_LABEL_RE.match(line)
            if match:
                matched = self._parse_role_and_names(
                    match.group(1).strip(), match.group(2).strip(), "pdf_impressum", 0.88
                )
                if matched:
                    results.extend(matched)
                    consumed.add(idx)
            elif IMPRESSUM_STANDALONE_ROLE_RE.match(line) and idx + 1 < len(plain_lines):
                next_has_own_title = (idx + 2 < len(plain_lines)) and is_executive_title_line(
                    plain_lines[idx + 2], host
                )
                if not next_has_own_title:
                    matched = self._parse_role_and_names(
                        line.rstrip(":").strip(), plain_lines[idx + 1], "pdf_impressum", 0.88
                    )
                    if matched:
                        results.extend(matched)
                        consumed.update((idx, idx + 1))

        # 4. Tek satırda birleşen İsim + Unvan ("İlker CENGİZ Yönetim Kurulu Başkanı")
        for idx, line in enumerate(plain_lines):
            if idx in consumed:
                continue
            inline_pair = split_inline_name_and_title(line, host)
            if inline_pair:
                full_name, title = inline_pair
                results.append(
                    ExtractedPersonDTO(
                        full_name=full_name,
                        normalized_name=" ".join(full_name.lower().split()),
                        job_title=title[:90],
                        extraction_method="pdf_inline_role",
                        raw_value=line[:500],
                        confidence=0.86,
                    )
                )
                consumed.add(idx)

        # 5. Komşu satır eşleşmeleri (İsim -> Unvan veya Unvan -> İsim)
        i = 0
        n = len(plain_lines)
        while i < n - 1:
            if i in consumed or (i + 1) in consumed:
                i += 1
                continue
            curr, nxt = plain_lines[i], plain_lines[i + 1]
            if is_valid_person_name(curr) and is_executive_title_line(nxt, host):
                results.append(
                    ExtractedPersonDTO(
                        full_name=curr,
                        normalized_name=" ".join(curr.lower().split()),
                        job_title=nxt.rstrip(":")[:90],
                        extraction_method="pdf_adjacent_role",
                        raw_value=f"{curr} - {nxt}"[:500],
                        confidence=0.84,
                    )
                )
                i += 2
                continue

            next_has_own_title = (i + 2 < n) and is_executive_title_line(plain_lines[i + 2], host)
            if (
                not next_has_own_title
                and is_executive_title_line(curr, host)
                and not is_valid_person_name(curr)
            ):
                matched = self._parse_role_and_names(
                    curr.rstrip(":"), nxt, "pdf_adjacent_role", 0.84
                )
                if matched:
                    results.extend(matched)
                    i += 2
                    continue
            i += 1

        return results

class PdfProductCatalogStrategy(ProductExtractionStrategy):
    """PDF broşür ve kataloglardan (Docling tabloları + ürün başlığı altındaki listeler) ürün listesi çıkarır."""

    supported_source_kinds = frozenset({"pdf"})

    @staticmethod
    def _is_valid_product_name(name: str) -> bool:
        clean = " ".join(name.split()).strip(" -–:|•")
        if not (3 <= len(clean) <= 120):
            return False
        if "@" in clean or "http" in clean.lower():
            return False
        if clean.lower() in BLOCKED_PRODUCT_PHRASES:
            return False
        if not any(ch.isalpha() for ch in clean):
            return False
        if len(clean.split()) > 14:
            return False
        if is_valid_person_name(clean):
            return False
        return True

    def _extract_from_structured_tables(
        self, tables: list[list[list[str]]]
    ) -> list[ExtractedProductDTO]:
        products: list[ExtractedProductDTO] = []
        for table in tables:
            if len(table) < 2:
                continue
            headers = [_strip_markdown(h) for h in table[0]]
            prod_idx = next((i for i, h in enumerate(headers) if PRODUCT_COL_RE.search(h)), None)
            if prod_idx is None:
                continue
            sku_idx = next((i for i, h in enumerate(headers) if SKU_COL_RE.search(h)), None)
            cat_idx = next((i for i, h in enumerate(headers) if CATEGORY_COL_RE.search(h)), None)
            desc_idx = next((i for i, h in enumerate(headers) if DESC_COL_RE.search(h)), None)

            for row in table[1:]:
                if prod_idx >= len(row):
                    continue
                name = _strip_markdown(row[prod_idx]).strip(" -–:")
                if not self._is_valid_product_name(name):
                    continue
                sku = _strip_markdown(row[sku_idx]) if sku_idx is not None and sku_idx < len(row) else None
                category = _strip_markdown(row[cat_idx]) if cat_idx is not None and cat_idx < len(row) else None
                desc = _strip_markdown(row[desc_idx]) if desc_idx is not None and desc_idx < len(row) else None

                products.append(
                    ExtractedProductDTO(
                        name=name,
                        normalized_name=" ".join(name.lower().split()),
                        category=category[:100] if category else None,
                        sku_code=sku[:60] if sku else None,
                        description=desc[:300] if desc else None,
                        extraction_method="pdf_table_catalog",
                        raw_value=" | ".join(_strip_markdown(c) for c in row if c)[:500],
                        confidence=0.86,
                    )
                )
        return products

    def _extract_from_markdown_sections(self, lines: tuple[str, ...]) -> list[ExtractedProductDTO]:
        products: list[ExtractedProductDTO] = []
        in_product_section = False
        current_category: str | None = None

        for raw_line in lines:
            stripped = raw_line.strip()
            if stripped.startswith("#"):
                heading_text = _strip_markdown(stripped)
                level = len(stripped) - len(stripped.lstrip("#"))
                if NON_PRODUCT_SECTION_HEADING_RE.search(heading_text):
                    in_product_section = False
                    current_category = None
                elif PRODUCT_SECTION_HEADING_RE.search(heading_text):
                    in_product_section = True
                    current_category = heading_text[:100]
                elif in_product_section and level >= 3 and self._is_valid_product_name(heading_text):
                    # Ürün ana başlığı altındaki alt başlıklar (### X-200 Valve gibi)
                    sku_match = SKU_INLINE_RE.search(heading_text)
                    products.append(
                        ExtractedProductDTO(
                            name=heading_text,
                            normalized_name=" ".join(heading_text.lower().split()),
                            category=current_category,
                            sku_code=sku_match.group(1) if sku_match else None,
                            extraction_method="pdf_heading_catalog",
                            raw_value=stripped[:500],
                            confidence=0.80,
                        )
                    )
                else:
                    if level <= 2:
                        in_product_section = False
                        current_category = None
                continue

            if not in_product_section:
                continue

            if re.match(r"^(?:[-*•+]\s+|\d+\.\s+)", stripped):
                item_text = _strip_markdown(stripped)
                desc: str | None = None
                name = item_text
                for sep in (" — ", " – ", " - ", ": "):
                    if sep in item_text:
                        left, right = item_text.split(sep, 1)
                        if self._is_valid_product_name(left):
                            name = left.strip()
                            desc = right.strip() or None
                            break
                if self._is_valid_product_name(name):
                    sku_match = SKU_INLINE_RE.search(name)
                    products.append(
                        ExtractedProductDTO(
                            name=name,
                            normalized_name=" ".join(name.lower().split()),
                            category=current_category,
                            sku_code=sku_match.group(1) if sku_match else None,
                            description=desc[:300] if desc else None,
                            extraction_method="pdf_bullet_catalog",
                            raw_value=stripped[:500],
                            confidence=0.78,
                        )
                    )
        return products

    def extract(self, doc: PageDocument) -> list[ExtractedProductDTO]:
        tables = list(doc.metadata.get("tables") or [])
        # Eğer metadata.tables boşsa Markdown içindeki tablo bloklarını topla
        if not tables and doc.main_text_lines:
            current_tbl: list[list[str]] = []
            for line in doc.main_text_lines:
                cells = _parse_markdown_table_row(line)
                if cells:
                    current_tbl.append(cells)
                elif current_tbl:
                    if len(current_tbl) >= 2:
                        tables.append(current_tbl)
                    current_tbl = []
            if len(current_tbl) >= 2:
                tables.append(current_tbl)

        found: list[ExtractedProductDTO] = []
        found.extend(self._extract_from_structured_tables(tables))
        found.extend(self._extract_from_markdown_sections(doc.main_text_lines))
        return found