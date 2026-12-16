from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any

try:
    import fcntl
except ImportError:  # Windows fallback
    fcntl = None  # type: ignore[assignment]

BASE_LOG_DIR = Path("logs")
_FILE_LOCK = threading.Lock()


def resolve_run_log_dir() -> Path:
    """Çalışma anına göre (YYYY-AA-GG_SS-DD-SN) tekil log klasörü oluşturur ve alt süreçlerle paylaşır."""
    env_dir = os.environ.get("CRAWL_LOG_DIR", "").strip()
    if env_dir:
        run_dir = Path(env_dir)
    else:
        stamp = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d_%H-%M-%S")
        run_dir = BASE_LOG_DIR / stamp
        os.environ["CRAWL_LOG_DIR"] = str(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    return run_dir


@dataclass
class CompanyRunStats:
    worker_id: str
    company_id: int
    job_id: int | None
    domain: str
    target_url: str
    crawl_mode: str = "auto"
    started_at: float = field(default_factory=time.perf_counter)
    scrapy_pages: int = 0
    scrapy_duration_s: float = 0.0
    crawl4ai_pages: int = 0
    crawl4ai_duration_s: float = 0.0
    fallback_count: int = 0
    emails: int = 0
    phones: int = 0
    whatsapps: int = 0
    people: int = 0
    error_counts: dict[str, int] = field(default_factory=dict)
    pdf_pages: int = 0
    pdf_duration_s: float = 0.0
    products: int = 0
    skipped_pdfs: int = 0


class CrawlTelemetryLogger:
    """Çoklu thread ve çoklu Scrapy subprocess için tarih-saat klasörlü metin + JSONL logger."""

    def __init__(self, logger: logging.Logger | None = None, log_dir: Path | None = None) -> None:
        self._logger = logger or logging.getLogger("b2b_telemetry")
        self._stats: dict[int, CompanyRunStats] = {}
        self._stats_lock = threading.Lock()
        self.log_dir = log_dir or resolve_run_log_dir()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.text_log_path = self.log_dir / "crawl.log"
        self.jsonl_log_path = self.log_dir / "crawl_events.jsonl"
        self.skipped_pdfs_path = self.log_dir / "skipped_pdfs.jsonl"

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")

    def _append_locked(self, path: Path, line: str) -> None:
        with _FILE_LOCK:
            with path.open("a", encoding="utf-8") as fh:
                if fcntl is not None:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                try:
                    fh.write(line + "\n")
                    fh.flush()
                finally:
                    if fcntl is not None:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    def _emit(
        self,
        worker_id: str,
        tag: str,
        message: str,
        payload: dict[str, Any],
        level: int = logging.INFO,
    ) -> None:
        ts = self._now_iso()
        formatted = f"[{worker_id}] [{tag}] {message}"
        self._logger.log(level, formatted)
        self._append_locked(self.text_log_path, f"{ts} {formatted}")

        event = {
            "ts": ts,
            "pid": os.getpid(),
            "worker": worker_id,
            "event": tag.lower(),
            **payload,
        }
        self._append_locked(self.jsonl_log_path, json.dumps(event, ensure_ascii=False))

    def register_company(
        self,
        worker_id: str,
        company_id: int,
        job_id: int | None,
        domain: str,
        target_url: str,
        crawl_mode: str,
    ) -> None:
        with self._stats_lock:
            self._stats[company_id] = CompanyRunStats(
                worker_id=worker_id,
                company_id=company_id,
                job_id=job_id,
                domain=domain,
                target_url=target_url,
                crawl_mode=crawl_mode,
            )

    def log_worker_claim(self, worker_id: str, job_ids: list[int], mode: str) -> None:
        self._emit(
            worker_id,
            "CLAIM",
            f"{len(job_ids)} iş alındı | job_ids={job_ids} | mod={mode}",
            {"job_ids": job_ids, "crawl_mode": mode},
        )

    def log_worker_batch_done(
        self,
        worker_id: str,
        job_ids: list[int],
        duration_s: float,
        success: bool,
        returncode: int = 0,
        error: str | None = None,
    ) -> None:
        status = "completed" if success else f"failed(rc={returncode})"
        detail = f" | hata={error}" if error else ""
        self._emit(
            worker_id,
            "BATCH-DONE",
            f"job_ids={job_ids} | durum={status} | süre={duration_s:.2f}s{detail}",
            {
                "job_ids": job_ids,
                "success": success,
                "returncode": returncode,
                "duration_s": round(duration_s, 3),
                "error": error,
            },
            level=logging.INFO if success else logging.ERROR,
        )

    def log_mode_selected(
        self, worker_id: str, company_id: int, domain: str, mode: str, reason: str
    ) -> None:
        with self._stats_lock:
            if company_id in self._stats:
                self._stats[company_id].crawl_mode = mode
        self._emit(
            worker_id,
            "MODE",
            f"{domain} -> mod={mode} ({reason})",
            {"company_id": company_id, "domain": domain, "crawl_mode": mode, "reason": reason},
        )

    def log_fallback_trigger(
        self,
        worker_id: str,
        company_id: int,
        domain: str,
        url: str,
        reason: str,
        count: int,
        limit: int,
    ) -> None:
        with self._stats_lock:
            if company_id in self._stats:
                self._stats[company_id].fallback_count += 1
        self._emit(
            worker_id,
            "FALLBACK",
            f"{domain} | SCRAPY -> CRAWL4AI | sebep={reason} ({count}/{limit}) | url={url}",
            {
                "company_id": company_id,
                "domain": domain,
                "url": url,
                "reason": reason,
                "quota": f"{count}/{limit}",
            },
        )

    def log_page_fetch(
        self,
        worker_id: str,
        company_id: int,
        domain: str,
        url: str,
        engine: str,
        status_code: int | None,
        duration_s: float,
        emails: int = 0,
        phones: int = 0,
        whatsapps: int = 0,
        people: int = 0,
        products: int = 0,
    ) -> None:
        with self._stats_lock:
            st = self._stats.get(company_id)
            if st is not None:
                if engine.startswith("CRAWL4AI"):
                    st.crawl4ai_pages += 1
                    st.crawl4ai_duration_s += duration_s
                elif engine.startswith("PDF"):
                    st.pdf_pages += 1
                    st.pdf_duration_s += duration_s
                else:
                    st.scrapy_pages += 1
                    st.scrapy_duration_s += duration_s
                st.emails += emails
                st.phones += phones
                st.whatsapps += whatsapps
                st.people += people
                st.products += products

        self._emit(
            worker_id,
            "FETCH",
            (
                f"{domain} | motor={engine} | status={status_code or '-'} | "
                f"süre={duration_s:.2f}s | "
                f"bulgu=(email={emails}, tel={phones}, wa={whatsapps}, kişi={people}, ürün={products}) | "
                f"url={url}"
            ),
            {
                "company_id": company_id,
                "domain": domain,
                "url": url,
                "engine": engine,
                "status_code": status_code,
                "duration_s": round(duration_s, 3),
                "extracted": {
                    "emails": emails,
                    "phones": phones,
                    "whatsapps": whatsapps,
                    "people": people,
                    "products": products,
                },
            },
        )

    def log_extracted_item(
        self,
        worker_id: str,
        company_id: int,
        domain: str,
        url: str,
        kind: str,
        value: str,
        method: str,
    ) -> None:
        self._emit(
            worker_id,
            "EXTRACTED",
            f"{domain} | {kind}={value} ({method}) | url={url}",
            {
                "company_id": company_id,
                "domain": domain,
                "url": url,
                "kind": kind,
                "value": value,
                "method": method,
            },
        )

    def log_error(
        self,
        worker_id: str,
        company_id: int,
        domain: str,
        url: str,
        engine: str,
        error_type: str,
        detail: str,
        duration_s: float = 0.0,
    ) -> None:
        with self._stats_lock:
            st = self._stats.get(company_id)
            if st is not None:
                st.error_counts[error_type] = st.error_counts.get(error_type, 0) + 1

        level = logging.INFO if error_type == "HTTP_404" else logging.WARNING
        self._emit(
            worker_id,
            "ERROR",
            f"{domain} | motor={engine} | tip={error_type} | süre={duration_s:.2f}s | detay={detail[:140]} | url={url}",
            {
                "company_id": company_id,
                "domain": domain,
                "url": url,
                "engine": engine,
                "error_type": error_type,
                "detail": detail[:300],
                "duration_s": round(duration_s, 3),
            },
            level=level,
        )

    def log_company_summary(self, worker_id: str, company_id: int) -> None:
        with self._stats_lock:
            st = self._stats.get(company_id)
            if st is None:
                return
            snapshot_errors = dict(st.error_counts)

        total_s = round(time.perf_counter() - st.started_at, 2)
        total_errors = sum(snapshot_errors.values())
        err_breakdown = (
            ", ".join(f"{k}:{v}" for k, v in sorted(snapshot_errors.items()))
            if snapshot_errors
            else "yok"
        )
        skip_warn = (
            f" | UYARI: {st.skipped_pdfs} PDF manuel kontrol bekliyor ({self.skipped_pdfs_path})"
            if st.skipped_pdfs > 0
            else ""
        )

        self._emit(
            worker_id,
            "COMPANY-SUMMARY",
            (
                f"{st.domain} (job={st.job_id}) | mod={st.crawl_mode} | toplam_süre={total_s:.2f}s | "
                f"scrapy={st.scrapy_pages} sayfa ({st.scrapy_duration_s:.2f}s) | "
                f"crawl4ai={st.crawl4ai_pages} sayfa ({st.crawl4ai_duration_s:.2f}s) | "
                f"pdf={st.pdf_pages} ({st.pdf_duration_s:.2f}s, atlanan={st.skipped_pdfs}) | "
                f"bulgu=(email={st.emails}, tel={st.phones}, wa={st.whatsapps}, kişi={st.people}, ürün={st.products}) | "
                f"hata={total_errors} ({err_breakdown}){skip_warn}"
            ),
            {
                "company_id": st.company_id,
                "job_id": st.job_id,
                "domain": st.domain,
                "crawl_mode": st.crawl_mode,
                "total_duration_s": total_s,
                "scrapy": {"pages": st.scrapy_pages, "duration_s": round(st.scrapy_duration_s, 3)},
                "crawl4ai": {
                    "pages": st.crawl4ai_pages,
                    "duration_s": round(st.crawl4ai_duration_s, 3),
                    "fallbacks": st.fallback_count,
                },
                "pdf": {
                    "pages": st.pdf_pages,
                    "duration_s": round(st.pdf_duration_s, 3),
                    "skipped": st.skipped_pdfs,
                    "skipped_log_path": str(self.skipped_pdfs_path) if st.skipped_pdfs > 0 else None,
                },
                "extracted": {
                    "emails": st.emails,
                    "phones": st.phones,
                    "whatsapps": st.whatsapps,
                    "people": st.people,
                    "products": st.products,
                },
                "errors": snapshot_errors,
            },
        )

    def log_warning(
        self, worker_id: str, company_id: int, domain: str, url: str, detail: str
    ) -> None:
        self._emit(
            worker_id,
            "WARN",
            f"{domain} | {detail} | url={url}",
            {"company_id": company_id, "domain": domain, "url": url, "detail": detail},
            level=logging.WARNING,
        )

    def log_pdf_skipped(
        self,
        worker_id: str,
        company_id: int,
        domain: str,
        url: str,
        reason: str,
        score: int = 0,
        anchor_text: str = "",
        limit: int = 0,
    ) -> None:
        with self._stats_lock:
            st = self._stats.get(company_id)
            if st is not None:
                st.skipped_pdfs += 1
                skipped_so_far = st.skipped_pdfs
            else:
                skipped_so_far = 1

        record = {
            "ts": self._now_iso(),
            "company_id": company_id,
            "domain": domain,
            "url": url,
            "reason": reason,
            "score": score,
            "anchor_text": anchor_text,
            "limit": limit,
        }
        self._append_locked(self.skipped_pdfs_path, json.dumps(record, ensure_ascii=False))

        if skipped_so_far <= 5:
            self._emit(
                worker_id,
                "PDF-QUOTA-WARN",
                (
                    f"{domain} | PDF kotası aşıldı ({limit}) — manuel inceleme listesine eklendi "
                    f"(atlanan=#{skipped_so_far}, skor={score}, sebep={reason}) | url={url}"
                ),
                record,
                level=logging.WARNING,
            )
        elif skipped_so_far == 6:
            self._emit(
                worker_id,
                "PDF-QUOTA-WARN",
                (
                    f"{domain} | Diğer atlanan PDF'ler konsola basılmayacak, "
                    f"yalnızca {self.skipped_pdfs_path} dosyasına yazılacak."
                ),
                {
                    "company_id": company_id,
                    "domain": domain,
                    "skipped_log_path": str(self.skipped_pdfs_path),
                    "limit": limit,
                },
                level=logging.WARNING,
            )