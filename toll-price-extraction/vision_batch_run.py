"""
Vertex AI Batch Prediction for Toll Document Extraction.

Similar to address_dedup_gemini_batch_run.ipynb — uses Vertex AI Batch API
to process toll images/PDFs at 50% cost discount.

Workflow:
1. Discover files needing Vision AI processing
2. Upload files to GCS bucket
3. Create JSONL with fileData references (gs:// URIs)
4. Submit batch job via google-genai SDK
5. Poll for completion
6. Download results and parse into transactions

Prerequisites:
    pip install google-genai google-cloud-storage tqdm pandas

Usage:
    python vision_batch_run.py --step prepare     # Upload files + create JSONL
    python vision_batch_run.py --step submit       # Submit batch job
    python vision_batch_run.py --step status       # Check job status
    python vision_batch_run.py --step download     # Download + parse results
    python vision_batch_run.py --step all          # Run full pipeline
"""

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from tqdm import tqdm

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from parsers.format_detector import detect_format
from utils.file_utils import discover_files, extract_vehicle_from_filename
from utils.normalizers import normalize_vehicle_number
from utils.manifest import ProcessingManifest


# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_CONFIG = {
    "gcp_project": os.environ.get("GCP_PROJECT", ""),
    "gcp_location": "global",
    "gcs_bucket": os.environ.get("GCS_BUCKET", ""),
    "gcs_input_prefix": "toll-batch-input/files",
    "gcs_jsonl_prefix": "toll-batch-input/requests",
    "gcs_output_prefix": "toll-batch-output",
    "model": "gemini-2.5-flash",
    "batch_display_name": "toll-document-extraction",
    "local_jsonl_dir": "data/batch_request",
    "local_output_dir": "data/batch_output",
    "batch_job_file": "data/batch_job_state.json",
}


def load_pipeline_config():
    """Load the main pipeline config."""
    base_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = os.path.join(base_dir, "config.json")
    with open(config_path) as f:
        return json.load(f)


def resolve_path(base_dir: str, relative_path: str) -> str:
    return os.path.abspath(os.path.join(base_dir, relative_path))


def load_prompt():
    """Load the Gemini prompt from file."""
    prompt_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gemini_prompt.txt")
    with open(prompt_path) as f:
        return f.read().strip()


# ─────────────────────────────────────────────────────────────────────────────
# Step 1: Discover files needing Vision AI
# ─────────────────────────────────────────────────────────────────────────────

def discover_vision_files(pipeline_config: dict, force: bool = False) -> list[str]:
    """Find all files that need Vision AI processing (not yet extracted)."""
    base_dir = os.path.dirname(os.path.abspath(__file__))

    # Get manifest to check what's already processed
    manifest_path = resolve_path(base_dir, os.path.join(pipeline_config["output_dir"], "processing_manifest.json"))
    manifest = ProcessingManifest(manifest_path)

    # Discover all input files
    all_files = []
    for dir_name, dir_path in pipeline_config["input_dirs"].items():
        resolved = resolve_path(base_dir, dir_path)
        if os.path.isdir(resolved):
            files = discover_files(resolved, extensions=[".pdf", ".jpeg", ".jpg", ".png"])
            all_files.extend(files)

    # Filter unprocessed
    if not force:
        all_files = manifest.filter_unprocessed(all_files)

    # Keep only files that need Vision AI
    vision_files = []
    for fp in tqdm(all_files, desc="Classifying files"):
        ext = os.path.splitext(fp)[1].lower()
        if ext in (".jpeg", ".jpg", ".png"):
            vision_files.append(fp)
        elif ext == ".pdf":
            fmt = detect_format(fp)
            if fmt in ("scanned_image", "unknown"):
                vision_files.append(fp)

    return vision_files


# ─────────────────────────────────────────────────────────────────────────────
# Step 2: Upload files to GCS + Create JSONL
# ─────────────────────────────────────────────────────────────────────────────

