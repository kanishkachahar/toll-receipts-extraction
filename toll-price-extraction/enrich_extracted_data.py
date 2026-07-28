"""
Enrich extracted_toll_data.csv with columns from Gemini raw responses:
  - document_type
  - pass_type (one_time / monthly)
  - valid_for_month
  - expressway_name

Source: gemini_raw_responses_combined.json + toll_extraction_results_gemini_batchrun.json
Matching: source_file + amount + date

For digital FASTag records (not in Gemini responses), defaults:
  - document_type = "fastag_statement"
  - pass_type = "one_time"
  - valid_for_month = ""
  - expressway_name = ""
"""

import json
import csv
import os
from collections import defaultdict

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")

EXTRACTED_CSV = os.path.join(OUTPUT_DIR, "extracted_toll_data.csv")
GEMINI_COMBINED = os.path.join(OUTPUT_DIR, "gemini_raw_responses_combined.json")
GEMINI_BATCH = os.path.join(OUTPUT_DIR, "toll_extraction_results_gemini_batchrun.json")
OUTPUT_CSV = os.path.join(OUTPUT_DIR, "extracted_toll_data_enriched.csv")


def parse_gemini_responses():
    """
    Parse both Gemini JSON files and build a lookup:
      source_file -> {
        "document_types": [...],  # top-level document_type array
        "transactions": [
            {
                "amount": float,
                "date": str,  # ISO or dd/mm/yyyy
                "pass_type": str,
                "valid_for_month": str,
                "expressway_name": str,
            }, ...
        ]
      }
    """
    lookup = {}

    for json_path in [GEMINI_BATCH, GEMINI_COMBINED]:
        if not os.path.exists(json_path):
            print(f"  Skipping {json_path} (not found)")
            continue

        print(f"  Loading {os.path.basename(json_path)}...")
        with open(json_path, "r", encoding="utf-8") as f:
            data = json.load(f)

        for entry in data:
            # Handle both formats:
            # gemini_raw_responses_combined.json: {source_file, response: {...}}
            # toll_extraction_results_gemini_batchrun.json: {filename, extraction: {...}}
            source_file = entry.get("source_file") or entry.get("filename", "")
            response = entry.get("response") or entry.get("extraction", {})

            if not source_file or not response:
                continue

            # Skip if already processed from another file
            if source_file in lookup:
                continue

            # Guard: response must be a dict
            if not isinstance(response, dict):
                continue

            doc_types = response.get("document_type", [])
            if isinstance(doc_types, str):
                doc_types = [doc_types]

            transactions = []

            # Extract from toll_plaza_metadata
            for txn in (response.get("toll_plaza_metadata") or []):
                # Determine pass_type from toll_type field
                raw_toll_type = (txn.get("toll_type") or "").strip()
                transactions.append({
                    "amount": txn.get("amount") or txn.get("pass_amount"),
                    "date": txn.get("transaction_date", ""),
                    "pass_type": raw_toll_type if raw_toll_type and raw_toll_type != "null" else "",
                    "tax_mode": "",
                    "valid_for_month": txn.get("valid_for_month", "") or "",
                    "expressway_name": txn.get("expressway_name", "") or "",
                    "metadata_source": "toll_plaza_metadata",
                })

            # Extract from checkpost_metadata
            for txn in (response.get("checkpost_metadata") or []):
                amount = txn.get("tax_amount") or txn.get("pass_amount")
                raw_pass_type = (txn.get("pass_type") or "").strip()
                raw_tax_mode = (txn.get("tax_mode") or "").strip()
                transactions.append({
                    "amount": amount,
                    "date": txn.get("payment_date", ""),
                    "pass_type": raw_pass_type if raw_pass_type and raw_pass_type != "null" else "",
                    "tax_mode": raw_tax_mode if raw_tax_mode and raw_tax_mode != "null" else "",
                    "valid_for_month": txn.get("valid_for_month", "") or "",
                    "expressway_name": txn.get("expressway_name", "") or "",
                    "metadata_source": "checkpost_metadata",
                })

            # Extract from other_formats
            for txn in (response.get("other_formats") or []):
                transactions.append({
                    "amount": txn.get("amount"),
                    "date": txn.get("date", ""),
                    "pass_type": "",
                    "tax_mode": "",
                    "valid_for_month": "",
                    "expressway_name": "",
                    "sub_document_type": txn.get("document_type", ""),
                    "metadata_source": "other_formats",
                })

            lookup[source_file] = {
                "document_types": doc_types,
                "transactions": transactions,
            }

    print(f"  Loaded Gemini data for {len(lookup)} source files")
    return lookup


