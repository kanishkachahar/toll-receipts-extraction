# Output Schema Documentation

Complete specification of all files produced by the pipeline. These are gitignored (large, regenerable) but documented here for understanding.

---

## Primary Output: `extracted_toll_data.csv`

**Size:** 638,275 rows × 15 columns (~126 MB)

The main deliverable — every toll transaction from all sources, fully enriched.

### Column Schema

| # | Column | Type | Example | Description |
|---|--------|------|---------|-------------|
| 1 | toll_plaza_name | string | "Kundali Toll Plaza" | Plaza name as extracted from document (not normalized) |
| 2 | toll_plaza_code | string | "002003" | 6-digit NPCI geocode. **Must be TEXT** (preserves leading zeros) |
| 3 | toll_plaza_code_source | enum | "direct" | How the code was obtained: `direct` / `mapped_from_fastag` / `manual_correction` / empty |
| 4 | vehicle_number | string | "DL01LY6484" | Normalized: uppercase, no spaces/hyphens, leading zero inserted |
| 5 | vehicle_type | string | "Truck 17Ft" | Raw type from 853K vehicle repo lookup |
| 6 | normalized_category | enum | "LCV" | One of 6: `LCV`, `Bus/Truck`, `Upto 3 Axle Vehicle`, `4 to 6 Axle`, `3 Wheeler Commercial`, `2 Wheeler` |
| 7 | actual_vehicle_category | string | "VC04(Car/Jeep/VAN)" | What the toll system classified it as (from FASTag PDF) |
| 8 | amount | float | 215.0 | Toll charge in ₹ (always positive, debit transactions only) |
| 9 | direction | enum | "single" | Trip direction: `single` / `return` (detected via 24h pairing) |
| 10 | date | datetime | "2025-07-15T10:30:00" | ISO 8601 format timestamp |
| 11 | source | enum | "fastag" | Document source: `fastag` / `physical_slip` / `monthly_pass` |
| 12 | confidence | enum | "high" | Extraction reliability: `high` / `medium` / `low` |
| 13 | needs_review | boolean | False | Whether flagged for human review |
| 14 | review_reason | string | "vehicle_filled_from_filename" | Pipe-separated reasons (or empty) |
| 15 | source_file | string | "TRP_FMS_REIM..." | Original document filename for traceability |

### Loading Correctly

**Python (pandas):**
```python
import pandas as pd
df = pd.read_csv("extracted_toll_data.csv", dtype={
    "toll_plaza_code": str,        # Critical: preserves "002003"
    "vehicle_number": str,
    "toll_plaza_code_source": str,
    "source_file": str,
})
df["date"] = pd.to_datetime(df["date"])
```

**LibreOffice Calc:**
1. File → Open → select the CSV
2. Import dialog: separator = Comma, charset = UTF-8
3. Click on `toll_plaza_code` column → set Column Type to **Text**
4. Click OK

---

## Enriched Output: `extracted_toll_data_enriched.csv`

Same as above with 6 additional columns from Gemini metadata:

| # | Column | Type | Example | Description |
|---|--------|------|---------|-------------|
| 16 | document_type | string | "fastag_statement" | Comma-separated types: `fastag_statement`, `toll_slip`, `monthly_pass`, `mcd_pass`, `sdmc_pass`, `checkpost_tax_receipt`, `transaction_history` |
| 17 | pass_type | enum | "one_time" | `one_time` / `monthly` / `annual` / empty |
| 18 | tax_mode | string | "Quarterly" | Tax mode from checkpost metadata (or empty) |
| 19 | metadata_source | enum | "toll_plaza_metadata" | Which Gemini response dict: `toll_plaza_metadata` / `checkpost_metadata` / `other_formats` / empty |
| 20 | valid_for_month | string | "July 2025" | Validity period for passes (or empty) |
| 21 | expressway_name | string | "Delhi - Meerut Expy" | Associated road/highway (or empty) |

---

## Source of Truth: `transactions_log.jsonl`

**Size:** 638,275 lines (append-only JSONL)

Each line is one JSON object with the same fields as the CSV. The CSV is derived from this file.

**Format:** Newline-delimited JSON (one object per line)

```json
{"toll_plaza_name": "Kundali Toll Plaza", "toll_plaza_code": "002003", "toll_plaza_code_source": "direct", "vehicle_number": "DL01MA6238", "vehicle_type": "Truck 17Ft", "normalized_category": "LCV", "actual_vehicle_category": "", "amount": 215.0, "direction": "single", "date": "2025-07-15T10:30:00", "source": "fastag", "confidence": "high", "needs_review": false, "review_reason": "", "source_file": "TRP_FMS_REIMBURSEMENT_2025-07_...pdf"}
```

