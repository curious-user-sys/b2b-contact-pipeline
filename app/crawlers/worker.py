import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
import signal
import subprocess
import sys
import threading

from app.services.pipeline_service import ContactPipelineService


async def run_worker_batch(
    batch_size: int = 5,
    service: ContactPipelineService | None = None,
    worker_label: str = "WORKER",
    crawl_mode: str = "auto",
) -> dict[str, int]:
    own_service = service is None
    active_service = service or ContactPipelineService.create_isolated()
    try:
        jobs = await active_service.claim_pending_jobs(batch_size=batch_size)
        if not jobs:
            return {"claimed": 0, "status": 0}

        job_ids_csv = ",".join(str(j.job_id) for j in jobs)
        print(
            f"[{worker_label}] {len(jobs)} iş alındı (job_ids={job_ids_csv}, mode={crawl_mode}). "
            f"Scrapy başlatılıyor..."
        )

        proc = await asyncio.to_thread(
            subprocess.run,
            [
                sys.executable,
                "-m",
                "scrapy",
                "crawl",
                "company_site",
                "-a",
                f"job_ids={job_ids_csv}",
                "-a",
                f"crawl_mode={crawl_mode}",
            ],
            check=False,
        )
        if proc.returncode != 0:
            for job in jobs:
                await active_service.complete_company_crawl(
                    job_id=job.job_id,
                    status="failed",
                    error_message=f"Scrapy exit code: {proc.returncode}",
                )
        return {"claimed": len(jobs), "status": proc.returncode}
    finally:
        if own_service:
            await active_service.aclose()


async def _worker_async_loop(
    worker_id: int,
    batch_size: int,
    poll: bool,
    poll_interval: float,
    crawl_mode: str,
    stop_event: threading.Event,
) -> dict[str, int]:
    label = f"WORKER-{worker_id}"
    total_claimed = 0
    completed_batches = 0
    failed_batches = 0

    async with ContactPipelineService.create_isolated() as service:
        while not stop_event.is_set():
            stats = await run_worker_batch(
                batch_size=batch_size,
                service=service,
                worker_label=label,
                crawl_mode=crawl_mode,
            )
            if stats["claimed"] == 0:
                if not poll:
                    break
                await asyncio.to_thread(stop_event.wait, poll_interval)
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
    batch_size: int,
    poll: bool,
    poll_interval: float,
    crawl_mode: str,
    stop_event: threading.Event,
) -> dict[str, int]:
    return asyncio.run(
        _worker_async_loop(
            worker_id=worker_id,
            batch_size=batch_size,
            poll=poll,
            poll_interval=poll_interval,
            crawl_mode=crawl_mode,
            stop_event=stop_event,
        )
    )


def run_threaded_workers(
    workers: int = 2,
    batch_size: int = 2,
    poll: bool = False,
    poll_interval: float = 3.0,
    crawl_mode: str = "auto",
) -> dict[str, object]:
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
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="crawl-worker") as executor:
            futures = [
                executor.submit(
                    _worker_thread_entry,
                    worker_id,
                    batch_size,
                    poll,
                    poll_interval,
                    crawl_mode,
                    stop_event,
                )
                for worker_id in range(1, workers + 1)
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
        "workers": workers,
        "total_claimed_jobs": sum(r["claimed_jobs"] for r in worker_results),
        "total_completed_batches": sum(r["completed_batches"] for r in worker_results),
        "total_failed_batches": sum(r["failed_batches"] for r in worker_results),
        "per_worker": worker_results,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Redis/Celery'siz Çoklu Thread Crawl Worker Runner")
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
    args = parser.parse_args()

    summary = run_threaded_workers(
        workers=args.workers,
        batch_size=args.batch_size,
        poll=args.poll,
        poll_interval=args.poll_interval,
        crawl_mode=args.crawl_mode,
    )
    print(f"[RUNNER] Tamamlandı: {summary}")


if __name__ == "__main__":
    main()
