import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from app.crawlers.crawl_logger import CrawlTelemetryLogger, resolve_run_log_dir
from app.services.pipeline_service import ContactPipelineService

DEFAULT_SUBPROCESS_TIMEOUT_S = 600


@dataclass(frozen=True)
class TargetEntry:
    url: str
    company_name: str | None = None
    country_code: str | None = None


@dataclass(frozen=True)
class WorkerConfig:
    workers: int = 2
    batch_size: int = 2
    poll: bool = False
    poll_interval: float = 3.0
    crawl_mode: str = "auto"
    subprocess_timeout_s: int | None = DEFAULT_SUBPROCESS_TIMEOUT_S


def parse_targets_file(file_path: str | Path) -> list[tuple[str, str | None, str | None]]:
    """
    Metin dosyasından hedef listesini okur.
    Desteklenen satır biçimleri:
    - https://example.com
    - https://example.com | Example Ltd | DE
    - https://example.com,Example Ltd,DE
    """
    path = Path(file_path)
    if not path.exists():
        raise FileNotFoundError(f"Hedef link dosyası bulunamadı: {path}")

    targets: list[tuple[str, str | None, str | None]] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue

        sep = "|" if "|" in line else ("," if "," in line else None)
        if sep:
            parts = [p.strip() for p in line.split(sep)]
            url = parts[0]
            company_name = parts[1] if len(parts) > 1 and parts[1] else None
            country_code = parts[2].upper()[:2] if len(parts) > 2 and parts[2] else None
        else:
            url = line
            company_name = None
            country_code = None

        if not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        targets.append((url, company_name, country_code))

    return targets


async def enqueue_targets_from_file(file_path: str | Path) -> int:
    targets = parse_targets_file(file_path)
    if not targets:
        print(f"[INPUT] {file_path} içinde geçerli URL bulunamadı.")
        return 0

    enqueued_count = 0
    async with ContactPipelineService.create_isolated() as service:
        for url, company_name, country_code in targets:
            company_id, job_id = await service.enqueue_company(
                url=url,
                company_name=company_name,
                country_code=country_code,
            )
            status_note = f"job_id={job_id}" if job_id else "zaten aktif iş var (atlandı)"
            print(f"[INPUT] {url} -> company_id={company_id} ({status_note})")
            if job_id:
                enqueued_count += 1
    return enqueued_count


async def run_worker_batch(
    batch_size: int = 5,
    service: ContactPipelineService | None = None,
    worker_label: str = "WORKER",
    crawl_mode: str = "auto",
    subprocess_timeout_s: int | None = DEFAULT_SUBPROCESS_TIMEOUT_S,
) -> dict[str, int]:
    own_service = service is None
    active_service = service or ContactPipelineService.create_isolated()
    run_dir = resolve_run_log_dir()
    telemetry = CrawlTelemetryLogger(log_dir=run_dir)

    try:
        jobs = await active_service.claim_pending_jobs(batch_size=batch_size)
        if not jobs:
            return {"claimed": 0, "status": 0}

        job_ids = [j.job_id for j in jobs if j.job_id is not None]
        job_ids_csv = ",".join(str(jid) for jid in job_ids)

        telemetry.log_worker_claim(worker_label, job_ids, crawl_mode)
        batch_t0 = time.perf_counter()
        print(
            f"[{worker_label}] {len(jobs)} iş alındı (job_ids={job_ids_csv}, mode={crawl_mode}). "
            f"Scrapy başlatılıyor...",
            flush=True,
        )

        child_env = {**os.environ, "CRAWL_LOG_DIR": str(run_dir)}
        cmd = [
            sys.executable,
            "-m",
            "scrapy",
            "crawl",
            "company_site",
            "-a",
            f"job_ids={job_ids_csv}",
            "-a",
            f"crawl_mode={crawl_mode}",
            "-a",
            f"worker_id={worker_label}",
        ]

        returncode = 0
        error_detail: str | None = None
        try:
            proc = await asyncio.to_thread(
                subprocess.run,
                cmd,
                env=child_env,
                check=False,
                timeout=subprocess_timeout_s,
            )
            returncode = proc.returncode
            if returncode != 0:
                error_detail = f"Scrapy exit code: {returncode}"
        except subprocess.TimeoutExpired:
            returncode = -1
            error_detail = f"Scrapy timeout ({subprocess_timeout_s}s)"

        batch_elapsed = round(time.perf_counter() - batch_t0, 3)

        if returncode != 0:
            telemetry.log_worker_batch_done(
                worker_label,
                job_ids,
                batch_elapsed,
                success=False,
                returncode=returncode,
                error=error_detail,
            )
            for job in jobs:
                await active_service.complete_company_crawl(
                    job_id=job.job_id,
                    status="failed",
                    error_message=error_detail,
                )
        else:
            telemetry.log_worker_batch_done(
                worker_label,
                job_ids,
                batch_elapsed,
                success=True,
                returncode=0,
            )

        return {"claimed": len(jobs), "status": returncode}
    finally:
        if own_service:
            await active_service.aclose()