**Why JSONL:**
- Append-only = crash-safe (partial writes corrupt only the last incomplete line)
- Each line is atomic (parseable independently)
- Can be streamed for large files
- Rebuilding CSV: `python3 main.py --rebuild-csv`

---

## Review Files

### `review_queue.csv` (~46,673 rows)

Records where `needs_review=True`. Contains a subset of columns for easy human review.

**Common review reasons:**

| Reason | Meaning | Action Needed |
|--------|---------|---------------|
| `plaza_name_empty` | No plaza name extracted | Manually identify from source doc |
| `date_parse_failed` | Date couldn't be parsed | Check source format |
| `vehicle_filled_from_filename` | PDF had no vehicle, used filename | Verify vehicle assignment |
| `vehicle_mismatch_filename: DL01AB1234` | PDF vehicle differs from filename | Determine correct vehicle |
| `ocr_low_confidence` | Vision AI reported low confidence | Manually verify extraction |
| `amount_parse_failed` | Couldn't parse valid amount | Check source doc |
| `vehicle_not_in_mapping` | Vehicle not in 853K repo | Add to vehicle repo |
| `amount_unusual: 8500` | Amount outside ₹5-₹5000 range | Verify (may be valid for multi-axle) |

### `review_corrections.csv` (user-created)

After reviewing `review_queue.csv`, save corrections as this file and run:
```bash
python3 main.py --apply-corrections
```

Matching is by: `source_file` + `vehicle_number` + `date`. Corrected records are marked `needs_review=False, confidence=high`.

---

## Mapping Files

### `toll_plaza_code_mapping.csv` (1,437 rows)

Built automatically from FASTag data. Maps toll plaza names to NPCI codes.

| Column | Description |
|--------|-------------|
| toll_plaza_name | Original plaza name (as seen in FASTag data) |
| normalized_name | Normalized form used for matching |
| toll_plaza_code | 6-digit NPCI geocode |
| occurrences | How many transactions confirmed this mapping |
| alternative_codes | Other codes seen for same name (rare) |

### `toll_plaza_matching.csv` (~1,400 rows)

Results of matching extracted names against the national toll master.

| Column | Description |
|--------|-------------|
| our_toll_name | Plaza name as extracted |
| our_plaza_code | Code from our data |
| is_junk | True if name is actually a transaction ID |
| match_method | `plaza_code` / `exact_name` / `compact_name` / `fuzzy` / empty |
| match_score | 100 (exact) or 85-99 (fuzzy) or 0 (unmatched) |
| master_final_name | Canonical toll master name |
| master_plaza_code | Toll master NPCI code |
| master_toll_lat | Latitude |
| master_toll_lng | Longitude |
| master_state | State |

---

## Vision AI Outputs

### `gemini_raw_responses_combined.json`

Raw audit trail — array of Gemini API responses:
```json
[
  {
    "source_file": "TRP_FMS_REIMBURSEMENT_...",
    "response": {
      "confidence": "high",
      "document_type": ["toll_slip"],
      "toll_plaza_metadata": [{ ... }]
    }
  }
]
```

### `toll_extraction_results_gemini_batchrun.json`

Same format but from Vertex AI batch processing:
```json
[
  {
    "filename": "TRP_FMS_...",
    "extraction": { "confidence": "high", "document_type": [...], ... }
  }
]
```

---

## State Management

### `processing_manifest.json`

Tracks every file's processing status:
```json
{
  "last_run": "2025-07-28T10:30:00",
  "total_files": 33343,
  "entries": [
    {
      "file_path": "/full/path/to/file.pdf",
      "file_hash": "a1b2c3d4e5f6...",
      "status": "success",
      "records_extracted": 15,
      "processed_at": "2025-07-28T10:30:00",
      "error_message": null
    }
  ]
}
```

**Status values:** `success`, `failed`, `skipped`

---

## Regenerating Outputs

```bash
# Rebuild CSV from JSONL log (non-destructive)
python3 main.py --rebuild-csv

# Re-run enrichment (adds Gemini metadata columns)
python3 enrich_extracted_data.py

# Re-run toll master matching
python3 match_toll_master.py --threshold 85

# Full reprocess (WARNING: clears JSONL log first)
python3 main.py --force
```
