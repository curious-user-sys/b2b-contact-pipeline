from abc import ABC, abstractmethod
import argparse
import asyncio
from contextlib import ExitStack
import csv
import json
from pathlib import Path
from typing import Any

from app.schemas import ExportRowDTO
from app.services.pipeline_service import ContactPipelineService

EXPORT_FIELDS = (
    "company_name", "domain", "country_code", "full_name", "job_title",
    "department", "contact_type", "value", "verification_status", "fetched_at",
)


def row_to_record(row: ExportRowDTO) -> dict[str, Any]:
    return {
        "company_name": row.company_name,
        "domain": row.domain,
        "country_code": row.country_code,
        "full_name": row.full_name,
        "job_title": row.job_title,
        "department": row.department,
        "contact_type": row.contact_type,
        "value": row.value,
        "verification_status": row.verification_status,
        "fetched_at": row.fetched_at.isoformat() if row.fetched_at else "",
    }


class ExportWriter(ABC):
    """Farklı export formatları (CSV, JSONL, ileride XLSX/Parquet vb.) için ortak arayüz."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @abstractmethod
    def __enter__(self) -> "ExportWriter":
        raise NotImplementedError

    @abstractmethod
    def __exit__(self, exc_type, exc, tb) -> None:
        raise NotImplementedError

    @abstractmethod
    def write_record(self, record: dict[str, Any]) -> None:
        raise NotImplementedError


class CsvExportWriter(ExportWriter):
    def __init__(self, path: Path, fieldnames: tuple[str, ...] = EXPORT_FIELDS) -> None:
        super().__init__(path)
        self._fieldnames = fieldnames
        self._fh = None
        self._writer = None

    def __enter__(self) -> "CsvExportWriter":
        self._fh = self.path.open("w", encoding="utf-8", newline="")
        self._writer = csv.DictWriter(self._fh, fieldnames=self._fieldnames)
        self._writer.writeheader()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None
            self._writer = None

    def write_record(self, record: dict[str, Any]) -> None:
        if self._writer is None:
            raise RuntimeError("CsvExportWriter context manager içinde açılmalıdır.")
        self._writer.writerow(record)


class JsonlExportWriter(ExportWriter):
    def __init__(self, path: Path) -> None:
        super().__init__(path)
        self._fh = None

    def __enter__(self) -> "JsonlExportWriter":
        self._fh = self.path.open("w", encoding="utf-8")
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def write_record(self, record: dict[str, Any]) -> None:
        if self._fh is None:
            raise RuntimeError("JsonlExportWriter context manager içinde açılmalıdır.")
        self._fh.write(json.dumps(record, ensure_ascii=False) + "\n")


async def export_records(
    output_dir: str = "exports",
    batch_size: int = 1000,
    writers: list[ExportWriter] | None = None,
) -> dict[str, str | int]:
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    csv_file = out_path / "b2b_contacts.csv"
    jsonl_file = out_path / "b2b_contacts.jsonl"

    active_writers = (
        writers
        if writers is not None
        else [CsvExportWriter(csv_file), JsonlExportWriter(jsonl_file)]
    )

    row_count = 0
    async with ContactPipelineService.create_isolated() as service:
        with ExitStack() as stack:
            opened = [stack.enter_context(w) for w in active_writers]
            async for row in service.iter_export_rows(batch_size=batch_size):
                record = row_to_record(row)
                for writer in opened:
                    writer.write_record(record)
                row_count += 1

    return {"exported_rows": row_count, "csv_path": str(csv_file), "jsonl_path": str(jsonl_file)}


async def _cli() -> None:
    parser = argparse.ArgumentParser(description="Streaming UTF-8 CSV & JSONL Exporter")
    parser.add_argument("--output-dir", default="exports")
    args = parser.parse_args()
    print(f"[EXPORT] Tamamlandı: {await export_records(output_dir=args.output_dir)}")


if __name__ == "__main__":
    asyncio.run(_cli())