async def _worker_async_loop(
    worker_id: int,
    config: WorkerConfig,
    stop_event: threading.Event,
) -> dict[str, int]:
    label = f"WORKER-{worker_id}"
    total_claimed = 0
    completed_batches = 0
    failed_batches = 0

    async with ContactPipelineService.create_isolated() as service:
        while not stop_event.is_set():
            stats = await run_worker_batch(
                batch_size=config.batch_size,
                service=service,
                worker_label=label,
                crawl_mode=config.crawl_mode,
                subprocess_timeout_s=config.subprocess_timeout_s,
            )
            if stats["claimed"] == 0:
                if not config.poll:
                    break
                await asyncio.to_thread(stop_event.wait, config.poll_interval)
                continue

            total_claimed += stats["claimed"]
            if stats["status"] == 0:
                completed_batches += 1
            else:
                failed_batches += 1

    return {
        "worker_id": worker_id,
        "claimed_jobs": total_claimed,
        "completed_batches": completed_batches,
        "failed_batches": failed_batches,
    }


def _worker_thread_entry(
    worker_id: int,
    config: WorkerConfig,
    stop_event: threading.Event,
) -> dict[str, int]:
    return asyncio.run(_worker_async_loop(worker_id, config, stop_event))


def run_threaded_workers(
    workers: int = 2,
    batch_size: int = 2,
    poll: bool = False,
    poll_interval: float = 3.0,
    crawl_mode: str = "auto",
    subprocess_timeout_s: int | None = DEFAULT_SUBPROCESS_TIMEOUT_S,
) -> dict[str, object]:
    config = WorkerConfig(
        workers=workers,
        batch_size=batch_size,
        poll=poll,
        poll_interval=poll_interval,
        crawl_mode=crawl_mode,
        subprocess_timeout_s=subprocess_timeout_s,
    )
    run_dir = resolve_run_log_dir()
    print(f"[LOG-DIR] Log klasörü: {run_dir}", flush=True)

    stop_event = threading.Event()
    prev_sigint = None
    prev_sigterm = None

    def _handle_stop(signum, frame) -> None:
        print(f"\n[RUNNER] Durdurma sinyali alındı ({signum}). Aktif işler bitince kapanacak...")
        stop_event.set()

    is_main_thread = threading.current_thread() is threading.main_thread()
    if is_main_thread:
        prev_sigint = signal.getsignal(signal.SIGINT)
        prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGINT, _handle_stop)
        signal.signal(signal.SIGTERM, _handle_stop)

    worker_results: list[dict[str, int]] = []
    try:
        with ThreadPoolExecutor(
            max_workers=config.workers, thread_name_prefix="crawl-worker"
        ) as executor:
            futures = [
                executor.submit(_worker_thread_entry, worker_id, config, stop_event)
                for worker_id in range(1, config.workers + 1)
            ]
            for fut in as_completed(futures):
                worker_results.append(fut.result())
    finally:
        if is_main_thread:
            if prev_sigint is not None:
                signal.signal(signal.SIGINT, prev_sigint)
            if prev_sigterm is not None:
                signal.signal(signal.SIGTERM, prev_sigterm)

    worker_results.sort(key=lambda r: r["worker_id"])
    return {
        "workers": config.workers,
        "total_claimed_jobs": sum(r["claimed_jobs"] for r in worker_results),
        "total_completed_batches": sum(r["completed_batches"] for r in worker_results),
        "total_failed_batches": sum(r["failed_batches"] for r in worker_results),
        "per_worker": worker_results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Redis/Celery'siz Çoklu Thread Crawl Worker Runner")
    parser.add_argument(
        "targets_file",
        nargs="?",
        default=None,
        help="Başlangıçta kuyruğa eklenecek URL listesi (.txt)",
    )
    parser.add_argument("--workers", type=int, default=2, help="Paralel worker thread sayısı")
    parser.add_argument("--batch-size", type=int, default=2, help="Her thread'in tek seferde alacağı iş sayısı")
    parser.add_argument(
        "--crawl-mode",
        choices=("auto", "scrapy", "crawl4ai"),
        default="auto",
        help="Tarama modu (auto=Scrapy+JS fallback, scrapy=sadece HTTP, crawl4ai=doğrudan tarayıcı)",
    )
    parser.add_argument("--poll", action="store_true", help="Kuyruk boşalsa bile yeni iş bekle")
    parser.add_argument("--poll-interval", type=float, default=3.0, help="Boş kuyrukta bekleme süresi (sn)")
    parser.add_argument(
        "--subprocess-timeout",
        type=int,
        default=DEFAULT_SUBPROCESS_TIMEOUT_S,
        help="Tek bir Scrapy batch sürecinin maksimum çalışma süresi (sn)",
    )
    args = parser.parse_args()

    resolve_run_log_dir()

    if args.targets_file:
        asyncio.run(enqueue_targets_from_file(args.targets_file))

    summary = run_threaded_workers(
        workers=args.workers,
        batch_size=args.batch_size,
        poll=args.poll,
        poll_interval=args.poll_interval,
        crawl_mode=args.crawl_mode,
        subprocess_timeout_s=args.subprocess_timeout,
    )
    print(f"[RUNNER] Tamamlandı: {summary}")


if __name__ == "__main__":
    main()