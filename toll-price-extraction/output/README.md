# Pipeline Output Files

All generated outputs from the toll extraction pipeline. These files are NOT in git — this README documents their exact structure and content.

---

## Primary Outputs

### `extracted_toll_data.csv` (638,275 rows, 126 MB)

The main deliverable. Every toll transaction from all sources, fully enriched.

**Columns (15):**

| # | Column | Type | Values/Format | Description |
|---|--------|------|---------------|-------------|
| 1 | toll_plaza_name | string | Free text | Plaza name exactly as extracted from document |
| 2 | toll_plaza_code | string | 6 digits, zero-padded | NPCI geocode. MUST be loaded as string to preserve "002003" |
| 3 | toll_plaza_code_source | string | "direct" / "mapped_from_fastag" / "manual_correction" / "" | How the code was obtained |
| 4 | vehicle_number | string | "DL01LY6484" | Normalized: uppercase, no spaces/hyphens, leading zero inserted |
| 5 | vehicle_type | string | "Truck 17Ft", "Tata Ace" | Raw type from 853K vehicle repo |
| 6 | normalized_category | string | One of 6 values | "LCV", "Bus/Truck", "Upto 3 Axle Vehicle", "4 to 6 Axle", "3 Wheeler Commercial", "2 Wheeler" |
| 7 | actual_vehicle_category | string | "VC04(Car/Jeep/VAN)" | What the toll system classified it as (from FASTag PDF header) |
| 8 | amount | float | 215.0 | Toll charge in ₹ (always positive, debit transactions only) |
| 9 | direction | string | "single" / "return" | Detected via 24h window pairing algorithm |
| 10 | date | datetime | ISO format: "2025-07-15T10:30:00" | Transaction timestamp |
| 11 | source | string | "fastag" / "physical_slip" / "monthly_pass" | Document category |
| 12 | confidence | string | "high" / "medium" / "low" | Extraction reliability |
| 13 | needs_review | boolean | True / False | Whether flagged for human review |
| 14 | review_reason | string | Pipe-separated | "plaza_name_empty \| vehicle_filled_from_filename" |
| 15 | source_file | string | Full filename | Original document filename for traceability |

**Loading in Python:**
```python
import pandas as pd
df = pd.read_csv("extracted_toll_data.csv", dtype={
    "toll_plaza_code": str,
    "vehicle_number": str,
    "toll_plaza_code_source": str,
    "source_file": str,
})
```

**Loading in LibreOffice:**
1. File → Open → select CSV
2. In import dialog: separator = Comma
3. Click on `toll_plaza_code` column → set Column Type to "Text"
4. Click OK

---

### `extracted_toll_data_enriched.csv` (638,275 rows, ~140 MB)

Same as above PLUS additional columns from Gemini metadata:

| # | Column | Type | Values | Description |
|---|--------|------|--------|-------------|
| 16 | document_type | string | "fastag_statement", "toll_slip", "monthly_pass", "mcd_pass", "sdmc_pass", "checkpost_tax_receipt", "transaction_history" | Comma-separated if multiple types |
| 17 | pass_type | string | "one_time" / "monthly" / "annual" / "" | Trip type (monthly passes get "monthly") |
| 18 | tax_mode | string | Free text or "" | Tax mode from checkpost metadata |
| 19 | metadata_source | string | "toll_plaza_metadata" / "checkpost_metadata" / "other_formats" / "" | Which Gemini response dict this came from |
| 20 | valid_for_month | string | "July 2025" / "" | Validity period for monthly/annual passes |
| 21 | expressway_name | string | "Delhi - Meerut Expy" / "" | Road/highway name associated with the toll |

---

### `transactions_log.jsonl` (638,275 lines, append-only)

**THE source of truth.** Each line is one JSON object representing a transaction. The CSV is derived from this file.

Format: one JSON object per line (newline-delimited JSON). Keys match the CSV columns above.

