import argparse
import asyncio
import csv
import json
from pathlib import Path

from app.services.pipeline_service import ContactPipelineService

EXPORT_FIELDS = [
    "company_name", "domain", "country_code", "full_name", "job_title",
    "department", "contact_type", "value", "verification_status", "fetched_at",
]


async def export_records(output_dir: str = "exports", batch_size: int = 1000) -> dict[str, str | int]:
    out_path = Path(output_dir)
    out_path.mkdir(parents=True, exist_ok=True)
    csv_file = out_path / "b2b_contacts.csv"
    jsonl_file = out_path / "b2b_contacts.jsonl"

    row_count = 0
    async with ContactPipelineService.create_isolated() as service:
        with (
            csv_file.open("w", encoding="utf-8", newline="") as f_csv,
            jsonl_file.open("w", encoding="utf-8") as f_jsonl,
        ):
            writer = csv.DictWriter(f_csv, fieldnames=EXPORT_FIELDS)
            writer.writeheader()
            async for row in service.iter_export_rows(batch_size=batch_size):
                record = {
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
                writer.writerow(record)
                f_jsonl.write(json.dumps(record, ensure_ascii=False) + "\n")
                row_count += 1

    return {"exported_rows": row_count, "csv_path": str(csv_file), "jsonl_path": str(jsonl_file)}


async def _cli() -> None:
    parser = argparse.ArgumentParser(description="Streaming UTF-8 CSV & JSONL Exporter")
    parser.add_argument("--output-dir", default="exports")
    args = parser.parse_args()
    print(f"[EXPORT] Tamamlandı: {await export_records(output_dir=args.output_dir)}")


if __name__ == "__main__":
    asyncio.run(_cli())
