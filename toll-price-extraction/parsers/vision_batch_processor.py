"""
Batch Vision AI Processor with Rate-Limited Multiprocessing.

Processes Gemini Vision API calls at ~10 requests/minute using
a thread pool with token-bucket rate limiting.

Features:
- Configurable RPM (requests per minute)
- Concurrent workers with shared rate limiter
- Automatic retry with exponential backoff
- Progress tracking and ETA
- Graceful interrupt handling (Ctrl+C saves progress)
- Resume capability (skips cached files)
"""

import os
import sys
import time
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from parsers.vision_parser import VisionParser
from models.transaction import TollTransaction
from utils.normalizers import normalize_vehicle_number
from utils.file_utils import extract_vehicle_from_filename


class RateLimiter:
    """Token-bucket rate limiter for API calls."""

    def __init__(self, rpm: int = 10):
        """
        Args:
            rpm: Maximum requests per minute.
        """
        self.rpm = rpm
        self.interval = 60.0 / rpm  # seconds between requests
        self._lock = threading.Lock()
        self._last_request_time = 0.0

    def acquire(self):
        """Block until a request slot is available."""
        with self._lock:
            now = time.time()
            wait_time = self._last_request_time + self.interval - now
            if wait_time > 0:
                time.sleep(wait_time)
            self._last_request_time = time.time()


class BatchProgress:
    """Thread-safe progress tracker."""

    def __init__(self, total: int):
        self.total = total
        self.completed = 0
        self.failed = 0
        self.cached = 0
        self.start_time = time.time()
        self._lock = threading.Lock()

    def mark_completed(self):
        with self._lock:
            self.completed += 1

    def mark_failed(self):
        with self._lock:
            self.failed += 1

    def mark_cached(self):
        with self._lock:
            self.cached += 1

    @property
    def processed(self):
        return self.completed + self.failed + self.cached

    @property
    def api_calls_made(self):
        return self.completed + self.failed

    def eta(self) -> str:
        """Estimate time remaining."""
        elapsed = time.time() - self.start_time
        if self.api_calls_made == 0:
            return "calculating..."
        rate = self.api_calls_made / elapsed  # docs per second
        remaining = self.total - self.processed
        if rate > 0:
            seconds_left = remaining / rate
            return str(timedelta(seconds=int(seconds_left)))
        return "unknown"

    def summary_line(self) -> str:
        elapsed = time.time() - self.start_time
        return (
            f"[{self.processed}/{self.total}] "
            f"✓{self.completed} ✗{self.failed} ⚡{self.cached} cached | "
            f"ETA: {self.eta()} | "
            f"Elapsed: {timedelta(seconds=int(elapsed))}"
        )