**Why JSONL:**
- Append-only = crash-safe (partial writes don't corrupt existing data)
- Each line is atomic (no partial JSON objects)
- Can be streamed/processed line-by-line for large files
- Rebuilding CSV from JSONL: `python3 main.py --rebuild-csv`

---

## Review & Correction Files

### `review_queue.csv`
Records where `needs_review=True`. Subset of main CSV with columns: source_file, toll_plaza_name, toll_plaza_code, vehicle_number, amount, direction, date, confidence, review_reason, source.

**Common review reasons:**
- `plaza_name_empty` — no plaza name extracted
- `date_parse_failed` — date couldn't be parsed from any of 15+ formats
- `vehicle_filled_from_filename` — PDF had no vehicle number, filled from filename
- `vehicle_mismatch_filename: DL01AB1234` — PDF vehicle differs from filename vehicle
- `ocr_low_confidence` — Vision AI reported low confidence
- `amount_parse_failed` — couldn't parse a valid positive number
- `vehicle_not_in_mapping` — vehicle not found in 853K repo

### `review_corrections.csv` (user-created)
User opens `review_queue.csv`, makes corrections, saves as this file. Then runs `python3 main.py --apply-corrections`.

---

## Mapping & Matching Files

### `toll_plaza_code_mapping.csv` (1,437 rows)

Built automatically from FASTag data during pipeline run. Maps plaza names to NPCI codes.

| Column | Description |
|--------|-------------|
| toll_plaza_name | Normalized plaza name |
| toll_plaza_code | 6-digit NPCI code |
| count | How many transactions had this name+code pair |

Used by the pipeline to fill `toll_plaza_code` for records that have a name but no code (sets `toll_plaza_code_source = "mapped_from_fastag"`).

### `toll_plaza_matching.csv` (~1,400 rows)

Results of matching our extracted plaza names against the national toll master.

| Column | Description |
|--------|-------------|
| our_toll_name | Plaza name as we extracted it |
| our_plaza_code | Code from our data (if available) |
| is_junk | True if name looks like a transaction ID (not a real plaza name) |
| match_method | "plaza_code" / "exact_name" / "compact_name" / "fuzzy" / "" |
| match_score | 100 for exact matches, 85-99 for fuzzy, 0 for unmatched |
| master_final_name | Matched toll master entry's canonical name |
| master_plaza_code | Matched toll master entry's NPCI code |
| master_toll_lat | Latitude from toll master |
| master_toll_lng | Longitude from toll master |
| master_state | State from toll master |
| matched_variant | Which master name variant was matched (for fuzzy matches) |

---

## Vision AI Output Files

### `gemini_raw_responses_combined.json`

Array of objects, each containing:
```json
{
  "source_file": "TRP_FMS_REIMBURSEMENT_...",
  "response": {
    "confidence": "high",
    "document_type": ["toll_slip"],
    "toll_plaza_metadata": [{...}],
    "checkpost_metadata": [{...}],
    "other_formats": [{...}]
  }
}
```

This is the raw audit trail of what Gemini returned. Never modified after creation.

### `toll_extraction_results_gemini_batchrun.json`

Same structure but from the Vertex AI batch processing run:
```json
{
  "filename": "...",
  "extraction": { ... same response structure ... }
}
```

### `vision_toll_plaza_data.csv`
Only toll transactions extracted by Vision AI. Same columns as main CSV but only source="physical_slip" or source="monthly_pass" records that came from Gemini.

### `vision_checkpost_data.csv`
Checkpost/MCD/SDMC records extracted by Vision AI. Columns include: checkpost_name, vehicle_class, pass_type, tax_amount, pass_amount, valid_for_month.

### `vision_other_formats_data.csv`
Non-toll documents identified by Vision AI (parking slips, fuel receipts, weighbridge slips, etc.). Includes `raw_text` column with full readable text from the document.

### `new_data_extracted.csv`
Records from the "new data" batch (latest 103 files), extracted separately for quick review.

---

## State Management

### `processing_manifest.json`

JSON object tracking every processed file:
```json
{
  "/full/path/to/file.pdf": {
    "file_hash": "a1b2c3...",
    "status": "success",
    "records_extracted": 15,
    "processed_at": "2025-07-15T10:30:00",
    "error_message": null
  }
}
```

**Status values:** `success`, `failed`, `skipped`  
**Enables:** resumable processing — on re-run, files already in manifest (matched by hash) are skipped. Use `--force` to reprocess everything.

---

## ZIP Archives

Large files compressed for sharing/backup:
- `extracted_toll_data.zip` ← 126 MB CSV compressed
- `extracted_toll_data_enriched.zip` ← ~140 MB CSV compressed

---

## Regenerating Outputs

```bash
# Rebuild main CSV from JSONL (non-destructive, preserves log)
python3 main.py --rebuild-csv

# Re-run enrichments (adds Gemini metadata columns)
python3 enrich_extracted_data.py

# Re-run toll master matching
python3 match_toll_master.py

# Re-run full pipeline with force (WARNING: clears JSONL log)
python3 main.py --force --skip-vision
```