def normalize_amount(val):
    """Convert amount to float for comparison."""
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def normalize_date_for_match(date_str):
    """
    Normalize date to dd/mm/yyyy for matching.
    Handles ISO format (2025-07-01T10:53:00) and dd/mm/yyyy.
    """
    if not date_str:
        return ""

    date_str = str(date_str).strip()

    # ISO format: 2025-07-01T10:53:00
    if "T" in date_str and "-" in date_str[:10]:
        parts = date_str.split("T")[0].split("-")
        if len(parts) == 3:
            return f"{parts[2]}/{parts[1]}/{parts[0]}"

    # Already dd/mm/yyyy
    if "/" in date_str and len(date_str) >= 8:
        return date_str

    return date_str


def match_transaction(gemini_entry, amount, date_str):
    """
    Try to find the best matching transaction from Gemini data
    for a given amount + date from extracted CSV.
    Returns (pass_type, valid_for_month, expressway_name, sub_doc_type) or None.
    """
    if not gemini_entry or not gemini_entry.get("transactions"):
        return None

    csv_amount = normalize_amount(amount)
    csv_date = normalize_date_for_match(date_str)

    best_match = None

    for txn in gemini_entry["transactions"]:
        txn_amount = normalize_amount(txn.get("amount"))
        txn_date = txn.get("date", "") or ""

        # Match on amount + date
        amount_match = (csv_amount is not None and txn_amount is not None and
                       abs(csv_amount - txn_amount) < 0.01)
        date_match = (csv_date and txn_date and csv_date == txn_date)

        if amount_match and date_match:
            return txn  # Exact match

        # Partial match: amount only (weaker)
        if amount_match and not best_match:
            best_match = txn

    return best_match


def main():
    print("=" * 60)
    print("  ENRICH EXTRACTED TOLL DATA")
    print("=" * 60)

    # Step 1: Parse Gemini responses
    print("\nStep 1: Parsing Gemini JSON responses...")
    gemini_lookup = parse_gemini_responses()

    # Step 2: Read extracted CSV and enrich
    print("\nStep 2: Reading extracted_toll_data.csv and enriching...")

    rows_total = 0
    rows_enriched = 0
    rows_default = 0

    with open(EXTRACTED_CSV, "r", encoding="utf-8") as fin, \
         open(OUTPUT_CSV, "w", newline="", encoding="utf-8") as fout:

        reader = csv.DictReader(fin)
        old_fields = reader.fieldnames

        # Add new columns
        new_fields = old_fields + ["document_type", "pass_type", "tax_mode", "metadata_source", "valid_for_month", "expressway_name"]
        writer = csv.DictWriter(fout, fieldnames=new_fields, extrasaction="ignore")
        writer.writeheader()

        for row in reader:
            rows_total += 1
            source_file = row.get("source_file", "")
            amount = row.get("amount", "")
            date_val = row.get("date", "")

            gemini_entry = gemini_lookup.get(source_file)

            if gemini_entry:
                # Set document_type from top-level
                row["document_type"] = ",".join(gemini_entry["document_types"])

                # Try to match specific transaction for pass_type, valid_for_month, expressway
                matched = match_transaction(gemini_entry, amount, date_val)

                if matched:
                    row["pass_type"] = matched.get("pass_type", "") or ""
                    row["tax_mode"] = matched.get("tax_mode", "") or ""
                    row["metadata_source"] = matched.get("metadata_source", "") or ""
                    row["valid_for_month"] = matched.get("valid_for_month", "") or ""
                    row["expressway_name"] = matched.get("expressway_name", "") or ""
                else:
                    # File found but no specific transaction match — use file-level defaults
                    doc_types = gemini_entry["document_types"]
                    if any(dt in ("monthly_pass", "sdmc_pass", "mcd_pass") for dt in doc_types):
                        row["pass_type"] = "monthly"
                    else:
                        row["pass_type"] = ""
                    row["tax_mode"] = ""
                    row["metadata_source"] = ""
                    row["valid_for_month"] = ""
                    row["expressway_name"] = ""

                rows_enriched += 1
            else:
                # No Gemini data — digital FASTag or unknown source
                extraction_method = row.get("extraction_method", "")
                source = row.get("source", "")

                if source == "fastag" or extraction_method == "digital_parser":
                    row["document_type"] = "fastag_statement"
                    row["pass_type"] = "one_time"
                elif source == "monthly_pass":
                    row["document_type"] = "monthly_pass"
                    row["pass_type"] = "monthly"
                else:
                    row["document_type"] = ""
                    row["pass_type"] = ""

                row["tax_mode"] = ""
                row["metadata_source"] = ""
                row["valid_for_month"] = ""
                row["expressway_name"] = ""
                rows_default += 1

            writer.writerow(row)

            # Progress
            if rows_total % 100000 == 0:
                print(f"    [{rows_total:,}] enriched: {rows_enriched:,} | defaults: {rows_default:,}")

    print(f"\n  Done!")
    print(f"    Total rows: {rows_total:,}")
    print(f"    Enriched from Gemini: {rows_enriched:,}")
    print(f"    Defaults (no Gemini data): {rows_default:,}")
    print(f"    Output: {OUTPUT_CSV}")


if __name__ == "__main__":
    main()