def prepare_batch(vision_files: list[str], config: dict, limit: int = 0) -> str:
    """
    Upload files to GCS and create the JSONL batch request file.
    
    Returns path to the local JSONL file.
    """
    from google.cloud import storage

    if limit > 0:
        vision_files = vision_files[:limit]

    project = config["gcp_project"]
    bucket_name = config["gcs_bucket"]
    input_prefix = config["gcs_input_prefix"]
    jsonl_prefix = config["gcs_jsonl_prefix"]
    local_jsonl_dir = config["local_jsonl_dir"]

    # Initialize GCS
    storage_client = storage.Client(project=project)
    bucket = storage_client.bucket(bucket_name)

    # Load prompt
    prompt_text = load_prompt()

    # Generation config (matching your address dedup pattern)
    response_schema = {
        "type": "object",
        "properties": {
            "confidence": {"type": "string"},
            "document_type": {"type": "array", "items": {"type": "string"}},
        },
    }

    generation_config = {
        "temperature": 0,
        "maxOutputTokens": 65536,
    }

    # Prepare local JSONL directory
    os.makedirs(local_jsonl_dir, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    jsonl_filename = f"batch_toll_extraction_{timestamp}.jsonl"
    local_jsonl_path = os.path.join(local_jsonl_dir, jsonl_filename)

    # Upload files and create JSONL entries
    print(f"\n  Uploading {len(vision_files)} files to gs://{bucket_name}/{input_prefix}/...")
    print(f"  Creating JSONL at: {local_jsonl_path}")

    uploaded_count = 0
    skipped_count = 0

    with open(local_jsonl_path, "w") as jsonl_file:
        for fp in tqdm(vision_files, desc="Uploading & preparing"):
            filename = os.path.basename(fp)
            ext = os.path.splitext(fp)[1].lower()

            # Determine MIME type
            mime_map = {
                ".jpeg": "image/jpeg",
                ".jpg": "image/jpeg",
                ".png": "image/png",
                ".pdf": "application/pdf",
            }
            mime_type = mime_map.get(ext, "application/pdf")

            # GCS path for this file
            gcs_blob_path = f"{input_prefix}/{filename}"
            blob = bucket.blob(gcs_blob_path)

            # Upload only if not already there
            if not blob.exists():
                blob.upload_from_filename(fp)
                uploaded_count += 1
            else:
                skipped_count += 1

            # GCS URI
            gcs_uri = f"gs://{bucket_name}/{gcs_blob_path}"

            # Create JSONL entry (same structure as Vertex AI batch docs)
            # Key = filename for matching results back
            entry = {
                "key": filename,
                "request": {
                    "contents": [
                        {
                            "role": "user",
                            "parts": [
                                {"text": prompt_text},
                                {"fileData": {"fileUri": gcs_uri, "mimeType": mime_type}},
                            ],
                        }
                    ],
                    "generationConfig": generation_config,
                },
            }
            jsonl_file.write(json.dumps(entry) + "\n")

    print(f"\n  ✓ Uploaded: {uploaded_count} new files")
    print(f"  ✓ Skipped (already in GCS): {skipped_count}")
    print(f"  ✓ JSONL created: {local_jsonl_path} ({len(vision_files)} entries)")

    # Upload JSONL to GCS
    gcs_jsonl_path = f"{jsonl_prefix}/{jsonl_filename}"
    jsonl_blob = bucket.blob(gcs_jsonl_path)
    jsonl_blob.upload_from_filename(local_jsonl_path)
    print(f"  ✓ JSONL uploaded to: gs://{bucket_name}/{gcs_jsonl_path}")

    # Save state
    state = {
        "jsonl_local_path": local_jsonl_path,
        "jsonl_gcs_path": f"gs://{bucket_name}/{gcs_jsonl_path}",
        "file_count": len(vision_files),
        "timestamp": timestamp,
        "files": [os.path.basename(f) for f in vision_files],
    }
    os.makedirs(os.path.dirname(config["batch_job_file"]), exist_ok=True)
    with open(config["batch_job_file"], "w") as f:
        json.dump(state, f, indent=2)

    return local_jsonl_path


# ─────────────────────────────────────────────────────────────────────────────
# Step 3: Submit Batch Job
# ─────────────────────────────────────────────────────────────────────────────

def submit_batch(config: dict) -> str:
    """Submit the batch job to Vertex AI. Returns batch job name."""
    from google import genai

    # Load state
    with open(config["batch_job_file"]) as f:
        state = json.load(f)

    gcs_jsonl = state["jsonl_gcs_path"]
    timestamp = state["timestamp"]
    bucket_name = config["gcs_bucket"]
    output_prefix = config["gcs_output_prefix"]

    client = genai.Client(
        vertexai=True,
        project=config["gcp_project"],
        location=config["gcp_location"],
    )

    display_name = f"{config['batch_display_name']}-{timestamp}"
    output_uri = f"gs://{bucket_name}/{output_prefix}/{timestamp}/"

    print(f"\n  Submitting batch job...")
    print(f"  Model: {config['model']}")
    print(f"  Input: {gcs_jsonl}")
    print(f"  Output: {output_uri}")
    print(f"  Display name: {display_name}")

    batch_job = client.batches.create(
        model=config["model"],
        src=gcs_jsonl,
        config={
            "display_name": display_name,
            "dest": output_uri,
        },
    )

    job_name = batch_job.name
    print(f"\n  ✓ Batch job created: {job_name}")

    # Save job name to state
    state["batch_job_name"] = job_name
    state["output_gcs_uri"] = output_uri
    state["display_name"] = display_name
    state["submitted_at"] = datetime.now().isoformat()

    with open(config["batch_job_file"], "w") as f:
        json.dump(state, f, indent=2)

    return job_name


# ─────────────────────────────────────────────────────────────────────────────
# Step 4: Check Job Status
# ─────────────────────────────────────────────────────────────────────────────

def check_status(config: dict) -> dict:
    """Check and display batch job status."""
    from google import genai

    with open(config["batch_job_file"]) as f:
        state = json.load(f)

    job_name = state.get("batch_job_name")
    if not job_name:
        print("  ✗ No batch job submitted yet. Run --step submit first.")
        return {}

    client = genai.Client(
        vertexai=True,
        project=config["gcp_project"],
        location=config["gcp_location"],
    )

    batch_job = client.batches.get(name=job_name)

    print(f"\n  ┌─────────────────────────────────────────────────────┐")
    print(f"  │  BATCH JOB STATUS                                    │")
    print(f"  ├─────────────────────────────────────────────────────┤")
    print(f"  │  Job name:    {str(job_name)[:38]:<39}│")
    print(f"  │  State:       {str(batch_job.state):<39}│")
    print(f"  │  Created:     {str(batch_job.create_time)[:19]:<39}│")

    if hasattr(batch_job, "update_time") and batch_job.update_time:
        print(f"  │  Updated:     {str(batch_job.update_time)[:19]:<39}│")

    print(f"  │  Files:       {state.get('file_count', 'N/A'):<39}│")
    print(f"  └─────────────────────────────────────────────────────┘")

    return {"state": str(batch_job.state), "job": batch_job}


# ─────────────────────────────────────────────────────────────────────────────
# Step 5: Download and Parse Results
# ─────────────────────────────────────────────────────────────────────────────

def download_results(config: dict) -> list[dict]:
    """Download batch results from GCS and parse them."""
    from google.cloud import storage

    with open(config["batch_job_file"]) as f:
        state = json.load(f)

    output_uri = state.get("output_gcs_uri")
    if not output_uri:
        print("  ✗ No output URI. Submit and wait for job completion first.")
        return []

    project = config["gcp_project"]
    bucket_name = config["gcs_bucket"]
    timestamp = state["timestamp"]
    output_prefix = f"{config['gcs_output_prefix']}/{timestamp}"

    storage_client = storage.Client(project=project)
    bucket = storage_client.bucket(bucket_name)

    # List output blobs
    blobs = list(bucket.list_blobs(prefix=output_prefix))
    jsonl_blobs = [b for b in blobs if b.name.endswith(".jsonl")]

    if not jsonl_blobs:
        print(f"  ✗ No output JSONL files found at gs://{bucket_name}/{output_prefix}/")
        print(f"    Job may still be running. Check status with --step status")
        return []

    print(f"\n  Found {len(jsonl_blobs)} output file(s)")

    # Download and parse all results
    all_results = []
    for blob in tqdm(jsonl_blobs, desc="Downloading results"):
        content = blob.download_as_text()
        for line in content.strip().split("\n"):
            if line:
                try:
                    data = json.loads(line)
                    all_results.append(data)
                except json.JSONDecodeError as e:
                    print(f"  ⚠️  JSON parse error: {e}")

    print(f"  ✓ Downloaded {len(all_results)} results")

    # Save raw results locally
    os.makedirs(config["local_output_dir"], exist_ok=True)
    raw_output_path = os.path.join(config["local_output_dir"], f"raw_results_{timestamp}.json")
    with open(raw_output_path, "w") as f:
        json.dump(all_results, f, indent=2)
    print(f"  ✓ Raw results saved: {raw_output_path}")

    # Parse into structured format
    parsed = parse_batch_results(all_results)

    # Save parsed results
    parsed_output_path = os.path.join(config["local_output_dir"], f"parsed_results_{timestamp}.json")
    with open(parsed_output_path, "w") as f:
        json.dump(parsed, f, indent=2)
    print(f"  ✓ Parsed results saved: {parsed_output_path}")

    # Calculate cost
    total_input_tokens = 0
    total_output_tokens = 0
    for r in all_results:
        usage = r.get("response", {}).get("usageMetadata", {})
        total_input_tokens += usage.get("promptTokenCount", 0)
        total_output_tokens += usage.get("candidatesTokenCount", 0)

    # Batch API pricing (50% of standard for Vertex AI)
    input_cost = total_input_tokens * 0.125 / 1_000_000  # $0.125/1M (50% of $0.25)
    output_cost = total_output_tokens * 0.75 / 1_000_000  # $0.75/1M (50% of $1.50)
    total_cost = input_cost + output_cost

    print(f"\n  ┌─────────────────────────────────────────────────────┐")
    print(f"  │  BATCH RESULTS SUMMARY                               │")
    print(f"  ├─────────────────────────────────────────────────────┤")
    print(f"  │  Total results:      {len(all_results):<31}│")
    print(f"  │  Successful:         {len(parsed['success']):<31}│")
    print(f"  │  Failed:             {len(parsed['failed']):<31}│")
    print(f"  │  Input tokens:       {total_input_tokens:,}{' ' * (31 - len(f'{total_input_tokens:,}'))}│")
    print(f"  │  Output tokens:      {total_output_tokens:,}{' ' * (31 - len(f'{total_output_tokens:,}'))}│")
    print(f"  │  Total cost (batch): ${total_cost:.4f}{' ' * (30 - len(f'${total_cost:.4f}'))}│")
    print(f"  │  Cost (INR):         ₹{total_cost * 85:.2f}{' ' * (30 - len(f'₹{total_cost * 85:.2f}'))}│")
    print(f"  └─────────────────────────────────────────────────────┘")

    return parsed


def parse_batch_results(results: list[dict]) -> dict:
    """
    Parse raw batch API results into structured extraction data.
    
    Returns dict with 'success' and 'failed' lists.
    """
    success = []
    failed = []

    for item in results:
        key = item.get("key", "unknown")
        status = item.get("status", "")

        # Check for error status
        if status and "error" in status.lower():
            failed.append({"file": key, "error": status})
            continue

        response = item.get("response", {})
        candidates = response.get("candidates", [])

        if not candidates:
            failed.append({"file": key, "error": "No candidates in response"})
            continue

        try:
            raw_text = candidates[0]["content"]["parts"][0]["text"]

            # Extract JSON from response (may have markdown code block)
            json_str = raw_text.strip()
            if "```" in json_str:
                parts = json_str.split("```")
                if len(parts) >= 2:
                    json_match = parts[1]
                    if json_match.startswith("json"):
                        json_match = json_match[4:]
                    json_str = json_match.strip()

            parsed_data = json.loads(json_str)
            parsed_data["source_file"] = key

            success.append({"file": key, "data": parsed_data})

        except (KeyError, IndexError) as e:
            failed.append({"file": key, "error": f"Missing response fields: {e}"})
        except json.JSONDecodeError as e:
            failed.append({"file": key, "error": f"JSON parse error: {e}"})
        except Exception as e:
            failed.append({"file": key, "error": f"Unexpected error: {e}"})

    return {"success": success, "failed": failed}


# ─────────────────────────────────────────────────────────────────────────────
# Step 6: Convert to Transactions CSV
# ─────────────────────────────────────────────────────────────────────────────

def results_to_csv(config: dict):
    """Convert parsed batch results to the pipeline's transaction CSV format."""
    from parsers.vision_parser import VisionParser
    from models.transaction import TollTransaction

    with open(config["batch_job_file"]) as f:
        state = json.load(f)

    timestamp = state["timestamp"]
    parsed_path = os.path.join(config["local_output_dir"], f"parsed_results_{timestamp}.json")

    if not os.path.exists(parsed_path):
        print("  ✗ No parsed results found. Run --step download first.")
        return

    with open(parsed_path) as f:
        parsed = json.load(f)

    # Use VisionParser's convert_to_transaction for consistency
    parser = VisionParser()
    transactions = []

    for item in tqdm(parsed["success"], desc="Converting to transactions"):
        source_file = item["file"]
        result_data = item["data"]

        # Get fallback vehicle from filename
        fallback_vehicle_raw = extract_vehicle_from_filename(source_file)
        fallback_vehicle = normalize_vehicle_number(fallback_vehicle_raw) if fallback_vehicle_raw else ""

        txns = parser.convert_to_transaction(result_data, source_file, fallback_vehicle)
        transactions.extend(txns)

    # Write output CSV
    base_dir = os.path.dirname(os.path.abspath(__file__))
    pipeline_config = load_pipeline_config()
    output_dir = resolve_path(base_dir, pipeline_config["output_dir"])
    os.makedirs(output_dir, exist_ok=True)

    output_path = os.path.join(output_dir, f"vision_batch_{timestamp}.csv")

    fieldnames = [
        "toll_plaza_name", "toll_plaza_code", "toll_plaza_code_source",
        "vehicle_number", "vehicle_type", "normalized_category",
        "actual_vehicle_category", "amount", "direction", "date",
        "source", "confidence", "needs_review", "review_reason", "source_file",
    ]

    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()

        for txn in transactions:
            writer.writerow({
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
            })

    print(f"\n  ✓ Transactions CSV: {output_path} ({len(transactions)} records)")
    print(f"  ✓ Failed extractions: {len(parsed['failed'])}")

    # Also cache results for the main pipeline (so it doesn't re-process)
    cache_dir = resolve_path(base_dir, os.path.join(pipeline_config["cache_dir"], "vision_responses"))
    os.makedirs(cache_dir, exist_ok=True)

    cached_count = 0
    for item in parsed["success"]:
        # Cache using filename as key (simplified — main pipeline uses MD5 hash)
        # We'll save to a separate index file for the batch results
        cache_file = os.path.join(cache_dir, f"batch_{item['file']}.json")
        with open(cache_file, "w") as f:
            json.dump(item["data"], f, indent=2)
        cached_count += 1

    print(f"  ✓ Cached {cached_count} results for future pipeline runs")

    return output_path


# ─────────────────────────────────────────────────────────────────────────────
# Main CLI
# ─────────────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Vertex AI Batch Prediction for Toll Document Extraction",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Steps:
  prepare   - Discover vision files, upload to GCS, create JSONL
  submit    - Submit batch job to Vertex AI
  status    - Check batch job status
  download  - Download results and parse
  csv       - Convert parsed results to transaction CSV
  all       - Run prepare → submit (then use status/download later)

Examples:
  python vision_batch_run.py --step prepare --limit 100
  python vision_batch_run.py --step submit
  python vision_batch_run.py --step status
  python vision_batch_run.py --step download
  python vision_batch_run.py --step csv
        """,
    )
    parser.add_argument(
        "--step",
        required=True,
        choices=["prepare", "submit", "status", "download", "csv", "all"],
        help="Which step to run",
    )
    parser.add_argument("--limit", type=int, default=0, help="Limit files to process (0=all)")
    parser.add_argument("--force", action="store_true", help="Re-discover even already-processed files")
    parser.add_argument("--project", type=str, default=None, help="GCP project ID override")
    parser.add_argument("--bucket", type=str, default=None, help="GCS bucket name override")
    parser.add_argument("--model", type=str, default=None, help="Gemini model override")

    args = parser.parse_args()

    # Build config with overrides
    config = DEFAULT_CONFIG.copy()
    if args.project:
        config["gcp_project"] = args.project
    if args.bucket:
        config["gcs_bucket"] = args.bucket
    if args.model:
        config["model"] = args.model

    pipeline_config = load_pipeline_config()

    print("=" * 60)
    print("  VERTEX AI BATCH — TOLL DOCUMENT EXTRACTION")
    print("=" * 60)
    print(f"  Project:  {config['gcp_project']}")
    print(f"  Bucket:   {config['gcs_bucket']}")
    print(f"  Model:    {config['model']}")
    print()

    if args.step in ("prepare", "all"):
        print("─" * 60)
        print("  STEP: PREPARE (discover + upload + JSONL)")
        print("─" * 60)
        vision_files = discover_vision_files(pipeline_config, force=args.force)
        print(f"\n  Found {len(vision_files)} files needing Vision AI")

        if not vision_files:
            print("  ✓ Nothing to process!")
            return

        # Cost estimate
        jpeg_count = sum(1 for f in vision_files if f.lower().endswith(('.jpeg', '.jpg', '.png')))
        pdf_count = len(vision_files) - jpeg_count
        est_cost_full = jpeg_count * 0.001305 + pdf_count * 0.001165
        est_cost_batch = est_cost_full * 0.5  # 50% batch discount

        print(f"\n  Cost estimate (batch pricing = 50% discount):")
        print(f"    JPEGs: {jpeg_count}, PDFs: {pdf_count}")
        print(f"    Full price: ${est_cost_full:.2f} USD (₹{est_cost_full * 85:.0f})")
        print(f"    Batch price: ${est_cost_batch:.2f} USD (₹{est_cost_batch * 85:.0f})")

        confirm = input(f"\n  Proceed to upload {len(vision_files)} files? (y/n): ").strip().lower()
        if confirm != "y":
            print("  Cancelled.")
            return

        prepare_batch(vision_files, config, limit=args.limit)

    if args.step in ("submit", "all"):
        print("\n" + "─" * 60)
        print("  STEP: SUBMIT BATCH JOB")
        print("─" * 60)

        if not os.path.exists(config["batch_job_file"]):
            print("  ✗ No prepared batch found. Run --step prepare first.")
            return

        submit_batch(config)
        print("\n  Job submitted! Use --step status to monitor progress.")

    if args.step == "status":
        print("─" * 60)
        print("  STEP: CHECK STATUS")
        print("─" * 60)

        if not os.path.exists(config["batch_job_file"]):
            print("  ✗ No batch job state found.")
            return

        check_status(config)

    if args.step == "download":
        print("─" * 60)
        print("  STEP: DOWNLOAD RESULTS")
        print("─" * 60)

        if not os.path.exists(config["batch_job_file"]):
            print("  ✗ No batch job state found.")
            return

        download_results(config)

    if args.step == "csv":
        print("─" * 60)
        print("  STEP: CONVERT TO CSV")
        print("─" * 60)

        if not os.path.exists(config["batch_job_file"]):
            print("  ✗ No batch job state found.")
            return

        results_to_csv(config)


if __name__ == "__main__":
    main()
