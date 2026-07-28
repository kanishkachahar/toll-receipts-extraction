"""
Toll Price Extraction Pipeline — Main Orchestrator.

Rerunnable pipeline that:
1. Discovers input files (FASTag PDFs, physical slips, images)
2. Classifies and routes to appropriate parsers
3. Enriches with vehicle mapping and plaza codes
4. Detects journey direction (single/return)
5. Outputs validated CSV with confidence scoring

Usage:
    python main.py                    # Run full pipeline
    python main.py --skip-vision      # Skip Vision AI processing
    python main.py --force            # Reprocess all files (ignore manifest)
"""

import argparse
import csv
import json
import os
import sys
from datetime import datetime
from pathlib import Path

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from models.transaction import TollTransaction
from parsers.format_detector import detect_format
from parsers.base import init_parsers, get_parser
from parsers.vision_parser import VisionParser
from processors.vehicle_mapper import VehicleMapper
from processors.direction_detector import DirectionDetector
from processors.plaza_code_mapper import PlazaCodeMapper
from processors.confidence_scorer import ConfidenceScorer
from utils.manifest import ProcessingManifest
from utils.file_utils import (
    discover_files,
    extract_images_from_pdf,
    extract_vehicle_from_filename,
    is_pdf_scanned,
)
from utils.normalizers import normalize_vehicle_number


def load_config(config_path: str) -> dict:
    """Load pipeline configuration."""
    with open(config_path, "r") as f:
        return json.load(f)


def resolve_path(base_dir: str, relative_path: str) -> str:
    """Resolve a relative path against the base directory."""
    return os.path.abspath(os.path.join(base_dir, relative_path))


