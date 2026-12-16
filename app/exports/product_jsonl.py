from datetime import datetime, timezone
import json
from pathlib import Path
import threading
from typing import Any

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

_PRODUCT_LOCK = threading.Lock()
DEFAULT_PRODUCTS_JSONL = Path("exports") / "b2b_products.jsonl"


class ProductJsonlSink:
    """Yeni DB tablosu açmadan çıkarılan ürünleri JSONL dosyasına güvenli biçimde ekler."""

    def __init__(self, path: Path | str = DEFAULT_PRODUCTS_JSONL) -> None:
        self.path = Path(path)

    def write(
        self,
        *,
        company_id: int | None,
        domain: str,
        source_url: str,
        name: str,
        normalized_name: str,
        category: str | None = None,
        sku_code: str | None = None,
        description: str | None = None,
        extraction_method: str = "pdf_catalog",
        raw_value: str = "",
        confidence: float = 0.80,
    ) -> dict[str, Any]:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "company_id": company_id,
            "domain": domain,
            "source_url": source_url,
            "name": name,
            "normalized_name": normalized_name,
            "category": category or "",
            "sku_code": sku_code or "",
            "description": description or "",
            "extraction_method": extraction_method,
            "raw_value": raw_value,
            "confidence": round(confidence, 3),
        }
        line = json.dumps(record, ensure_ascii=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with _PRODUCT_LOCK:
            with self.path.open("a", encoding="utf-8") as fh:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    fh.write(line + "\n")
                    fh.flush()
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        return record