class VisionBatchProcessor:
    """
    Process large batches of documents through Gemini Vision API
    with rate limiting and multiprocessing.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = "gemini-3.1-flash-lite",
        cache_dir: Optional[str] = None,
        rpm: int = 10,
        max_workers: int = 3,
        max_retries: int = 3,
    ):
        """
        Args:
            api_key: Google API key (or from GOOGLE_API_KEY env var)
            model: Gemini model to use
            cache_dir: Directory for caching responses
            rpm: Rate limit (requests per minute)
            max_workers: Number of concurrent worker threads
            max_retries: Max retries per failed request
        """
        self.rpm = rpm
        self.max_workers = max_workers
        self.max_retries = max_retries
        self.rate_limiter = RateLimiter(rpm=rpm)
        self._interrupted = False

        # Each worker gets its own VisionParser instance (thread-safe API clients)
        self._api_key = api_key or os.environ.get("GOOGLE_API_KEY")
        self._model = model
        self._cache_dir = cache_dir

    def _create_parser(self) -> VisionParser:
        """Create a VisionParser instance for a worker thread."""
        parser = VisionParser(api_key=self._api_key, model=self._model)
        if self._cache_dir:
            parser.set_cache_dir(self._cache_dir)
        return parser

    def _process_single(
        self, file_path: str, parser: VisionParser, progress: BatchProgress
    ) -> dict:
        """Process a single file with rate limiting and retries."""
        filename = os.path.basename(file_path)

        # Check cache first (no API call needed)
        cached = parser._get_cached_response(file_path)
        if cached:
            progress.mark_cached()
            return {
                "file": file_path,
                "status": "cached",
                "result": cached,
            }

        # Rate-limited API call with retries
        last_error = None
        for attempt in range(1, self.max_retries + 1):
            if self._interrupted:
                return {"file": file_path, "status": "interrupted", "result": None}

            try:
                self.rate_limiter.acquire()
                result = parser.extract(file_path)

                if "error" in result and "rate" in result.get("error", "").lower():
                    # Rate limit hit — back off exponentially
                    backoff = 2 ** attempt * 6  # 12s, 24s, 48s
                    print(f"\n  ⚠️  Rate limited on {filename[:40]}... backing off {backoff}s")
                    time.sleep(backoff)
                    continue

                progress.mark_completed()
                return {"file": file_path, "status": "success", "result": result}

            except Exception as e:
                last_error = str(e)
                if "429" in str(e) or "rate" in str(e).lower():
                    backoff = 2 ** attempt * 6
                    print(f"\n  ⚠️  Rate limit (attempt {attempt}/{self.max_retries}): backing off {backoff}s")
                    time.sleep(backoff)
                elif "500" in str(e) or "503" in str(e):
                    backoff = 2 ** attempt * 3
                    time.sleep(backoff)
                else:
                    break  # Non-retryable error

        progress.mark_failed()
        return {
            "file": file_path,
            "status": "failed",
            "result": {"error": last_error or "Unknown error after retries"},
        }

    def process_batch(
        self,
        file_paths: list[str],
        progress_callback=None,
    ) -> list[dict]:
        """
        Process a batch of files with rate-limited multiprocessing.

        Args:
            file_paths: List of image/PDF file paths to process.
            progress_callback: Optional callback(progress: BatchProgress) called periodically.

        Returns:
            List of dicts with keys: file, status, result
        """
        total = len(file_paths)
        if total == 0:
            return []

        progress = BatchProgress(total)
        results = []
        self._interrupted = False

        print(f"\n  ┌─────────────────────────────────────────────────────┐")
        print(f"  │  BATCH VISION PROCESSOR                              │")
        print(f"  ├─────────────────────────────────────────────────────┤")
        print(f"  │  Files to process:  {total:<32}│")
        print(f"  │  Rate limit:        {self.rpm} requests/minute{' ' * 20}│")
        print(f"  │  Workers:           {self.max_workers:<32}│")
        print(f"  │  Max retries:       {self.max_retries:<32}│")
        est_minutes = total / self.rpm
        print(f"  │  Est. time (API):   ~{est_minutes:.0f} min (excl. cached){' ' * (10 - len(f'{est_minutes:.0f}'))}│")
        print(f"  └─────────────────────────────────────────────────────┘")
        print()

        # Use ThreadPoolExecutor (I/O bound — threads are fine for API calls)
        try:
            with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
                # Each worker has its own parser instance
                parsers = {i: self._create_parser() for i in range(self.max_workers)}
                worker_idx = 0

                futures = {}
                for fp in file_paths:
                    parser = parsers[worker_idx % self.max_workers]
                    worker_idx += 1
                    future = executor.submit(self._process_single, fp, parser, progress)
                    futures[future] = fp

                # Collect results as they complete
                last_print_time = 0
                for future in as_completed(futures):
                    result = future.result()
                    results.append(result)

                    # Print progress every 5 seconds
                    now = time.time()
                    if now - last_print_time > 5:
                        print(f"\r  {progress.summary_line()}", end="", flush=True)
                        last_print_time = now

                    if progress_callback:
                        progress_callback(progress)

        except KeyboardInterrupt:
            self._interrupted = True
            print(f"\n\n  ⚠️  Interrupted by user. Progress saved via cache.")
            print(f"  {progress.summary_line()}")

        # Final progress
        print(f"\r  {progress.summary_line()}")
        print()

        return results

    def results_to_transactions(
        self, results: list[dict], parser: Optional[VisionParser] = None
    ) -> list[TollTransaction]:
        """Convert batch results to TollTransaction objects."""
        if parser is None:
            parser = self._create_parser()

        transactions = []
        for res in results:
            if res["status"] in ("success", "cached") and res["result"]:
                file_path = res["file"]
                fallback_vehicle_raw = extract_vehicle_from_filename(file_path)
                fallback_vehicle = (
                    normalize_vehicle_number(fallback_vehicle_raw) if fallback_vehicle_raw else ""
                )
                txns = parser.convert_to_transaction(res["result"], file_path, fallback_vehicle)
                transactions.extend(txns)
        return transactions


def run_batch_standalone():
    """
    Standalone script to run batch vision processing.

    Usage:
        python -m parsers.vision_batch_processor [--rpm 10] [--workers 3] [--limit 100]
    """
    import argparse

    arg_parser = argparse.ArgumentParser(description="Batch Vision AI Processor")
    arg_parser.add_argument("--rpm", type=int, default=10, help="Requests per minute (default: 10)")
    arg_parser.add_argument("--workers", type=int, default=3, help="Number of worker threads (default: 3)")
    arg_parser.add_argument("--retries", type=int, default=3, help="Max retries per request (default: 3)")
    arg_parser.add_argument("--limit", type=int, default=0, help="Limit number of files to process (0=all)")
    arg_parser.add_argument("--dry-run", action="store_true", help="Show what would be processed without calling API")
    arg_parser.add_argument("--config", default="config.json", help="Config file path")
    args = arg_parser.parse_args()

    # Setup
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.path.insert(0, base_dir)

    config_path = os.path.join(base_dir, args.config)
    with open(config_path) as f:
        config = json.load(f)

    # Load .env
    env_path = os.path.join(base_dir, "../internal input data/.env")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and "=" in line and not line.startswith("#"):
                    key, val = line.split("=", 1)
                    os.environ.setdefault(key.strip(), val.strip())

    # Discover files that need vision processing
    from parsers.format_detector import detect_format
    from utils.file_utils import discover_files
    from utils.manifest import ProcessingManifest

    print("=" * 60)
    print("  BATCH VISION AI PROCESSOR")
    print("=" * 60)
    print()

    # Find all input files
    all_files = []
    for dir_name, dir_path in config["input_dirs"].items():
        resolved = os.path.abspath(os.path.join(base_dir, dir_path))
        files = discover_files(resolved, extensions=[".pdf", ".jpeg", ".jpg", ".png"])
        all_files.extend(files)

    # Filter to only vision-needing files
    manifest_path = os.path.abspath(
        os.path.join(base_dir, config["output_dir"], "processing_manifest.json")
    )
    manifest = ProcessingManifest(manifest_path)
    unprocessed = manifest.filter_unprocessed(all_files)

    image_files = []
    for fp in unprocessed:
        ext = os.path.splitext(fp)[1].lower()
        if ext in (".jpeg", ".jpg", ".png"):
            image_files.append(fp)
        elif ext == ".pdf":
            fmt = detect_format(fp)
            if fmt in ("scanned_image", "unknown"):
                image_files.append(fp)

    print(f"  Total unprocessed files: {len(unprocessed)}")
    print(f"  Files needing Vision AI: {len(image_files)}")

    if args.limit > 0:
        image_files = image_files[:args.limit]
        print(f"  Limited to: {args.limit} files")

    if args.dry_run:
        print(f"\n  [DRY RUN] Would process {len(image_files)} files at {args.rpm} RPM")
        est_minutes = len(image_files) / args.rpm
        print(f"  Estimated time: ~{est_minutes:.0f} minutes")
        print(f"  Estimated cost: ~${len(image_files) * 0.0013:.2f} USD")
        return

    # Initialize batch processor
    vision_config = config.get("vision_ai", {})
    cache_dir = os.path.abspath(
        os.path.join(base_dir, config["cache_dir"], "vision_responses")
    )

    processor = VisionBatchProcessor(
        api_key=os.environ.get(vision_config.get("api_key_env_var", "GOOGLE_API_KEY")),
        model=vision_config.get("model", "gemini-3.1-flash-lite"),
        cache_dir=cache_dir,
        rpm=args.rpm,
        max_workers=args.workers,
        max_retries=args.retries,
    )

    # Estimate cost
    parser_for_estimate = processor._create_parser()
    cost = parser_for_estimate.estimate_cost(image_files)
    print(f"\n  Cost estimate: ${cost['estimated_total_cost_usd']} USD (₹{cost['estimated_total_cost_inr']} INR)")
    print(f"  Documents to call API: {cost['to_process']}")

    if cost["to_process"] == 0:
        print("  ✓ All files already cached!")
        return

    confirm = input("\n  Proceed? (y/n): ").strip().lower()
    if confirm != "y":
        print("  Cancelled.")
        return

    # Process
    results = processor.process_batch(image_files)

    # Convert to transactions and save
    transactions = processor.results_to_transactions(results)

    # Update manifest
    for res in results:
        if res["status"] in ("success", "cached"):
            manifest.mark_processed(res["file"], 1)
        elif res["status"] == "failed":
            manifest.mark_processed(
                res["file"], 0, status="failed",
                error_message=res["result"].get("error", "unknown")
            )
    manifest.save()

    # Write output
    if transactions:
        from main import write_output_csv
        output_dir = os.path.abspath(os.path.join(base_dir, config["output_dir"]))
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = os.path.join(output_dir, f"vision_batch_{timestamp}.csv")
        write_output_csv(transactions, output_path)

    # Summary
    success = sum(1 for r in results if r["status"] == "success")
    cached = sum(1 for r in results if r["status"] == "cached")
    failed = sum(1 for r in results if r["status"] == "failed")

    print(f"\n  ┌─────────────────────────────────────────┐")
    print(f"  │  BATCH COMPLETE                          │")
    print(f"  ├─────────────────────────────────────────┤")
    print(f"  │  API calls (success):  {success:<18}│")
    print(f"  │  From cache:           {cached:<18}│")
    print(f"  │  Failed:               {failed:<18}│")
    print(f"  │  Transactions output:  {len(transactions):<18}│")
    print(f"  └─────────────────────────────────────────┘")


if __name__ == "__main__":
    run_batch_standalone()