def write_output_csv(transactions: list[TollTransaction], output_path: str):
    """Write the final output CSV."""
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    fieldnames = [
        "toll_plaza_name",
        "toll_plaza_code",
        "toll_plaza_code_source",
        "vehicle_number",
        "vehicle_type",
        "normalized_category",
        "actual_vehicle_category",
        "amount",
        "direction",
        "date",
        "source",
        "confidence",
        "needs_review",
        "review_reason",
        "source_file",
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()

        for txn in transactions:
            row = {
                "toll_plaza_name": txn.toll_plaza_name,
                "toll_plaza_code": txn.toll_plaza_code or "",
                "toll_plaza_code_source": txn.toll_plaza_code_source or "",
                "vehicle_number": txn.vehicle_number,
                "vehicle_type": txn.vehicle_type or "",
                "normalized_category": txn.normalized_category or "",
                "actual_vehicle_category": txn.actual_vehicle_category or "",
                "amount": txn.amount,
                "direction": txn.direction or "",
                "date": txn.date.isoformat() if txn.date else "",
                "source": txn.source,
                "confidence": txn.confidence,
                "needs_review": txn.needs_review,
                "review_reason": txn.review_reason or "",
                "source_file": txn.source_file,
            }
            writer.writerow(row)

    print(f"\n  ✓ Output CSV written: {output_path} ({len(transactions)} records)")


def write_review_queue(transactions: list[TollTransaction], output_path: str):
    """Write a CSV of records that need human review."""
    flagged = [t for t in transactions if t.needs_review]
    if not flagged:
        print("  ✓ No records flagged for review!")
        return

    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    fieldnames = [
        "source_file",
        "toll_plaza_name",
        "toll_plaza_code",
        "vehicle_number",
        "amount",
        "direction",
        "date",
        "confidence",
        "review_reason",
        "source",
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()

        for txn in flagged:
            writer.writerow({
                "source_file": txn.source_file,
                "toll_plaza_name": txn.toll_plaza_name,
                "toll_plaza_code": txn.toll_plaza_code or "",
                "vehicle_number": txn.vehicle_number,
                "amount": txn.amount,
                "direction": txn.direction or "",
                "date": txn.date.isoformat() if txn.date else "",
                "confidence": txn.confidence,
                "review_reason": txn.review_reason or "",
                "source": txn.source,
            })

    print(f"  ✓ Review queue written: {output_path} ({len(flagged)} records need review)")


def apply_corrections():
    """
    Apply manual corrections from review_corrections.csv to the main output CSV.
    
    Workflow:
    1. Open output/review_queue.csv
    2. Make corrections (fix plaza names, amounts, etc.)
    3. Save as output/review_corrections.csv
    4. Run: python3 main.py --apply-corrections
    
    Matching is done by: source_file + vehicle_number + date
    Corrected fields: toll_plaza_name, toll_plaza_code, amount, vehicle_number, direction
    
    After applying, records are marked as needs_review=False, confidence=high.
    """
    base_dir = os.path.dirname(os.path.abspath(__file__))
    config = load_config(os.path.join(base_dir, "config.json"))
    output_dir = resolve_path(base_dir, config["output_dir"])

    corrections_path = os.path.join(output_dir, "review_corrections.csv")
    output_path = os.path.join(output_dir, "extracted_toll_data.csv")

    if not os.path.exists(corrections_path):
        print(f"  ✗ No corrections file found at: {corrections_path}")
        print(f"    To use this feature:")
        print(f"    1. Open output/review_queue.csv")
        print(f"    2. Make your corrections")
        print(f"    3. Save as output/review_corrections.csv")
        print(f"    4. Run: python3 main.py --apply-corrections")
        return

    if not os.path.exists(output_path):
        print(f"  ✗ No output CSV found. Run the pipeline first.")
        return

    import pandas as pd

    # Load files
    corrections_df = pd.read_csv(corrections_path, dtype=str)
    output_df = pd.read_csv(output_path, dtype=str)

    print(f"  Corrections file: {len(corrections_df)} records")
    print(f"  Output file: {len(output_df)} records")

    # Apply corrections row by row
    applied = 0
    not_found = 0

    for _, corr_row in corrections_df.iterrows():
        # Match on source_file + date (most unique combination)
        mask = (output_df["source_file"] == corr_row.get("source_file", ""))

        if "date" in corr_row and pd.notna(corr_row["date"]) and corr_row["date"]:
            mask = mask & (output_df["date"] == corr_row["date"])

        if "vehicle_number" in corr_row and pd.notna(corr_row["vehicle_number"]) and corr_row["vehicle_number"]:
            mask = mask & (output_df["vehicle_number"] == corr_row["vehicle_number"])

        # If multiple matches, narrow by original amount
        matches = output_df[mask]
        if len(matches) > 1 and "amount" in corr_row and pd.notna(corr_row["amount"]):
            mask = mask & (output_df["amount"] == corr_row["amount"])
            matches = output_df[mask]

        if len(matches) == 0:
            not_found += 1
            continue

        # Apply corrections to matched rows
        for idx in matches.index:
            if "toll_plaza_name" in corr_row and pd.notna(corr_row["toll_plaza_name"]) and corr_row["toll_plaza_name"]:
                output_df.at[idx, "toll_plaza_name"] = corr_row["toll_plaza_name"]

            if "toll_plaza_code" in corr_row and pd.notna(corr_row["toll_plaza_code"]) and corr_row["toll_plaza_code"]:
                output_df.at[idx, "toll_plaza_code"] = corr_row["toll_plaza_code"]
                output_df.at[idx, "toll_plaza_code_source"] = "manual_correction"

            if "direction" in corr_row and pd.notna(corr_row.get("direction")) and corr_row.get("direction"):
                output_df.at[idx, "direction"] = corr_row["direction"]

            # Mark as reviewed
            output_df.at[idx, "needs_review"] = "False"
            output_df.at[idx, "confidence"] = "high"
            output_df.at[idx, "review_reason"] = "manually_corrected"

            applied += 1

    # Save updated output
    output_df.to_csv(output_path, index=False)

    print(f"\n  ✓ Applied {applied} corrections to {output_path}")
    if not_found > 0:
        print(f"  ⚠️  {not_found} correction rows could not be matched to output records")

    # Regenerate review queue (only records still needing review)
    still_review = output_df[output_df["needs_review"] == "True"]
    review_path = os.path.join(output_dir, "review_queue.csv")
    still_review.to_csv(review_path, index=False)
    print(f"  ✓ Updated review queue: {len(still_review)} records remaining")


def main():
    parser = argparse.ArgumentParser(description="Toll Price Extraction Pipeline")
    parser.add_argument("--skip-vision", action="store_true", help="Skip Vision AI processing for images")
    parser.add_argument("--force", action="store_true", help="Reprocess all files (ignore manifest)")
    parser.add_argument("--config", default="config.json", help="Path to config file")
    parser.add_argument("--apply-corrections", action="store_true", help="Apply corrections from review_corrections.csv to output")
    parser.add_argument("--rebuild-csv", action="store_true", help="Rebuild final CSV from transactions_log.jsonl (recovery mode)")
    args = parser.parse_args()

    # Handle corrections mode separately
    if args.apply_corrections:
        apply_corrections()
        return

    # Handle rebuild-csv mode — regenerate CSV from JSONL log
    if args.rebuild_csv:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        config = load_config(os.path.join(base_dir, "config.json"))
        output_dir = resolve_path(base_dir, config["output_dir"])
        txn_log_path = os.path.join(output_dir, "transactions_log.jsonl")

        if not os.path.exists(txn_log_path):
            print(f"  ✗ No transactions log found at: {txn_log_path}")
            return

        print(f"  Rebuilding CSV from: {txn_log_path}")
        transactions = []
        with open(txn_log_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        row = json.loads(line)
                        transactions.append(row)
                    except json.JSONDecodeError:
                        continue

        # Write directly as CSV (already flat dicts)
        output_path = os.path.join(output_dir, "extracted_toll_data.csv")
        os.makedirs(output_dir, exist_ok=True)
        fieldnames = [
            "toll_plaza_name", "toll_plaza_code", "toll_plaza_code_source",
            "vehicle_number", "vehicle_type", "normalized_category",
            "actual_vehicle_category", "amount", "direction", "date",
            "source", "confidence", "needs_review", "review_reason", "source_file",
        ]
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            for row in transactions:
                writer.writerow(row)

        print(f"  ✓ Rebuilt CSV: {output_path} ({len(transactions)} records)")
        return

    # Setup
    base_dir = os.path.dirname(os.path.abspath(__file__))
    config = load_config(os.path.join(base_dir, args.config))

    print("=" * 70)
    print("  TOLL PRICE EXTRACTION PIPELINE")
    print("=" * 70)
    print(f"  Run time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print()

    # Initialize components
    print("Phase 1: Initializing...")
    init_parsers()

    # Load API key from .env if not in environment
    env_path = resolve_path(base_dir, "../internal input data/.env")
    if os.path.exists(env_path):
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and "=" in line and not line.startswith("#"):
                    key, val = line.split("=", 1)
                    os.environ.setdefault(key.strip(), val.strip())

    manifest_path = resolve_path(base_dir, os.path.join(config["output_dir"], "processing_manifest.json"))
    manifest = ProcessingManifest(manifest_path)

    vehicle_mapper = VehicleMapper(
        repo_csv_pattern=resolve_path(base_dir, config["vehicle_mapping"]["repo_csv_pattern"]),
        type_mapping_file=resolve_path(base_dir, config["vehicle_mapping"]["type_mapping_file"]),
    )

    # Phase 2: Discover files
    print("\nPhase 2: Discovering input files...")
    all_files = []
    for dir_name, dir_path in config["input_dirs"].items():
        resolved = resolve_path(base_dir, dir_path)
        files = discover_files(resolved, extensions=[".pdf", ".jpeg", ".jpg", ".png"])
        all_files.extend(files)
        print(f"  {dir_name}: {len(files)} files")

    print(f"  Total: {len(all_files)} files")

    # Filter unprocessed (unless --force)
    if args.force:
        files_to_process = all_files
        print(f"  --force mode: processing all {len(files_to_process)} files")
    else:
        files_to_process = manifest.filter_unprocessed(all_files)
        skipped = len(all_files) - len(files_to_process)
        if skipped > 0:
            print(f"  Skipping {skipped} already-processed files")
        print(f"  Files to process: {len(files_to_process)}")

    if not files_to_process:
        print("\n  ✓ All files already processed. Nothing to do.")
        print("    Use --force to reprocess everything.")
        # Still regenerate output from manifest
        # (Fall through to output generation)

    # Phase 3+4: Classify, parse, and log — streaming per file
    # Each file is classified → parsed → logged to JSONL immediately.
    # This ensures progress is saved even if the process is interrupted.
    print("\nPhase 3: Classify + Parse (streaming, per-file logging)...")
    all_transactions: list[TollTransaction] = []
    image_files = []

    output_dir = resolve_path(base_dir, config["output_dir"])
    os.makedirs(output_dir, exist_ok=True)
    txn_log_path = os.path.join(output_dir, "transactions_log.jsonl")

    # Clear log on --force to avoid duplicates
    if args.force and os.path.exists(txn_log_path):
        os.remove(txn_log_path)
        print(f"  (Cleared previous transaction log)")

    digital_count = 0
    digital_success = 0
    digital_failed = 0

    # Open JSONL log in append mode for streaming writes
    with open(txn_log_path, "a", encoding="utf-8") as txn_log:
        for i, file_path in enumerate(files_to_process):
            ext = os.path.splitext(file_path)[1].lower()

            # --- Classification ---
            if ext in (".jpeg", ".jpg", ".png"):
                image_files.append(file_path)
                continue
            elif ext == ".pdf":
                fmt = detect_format(file_path)
                if fmt == "scanned_image":
                    image_files.append(file_path)
                    continue
                elif fmt == "unknown":
                    image_files.append(file_path)  # Route to vision as fallback
                    continue
                # else: it's a digital format — parse immediately
            else:
                continue

            # --- Parsing (digital files only) ---
            digital_count += 1
            p = get_parser(fmt)
            if not p:
                manifest.mark_processed(file_path, 0, status="failed", error_message=f"No parser for format: {fmt}")
                digital_failed += 1
                continue

            try:
                transactions = p.parse(file_path)
                all_transactions.extend(transactions)
                manifest.mark_processed(file_path, len(transactions))

                # Log each transaction to JSONL immediately
                for txn in transactions:
                    txn_dict = {
                        "toll_plaza_name": txn.toll_plaza_name,
                        "toll_plaza_code": txn.toll_plaza_code or "",
                        "toll_plaza_code_source": txn.toll_plaza_code_source or "",
                        "vehicle_number": txn.vehicle_number,
                        "vehicle_type": txn.vehicle_type or "",
                        "normalized_category": txn.normalized_category or "",
                        "actual_vehicle_category": txn.actual_vehicle_category or "",
                        "amount": txn.amount,
                        "direction": txn.direction or "",
                        "date": txn.date.isoformat() if txn.date else "",
                        "source": txn.source,
                        "confidence": txn.confidence,
                        "needs_review": txn.needs_review,
                        "review_reason": txn.review_reason or "",
                        "source_file": txn.source_file,
                    }
                    txn_log.write(json.dumps(txn_dict) + "\n")

                if transactions:
                    digital_success += 1
                else:
                    manifest.mark_processed(file_path, 0, status="failed", error_message="No transactions extracted")
                    digital_failed += 1

            except Exception as e:
                manifest.mark_processed(file_path, 0, status="failed", error_message=str(e))
                digital_failed += 1

            # Progress indicator every 50 files
            if digital_count % 50 == 0:
                print(f"  [{digital_count}] ✓{digital_success} ✗{digital_failed} | {len(all_transactions)} txns | Images queued: {len(image_files)}")

            # Save manifest periodically (every 100 digital files)
            if digital_count % 100 == 0:
                manifest.save()

    # Save manifest after all classification/parsing
    manifest.save()

    print(f"\n  Classification + Parsing complete:")
    print(f"    Digital parsed: {digital_count} (✓{digital_success} ✗{digital_failed})")
    print(f"    Image (needs Vision AI): {len(image_files)}")
    print(f"    Transactions logged: {len(all_transactions)}")
    print(f"    Log file: {txn_log_path}")

    # Phase 5: Process image files (with budget gate + batch multiprocessing)
    if image_files and not args.skip_vision:
        print("\nPhase 5: Vision AI Processing...")
        vision_config = config.get("vision_ai", {})
        cache_dir = resolve_path(base_dir, os.path.join(config["cache_dir"], "vision_responses"))

        vision_parser = VisionParser(
            api_key=os.environ.get(vision_config.get("api_key_env_var", "GOOGLE_API_KEY")),
            model=vision_config.get("model", "gemini-3.1-flash-lite"),
        )
        vision_parser.set_cache_dir(cache_dir)

        # Track vision transactions separately
        vision_transactions: list[TollTransaction] = []

        # Estimate cost
        cost_estimate = vision_parser.estimate_cost(image_files)

        print(f"\n  ┌─────────────────────────────────────────────┐")
        print(f"  │  VISION AI BUDGET GATE                       │")
        print(f"  ├─────────────────────────────────────────────┤")
        print(f"  │  Total image files: {cost_estimate['total_files']:<23}│")
        print(f"  │  Already cached:    {cost_estimate['already_cached']:<23}│")
        print(f"  │  To process:        {cost_estimate['to_process']:<23}│")
        print(f"  │  Est. cost (USD):   ${cost_estimate['estimated_total_cost_usd']:<22}│")
        print(f"  │  Est. cost (INR):   ₹{cost_estimate['estimated_total_cost_inr']:<22}│")
        print(f"  │  Avg per document:  ${cost_estimate['avg_cost_per_document_usd']:<22}│")
        print(f"  │  {cost_estimate['pricing_note']:<43}│")
        print(f"  └─────────────────────────────────────────────┘")

        if cost_estimate["to_process"] > 0:
            confirm = input("\n  Proceed with Vision AI processing? (y/n): ").strip().lower()
            if confirm != "y":
                print("  → Skipping Vision AI processing")
                for img_path in image_files:
                    manifest.mark_processed(img_path, 0, status="skipped", error_message="User declined Vision AI")
            else:
                # Use batch processor with rate-limited multiprocessing
                from parsers.vision_batch_processor import VisionBatchProcessor

                batch_rpm = vision_config.get("batch_rpm", 10)
                batch_workers = vision_config.get("batch_workers", 3)

                processor = VisionBatchProcessor(
                    api_key=os.environ.get(vision_config.get("api_key_env_var", "GOOGLE_API_KEY")),
                    model=vision_config.get("model", "gemini-3.1-flash-lite"),
                    cache_dir=cache_dir,
                    rpm=batch_rpm,
                    max_workers=batch_workers,
                    max_retries=3,
                )

                results = processor.process_batch(image_files)

                # Convert results to transactions and log to JSONL
                vision_transactions = processor.results_to_transactions(results)
                all_transactions.extend(vision_transactions)

                # Log vision transactions to JSONL
                with open(txn_log_path, "a", encoding="utf-8") as txn_log:
                    for txn in vision_transactions:
                        txn_dict = {
                            "toll_plaza_name": txn.toll_plaza_name,
                            "toll_plaza_code": txn.toll_plaza_code or "",
                            "toll_plaza_code_source": txn.toll_plaza_code_source or "",
                            "vehicle_number": txn.vehicle_number,
                            "vehicle_type": txn.vehicle_type or "",
                            "normalized_category": txn.normalized_category or "",
                            "actual_vehicle_category": txn.actual_vehicle_category or "",
                            "amount": txn.amount,
                            "direction": txn.direction or "",
                            "date": txn.date.isoformat() if txn.date else "",
                            "source": txn.source,
                            "confidence": txn.confidence,
                            "needs_review": txn.needs_review,
                            "review_reason": txn.review_reason or "",
                            "source_file": txn.source_file,
                        }
                        txn_log.write(json.dumps(txn_dict) + "\n")

                # Update manifest
                for res in results:
                    fp = res["file"]
                    if res["status"] in ("success", "cached"):
                        # Count transactions for this file
                        fallback_v = extract_vehicle_from_filename(fp)
                        fallback_v = normalize_vehicle_number(fallback_v) if fallback_v else ""
                        txns = vision_parser.convert_to_transaction(
                            res["result"], fp, fallback_v
                        )
                        manifest.mark_processed(fp, len(txns))
                    elif res["status"] == "failed":
                        manifest.mark_processed(
                            fp, 0, status="failed",
                            error_message=res["result"].get("error", "unknown")
                        )
                    elif res["status"] == "interrupted":
                        pass  # Don't mark — will be retried next run
        else:
            print("  ✓ All images already cached — using cached results")
            with open(txn_log_path, "a", encoding="utf-8") as txn_log:
                for img_path in image_files:
                    fallback_vehicle_raw = extract_vehicle_from_filename(img_path)
                    fallback_vehicle = normalize_vehicle_number(fallback_vehicle_raw) if fallback_vehicle_raw else ""
                    result = vision_parser.extract(img_path)
                    txns = vision_parser.convert_to_transaction(result, img_path, fallback_vehicle)
                    all_transactions.extend(txns)
                    vision_transactions.extend(txns)
                    manifest.mark_processed(img_path, len(txns))

                    # Log to JSONL
                    for txn in txns:
                        txn_dict = {
                            "toll_plaza_name": txn.toll_plaza_name,
                            "toll_plaza_code": txn.toll_plaza_code or "",
                            "toll_plaza_code_source": txn.toll_plaza_code_source or "",
                            "vehicle_number": txn.vehicle_number,
                            "vehicle_type": txn.vehicle_type or "",
                            "normalized_category": txn.normalized_category or "",
                            "actual_vehicle_category": txn.actual_vehicle_category or "",
                            "amount": txn.amount,
                            "direction": txn.direction or "",
                            "date": txn.date.isoformat() if txn.date else "",
                            "source": txn.source,
                            "confidence": txn.confidence,
                            "needs_review": txn.needs_review,
                            "review_reason": txn.review_reason or "",
                            "source_file": txn.source_file,
                        }
                        txn_log.write(json.dumps(txn_dict) + "\n")

        # Write separate CSV for Vision AI extracted data
        if vision_transactions:
            vision_csv_path = os.path.join(resolve_path(base_dir, config["output_dir"]), "vision_extracted_data.csv")
            write_output_csv(vision_transactions, vision_csv_path)
            print(f"  ✓ Vision AI data written separately to: vision_extracted_data.csv ({len(vision_transactions)} records)")

    elif image_files and args.skip_vision:
        print(f"\n  → Skipping {len(image_files)} image files (--skip-vision)")
        for img_path in image_files:
            manifest.mark_processed(img_path, 0, status="skipped", error_message="Vision AI skipped by user")

    # Phase 6: Post-processing
    print(f"\nPhase 6: Post-processing ({len(all_transactions)} total records)...")

    # 6a. Vehicle mapping
    print("  6a. Vehicle type mapping...")
    for txn in all_transactions:
        vehicle_mapper.enrich(txn)

    unmapped = vehicle_mapper.get_unmapped_summary()
    if unmapped["total_unmapped"] > 0:
        print(f"      ⚠️  {unmapped['total_unmapped']} unique vehicles not found in mapping")

    # 6b. Plaza code mapping
    print("  6b. Plaza code mapping...")
    plaza_mapper = PlazaCodeMapper()
    plaza_mapper.build_from_transactions(all_transactions)
    plaza_mapper.apply_to_transactions(all_transactions)

    # 6c. Direction detection
    print("  6c. Direction detection (single/return)...")
    direction_detector = DirectionDetector(
        window_hours=config.get("direction_detection", {}).get("window_hours", 24)
    )
    direction_detector.classify(all_transactions)
    dir_stats = direction_detector.get_stats(all_transactions)
    print(f"      Single: {dir_stats['single']}, Return: {dir_stats['return']}")

    # 6d. Confidence scoring
    print("  6d. Confidence scoring...")
    confidence_scorer = ConfidenceScorer()
    confidence_scorer.score(all_transactions)
    conf_stats = confidence_scorer.get_stats(all_transactions)
    print(f"      High: {conf_stats['high_confidence']}, Medium: {conf_stats['medium_confidence']}, Low: {conf_stats['low_confidence']}")
    print(f"      Needs review: {conf_stats['needs_review']}")

    # 6e. Vehicle number cross-validation (filename vs extracted)
    print("  6e. Vehicle number cross-validation (filename vs PDF content)...")
    filename_mismatch_count = 0
    filename_filled_count = 0
    for txn in all_transactions:
        filename_vehicle_raw = extract_vehicle_from_filename(txn.source_file)
        if not filename_vehicle_raw:
            continue
        filename_vehicle = normalize_vehicle_number(filename_vehicle_raw)

        if not txn.vehicle_number:
            # PDF didn't contain vehicle number — fill from filename, flag for review
            txn.vehicle_number = filename_vehicle
            txn.vehicle_number_raw = filename_vehicle_raw
            txn.needs_review = True
            existing_reason = txn.review_reason or ""
            fill_reason = "vehicle_filled_from_filename"
            txn.review_reason = f"{existing_reason} | {fill_reason}".strip(" | ") if existing_reason else fill_reason
            filename_filled_count += 1
        else:
            # Both exist — compare
            if txn.vehicle_number != filename_vehicle:
                # Mismatch: keep the inner (PDF) vehicle number, flag for review
                txn.needs_review = True
                existing_reason = txn.review_reason or ""
                mismatch_reason = f"vehicle_mismatch_filename: {filename_vehicle}"
                txn.review_reason = f"{existing_reason} | {mismatch_reason}".strip(" | ") if existing_reason else mismatch_reason
                filename_mismatch_count += 1

    if filename_filled_count > 0:
        print(f"      Filled {filename_filled_count} empty vehicle numbers from filenames")
    if filename_mismatch_count > 0:
        print(f"      ⚠️  {filename_mismatch_count} vehicle number mismatches (filename vs PDF) — flagged for review")

    # 6f. Re-run vehicle mapping for records that got vehicle numbers from filenames
    if filename_filled_count > 0 or filename_mismatch_count > 0:
        print("  6f. Re-mapping vehicle types for updated vehicle numbers...")
        remapped = 0
        for txn in all_transactions:
            if not txn.vehicle_type and txn.vehicle_number:
                vehicle_mapper.enrich(txn)
                if txn.vehicle_type:
                    remapped += 1
        if remapped > 0:
            print(f"      Mapped {remapped} additional vehicles after filename fill")

    # Phase 7: Output
    print("\nPhase 7: Writing outputs...")
    output_dir = resolve_path(base_dir, config["output_dir"])

    write_output_csv(all_transactions, os.path.join(output_dir, "extracted_toll_data.csv"))
    write_review_queue(all_transactions, os.path.join(output_dir, "review_queue.csv"))
    plaza_mapper.write_mapping(os.path.join(output_dir, "toll_plaza_code_mapping.csv"))

    # Save manifest
    manifest.save()
    print(f"  ✓ Processing manifest saved")

    # Summary
    print("\n" + "=" * 70)
    print("  PIPELINE COMPLETE")
    print("=" * 70)
    print(f"  Total records extracted: {len(all_transactions)}")
    print(f"  Records needing review:  {conf_stats['needs_review']}")
    print(f"  Unique toll plazas:      {len(set(t.toll_plaza_name for t in all_transactions))}")
    print(f"  Unique vehicles:         {len(set(t.vehicle_number for t in all_transactions))}")
    print(f"  Date range:              ", end="")
    dates = [t.date for t in all_transactions if t.date]
    if dates:
        print(f"{min(dates).strftime('%d/%m/%Y')} → {max(dates).strftime('%d/%m/%Y')}")
    else:
        print("N/A")
    print()


if __name__ == "__main__":
    main()
