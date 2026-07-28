# Toll Price Extraction Pipeline — Technical Reference

Core extraction and enrichment engine. This is the detailed technical reference for developers working on the code.

> **See also:** [`../docs/`](../docs/) for architecture overview, parser format guides, input/output schemas, and sample data.

This document describes every script, parser, processor, utility, input, and output in detail — intended to serve as complete documentation since input/output data files are not in git.

---

## Scripts Overview

### `main.py` — Pipeline Orchestrator

The entry point that ties everything together. Processes files through 7 phases:

**Phase 1: Initialization**
- Loads `config.json`
- Initializes parser registry (`init_parsers()`)
- Loads API keys from `.env`
- Creates/loads processing manifest

**Phase 2: Discovery**
- Iterates ALL directories listed in `config.json → input_dirs` (currently 9 directories)
- Discovers files with extensions: `.pdf`, `.jpeg`, `.jpg`, `.png`
- Filters out already-processed files using manifest (unless `--force`)

**Phase 3: Classification + Parsing (streaming, per-file)**
- For each file:
  - JPEG/PNG → queue for Vision AI
  - PDF → `detect_format()`:
    - Known digital format → parse immediately with format-specific parser
    - `scanned_image` → queue for Vision AI
    - `unknown` → queue for Vision AI (fallback)
  - Each parsed transaction is immediately written to `transactions_log.jsonl` (crash-safe)
  - Manifest saved every 100 files

**Phase 5: Vision AI Processing**
- Shows cost estimate (tokens × pricing)
- Requires user confirmation (budget gate)
- Processes via `VisionBatchProcessor` (rate-limited, multi-threaded)
- Or uses cached responses if already processed
- Results logged to same JSONL

**Phase 6: Post-Processing**
- 6a: Vehicle type mapping (853K lookup)
- 6b: Plaza code mapping (build from FASTag data, apply to all)
- 6c: Direction detection (24h window pairing)
- 6d: Confidence scoring
- 6e: Vehicle cross-validation (filename vs PDF content)
- 6f: Re-run vehicle mapping for filename-filled records

**Phase 7: Output Generation**
- Writes `extracted_toll_data.csv`
- Writes `review_queue.csv`
- Writes `toll_plaza_code_mapping.csv`

**CLI Flags:**
- `--skip-vision` — skip all Vision AI processing
- `--force` — reprocess all files (clears JSONL log)
- `--rebuild-csv` — regenerate CSV from JSONL log without re-parsing
- `--apply-corrections` — merge `review_corrections.csv` into main output
- `--config <path>` — use alternative config file

---

### `enrich_extracted_data.py` — Post-Extraction Enrichment

Adds metadata columns from Gemini raw responses to the main CSV.

**Logic:**
1. Parses both `gemini_raw_responses_combined.json` and `toll_extraction_results_gemini_batchrun.json`
2. Builds a lookup: `source_file → {document_types, transactions[{amount, date, pass_type, valid_for_month, expressway_name}]}`
3. For each row in `extracted_toll_data.csv`:
   - If source_file found in Gemini lookup → match by amount+date to get pass_type, expressway
   - If not found (digital FASTag) → defaults: document_type="fastag_statement", pass_type="one_time"
4. Writes `extracted_toll_data_enriched.csv`

**Matching logic:** Exact match on (amount ± 0.01) AND (date normalized to DD/MM/YYYY). Falls back to amount-only match if no exact pair found.

---

### `match_toll_master.py` — Toll Master Matching

Matches extracted toll plaza names against the national toll master database (`data/toll_master.csv`, ~1,500 plazas with lat/lng).

**4-Tier Matching Strategy:**

1. **Plaza code match** (highest confidence)
   - Normalizes both codes to 6-digit zero-padded format using `toll_lib.normalize_plaza_code()`
   - Example: our "2003" → "002003" matches master "002003"

2. **Exact normalized name match**
   - Uses `toll_lib.normalise()`: strips stop words (toll, plaza, fee, checkpoint, bypass, expressway, highway, etc.), splits camelCase, uppercases, removes parentheticals
   - Example: "Kundali Toll Plaza" → "KUNDALI" matches master "Kundali Fee Plaza" → "KUNDALI"

3. **Compact name match**
   - Uses `toll_lib.normalise_compact()`: same as normalise but also removes ALL spaces and strips trailing concatenated suffixes
   - Example: "ArjunalliTollPlaza" → "ARJUNALLI" matches master "Arjunalli Toll" → "ARJUNALLI"

4. **Fuzzy match** (threshold ≥ 85)
   - Uses `thefuzz.fuzz.token_set_ratio` against all normalized master names
   - Token set ratio handles reordering and partial matches
   - Example: "New Mangalore Toll" (score 88) matches "Mangalore New Toll Plaza"

**Junk detection:** Before matching, filters out transaction-ID-like names (>70% digits, slash-heavy patterns like "Y0/...", CHRGBCK prefixes).

**Input:** `output/transactions_log.jsonl` (unique toll names) + `data/toll_master.csv`  
**Output:** `output/toll_plaza_matching.csv`

---

### `geocode_toll_plazas.py` — Google Places Geocoding

Uses Google Places Text Search API to get lat/lng for toll plazas.

**Logic:**
1. Reads `data/toll_names_for_geocoding.csv` (column: `master_final_name`)
2. For each plaza: queries "_{name} toll plaza India_" via Text Search API
3. Takes first result → extracts: display_name, formatted_address, lat, lng, place_id
4. Makes secondary Place Details call → extracts `route` from address_components (expressway/road name)
5. Rate limited: 150ms between calls

**Input:** `data/Vendor Fleet Fastag  and toll slips OCR Tolls name  - get lat longs.csv`  
**Output:** `data/Vendor Fleet Fastag  and toll slips OCR Tolls name  - geocoded.csv`  
**API Key:** `GOOGLE_MAPS_API_KEY` from `.env`

---

### `vision_batch_run.py` — Vertex AI Batch Processing

Orchestrates large-scale Vision AI processing via Google Cloud Vertex AI Batch Prediction API (50% cost discount vs real-time).

**Steps:**
1. `--step prepare` — discovers vision-needing files, uploads to GCS bucket, creates JSONL batch request
2. `--step submit` — submits batch job to Vertex AI
3. `--step status` — polls job status
4. `--step download` — downloads results from GCS, parses raw responses
5. `--step csv` — converts parsed results to transaction CSV format using `VisionParser.convert_to_transaction()`

**GCP Config:** Set env vars `GCP_PROJECT` and `GCS_BUCKET`, or pass `--project` and `--bucket` flags.

---

### `toll_lib.py` — Shared Normalization Utilities

Centralized helpers that MUST behave identically across all scripts:

**`normalize_plaza_code(raw)`** — Converts NPCI plaza geocode to zero-padded 6-digit string. Handles: non-breaking spaces, float artefacts ("350104.0"), 4/5-digit codes ("2001" → "002001").

**`normalise(name)`** — Canonical name matching key. Steps:
1. Split camelCase ("GazipurMain" → "Gazipur Main")
2. Uppercase
3. Remove parentheticals
4. Strip stop words: toll, plaza, fee, checkpoint, barrier, naka, phata, junction, bypass, expressway, highway, road, national, entry, exit, main, ramp, lane, terminal, border, etc.
5. Collapse non-alphanumerics to single spaces

**`normalise_compact(name)`** — Space-free variant for concatenated internal names. Runs `normalise()` then removes spaces and trailing suffixes (tollplaza, feeplaza, tollgate, checkpost, etc.).

**`norm_state(s)`** — Maps state abbreviations/variants to canonical names (e.g., "UP" → "UTTAR PRADESH", "J&K" → "JAMMU AND KASHMIR").

**`haversine_m(lat1, lon1, lat2, lon2)`** — Great-circle distance in metres.

**`in_india_polygon(lat, lng)`** — Point-in-polygon test against India boundary (with 13km coastal buffer for bridge/port tolls). Uses ray-casting algorithm.

**`near_inter_state_border(lat, lng, max_m=300)`** — True if point is within 300m of 2+ distinct state polygons (for classifying state-border tolls).

**`canonical_expressway(name)`** — Maps expressway name variants to canonical PRD pricing keys (e.g., "Delhi-Meerut Expressway" → "delhi - meerut expy").

---

## Parsers (`parsers/`)

### `format_detector.py` — PDF Format Classification

Opens PDF with pdfplumber, reads first page text, applies priority-ordered pattern matching:

| Priority | Detection Pattern | Result |
|----------|------------------|--------|
| 1 | "FASTag Statement" + "Sr No." | `fastag_a` |
| 2 | "FASTag E-Statement" | `fastag_d` |
| 3 | "Wallet Statement Report" / "HDFC Bank FasTag" | `fastag_d` |
| 4 | "Customer Details" + "Statement Date" + "Plaza Code" + "Toll Txn" | `fastag_b` |
| 5 | "Customer Details" + "Txn Time" + "Toll Plaza Name" | `fastag_d` |
| 6 | "STATEMENT OF ACCOUNT" + "Plaza Name" | `fastag_b_variant` |
| 7 | "Vehicle Statement" / "Fastag Statement" | `fastag_c` |
| 8 | "Generated on" + "Statement of Account" | `fastag_d` |
| 9 | "FASTAG ACCOUNT SUMMARY" | `fastag_d` |
| 10 | "Toll Transactions Report" / "TRANSACTIONID" + "TOLL_PLAZA_NAME" | `fastag_d` |
| 11 | "ICICI Bank eToll Payment" | `fastag_d` |
| 12 | "VEHICLE" + "SNO" + "Trip at" | `fastag_d` |
| 13 | "Transaction Details" + "Toll Txn" | `fastag_d` |
| 14 | "Plaza Code" / "Plaza Name:" | `fastag_d` |
| 15 | Text < 20 chars or None | `scanned_image` |
| 16 | Fallback | `unknown` |

---

### `fastag_format_a.py` — Simple FASTag Statement

**Table:** `Sr No | Date & Time | Remarks | Credit/Debit | Amount`  
**Plaza name:** From Remarks column — format "{lane_number}/{Plaza Name}"  
**Filter:** Only "Debit" rows  
**Vehicle:** From header section  

---

### `fastag_format_b.py` — Kotak Corporate + Statement of Account

**Sub-variant 1: Kotak 15-column table**
- Columns: Date/Time, Type, TxnID, PlazaCode, PlazaName(Description), DebitAmt, CreditAmt, OpenBal, CloseBal, ProcDate, TxnDate, TripNo, VRN, TagID, GroupName
- Filter: only "Toll Txn" rows
- Plaza name: cleaned from "Plaza\nName:\n{name}" format
- Date: supports MM/DD/YYYY AM/PM (US format from Kotak)

**Sub-variant 2: STATEMENT OF ACCOUNT (9-column)**
- Dynamic column detection from header row
- Columns: Reader date, Processed date, TxnID, Plaza Name, Plaza ID, Activity, Credit, Debit, Closing Balance
- Filter: only "Toll Debit" activity rows
- Skip: "Pool to Tag Autopay" duplicate wallet entries
- Vehicle: from "VRN/Chassis No" header field

---

### `fastag_format_c.py` — LogiPe / Third-party

**Table:** `Date&Time | TransactionDate&Time | vehicleNo | TransactionDetails | TransactionID | Debit`  
**Critical:** Amount in column [5] (Debit), NOT TransactionID column [4]  
**Multi-page:** Page 2+ have continuation tables without headers — reuses column mapping from page 1  
**Date format:** Compact "2025-08-0102:41:08" — inserts space at position 10  
**Plaza name:** From TransactionDetails column  

---

### `fastag_format_d.py` — Multi-Variant Catchall (10 sub-formats)

The largest parser. Auto-detects sub-variant from text and routes:

**D1: FASTag E-Statement** — 6-col with Vehicle No, Txn Time, Txn ID, Toll Plaza Name, Amount, Reader Time. Filters out Payment/Recharge/UPI rows. Skips non-toll tables (Load by UPI, CUG Payment) by header keyword filtering.

**D2: HDFC Wallet Statement** — 14-col. Filters: Narration="TOLLTXN" AND Transaction Type="DEBIT". Word-join handles newline-split names.

**D3: Wheeleye SOA** — 7-col. Plaza code ALWAYS from Transaction Type text ("toll fare - 002003"). Plaza name from column 6, fallback to Transaction Type text.

**D4: Trip format** — 6-col (VEHICLE, SNO, DATE, TYPE, IN, OUT). Plaza from "Trip at {name}". Amount from OUT column. Handles "Trip at\nGazipurMain" word joins.

**D5: Plain transactions** — 6-col (DateTime, LicencePlate, PlazaCode, Description, TxnID, Amount(DR)). Parses "Plaza Name:{name}- Lane ID:{lane}". Filters "Total" rows.

**D6: Kotak no-header** — Same 15-col as Format B but starts directly with "Transaction Details" (no "Customer Details" header).

**D7: SBI** — TRANSACTIONID, AMOUNT, DATE, TIME, VEHICLE, PLAZA_ID, PLAZA_NAME. Filter: Debit + Success.

**D8: ICICI** — Trip No, Trip Date, Location(Plaza-Lane), Licence Plate, Tag Serial, Toll Amount.

**D9: BlackBuck/IDFC** — Description-based: "Toll Payment at {Plaza} - {State}" or "Issuer Debit Transaction for toll fare - {CODE} - {PLAZA}". Filter: only "Debit" nature rows.

**D10: FASTAG ACCOUNT SUMMARY** — detected by keyword, routes to D9 logic.

---

### `vision_parser.py` — Gemini Vision AI Integration

**Model:** `gemini-3.1-flash-lite` (cheapest multimodal, fast at 380 tok/s)  
**Prompt:** Loaded from `gemini_prompt.txt` at runtime (130+ lines of structured extraction rules)

**Extraction logic:**
1. Check cache first (by file MD5 hash)
2. Read file bytes, determine MIME type
3. Call Gemini API with prompt + file (whole PDF, not page-by-page)
4. Parse JSON response (handles markdown code blocks)
5. Cache response
6. Convert to `TollTransaction` objects via `convert_to_transaction()`

**Response schema:** 3 metadata arrays:
- `toll_plaza_metadata[]` — toll slips, FASTag statements, monthly passes (toll_type=monthly)
- `checkpost_metadata[]` — MCD/SDMC passes, checkpost tax receipts
- `other_formats[]` — non-toll documents with raw_text

**Field value rules:**
- `null` = field not present in document
- `"blurred"` = field present but unreadable
- actual value = clearly readable

**Vehicle number special rule:** Only extract when explicitly labeled as vehicle/registration. Don't guess from serial/receipt/token numbers.

**Cost estimation:** Input: prompt(~1700 tokens) + image(~1120 tokens) or PDF page(~560 tokens). Output: ~400-1500 tokens. Per document: ~$0.0013.

---

### `vision_batch_processor.py` — Rate-Limited Batch Processing

Processes large batches through Gemini real-time API with:
- Token-bucket rate limiter (configurable RPM, default 10)
- ThreadPoolExecutor (configurable workers, default 3)
- Exponential backoff on rate limits (12s, 24s, 48s)
- Progress tracking with ETA
- Graceful Ctrl+C handling (saves progress via cache)
- Each worker gets its own VisionParser instance (thread-safe)

---

## Processors (`processors/`)

### `vehicle_mapper.py`
- Loads 853K vehicles from CSV (glob pattern for multiple repo files)
- Normalizes vehicle numbers before lookup
- Loads vehicle mapping rules from markdown file
- `enrich(txn)` → sets `vehicle_type` and `normalized_category`
- Tracks unmapped vehicles for reporting

### `direction_detector.py`
- Groups transactions by `(vehicle_number, normalized_plaza_name)`
- Sorts each group chronologically
- Walks through pairs:
  - First crossing → "single"
  - If next crossing within 24h → mark it "return", skip to next pair
  - After pair, next crossing starts fresh as "single"
- Window configurable via `config.json → direction_detection.window_hours`

### `plaza_code_mapper.py`
- Scans all transactions: where both name and code exist, builds `name → code` mapping
- Uses most frequent code when same name has multiple codes
- Applies to transactions that have name but no code
- Sets `toll_plaza_code_source = "mapped_from_fastag"`

### `confidence_scorer.py`
- **High:** digital source + all fields present
- **Medium:** Vision AI + all critical fields readable
- **Low:** Vision AI + missing/blurred critical fields
- Flags for review: plaza_name_empty, amount_parse_failed, date_not_found, vehicle_not_in_mapping, ocr_low_confidence

---

## Utils (`utils/`)

### `file_utils.py`
- `discover_files(directory, extensions)` — recursive file discovery
- `extract_vehicle_from_filename(filepath)` — parses vehicle number from the naming convention
- `is_pdf_scanned(filepath)` — quick check if PDF has extractable text
- `extract_images_from_pdf(filepath)` — converts PDF pages to images (for Vision AI fallback)

### `normalizers.py`
- `normalize_vehicle_number(raw)` — strips spaces/hyphens, uppercases, inserts leading zero ("DL1MA" → "DL01MA")
- `parse_date_flexible(date_str)` — tries 15+ date formats: DD/MM/YYYY, MM/DD/YYYY AM/PM, YYYY-MM-DD, DD-Mon-YYYY, compact, etc.
- `parse_amount(amount_str)` — strips ₹, commas, whitespace, returns float

### `manifest.py`
- `ProcessingManifest` class — load/save JSON, track file hashes, filter unprocessed
- Key: file path → {hash, status, records_extracted, timestamp, error}
- `filter_unprocessed(files)` — returns only files not yet in manifest (or hash changed)
- `mark_processed(path, count, status, error)` — update manifest entry
- `save()` — persist to disk

---

## Data Files (`data/`)

### `toll_master.csv` (National Toll Master — ~1,500 plazas)
Columns: dlv_id, final_name, toll_name_backend, alias_toll_name, toll_alias_name_backend, plaza_code, city, state, toll_lat, toll_lng, latlng_source, name_source, sources, nhai_nh_no, pricing_type, final_pricing, pricing_source, close_loop_toll_metadata, ...

Used by `match_toll_master.py` to validate extracted plaza names against known toll plazas.

### `Vendor Fleet Fastag ... - get lat longs.csv`
Input for geocoding — list of toll plaza names that need lat/lng coordinates from Google Places API.

### `Vendor Fleet Fastag ... - gemini+digital data matching.csv`
Results of matching Gemini-extracted data against digitally-extracted data (for validation).

### `extraction_for_gemini_filenames.txt`
Complete list of all 13,406 filenames staged for Vision AI batch processing.

### `extraction_for_gemini.zip`
Compressed archive of the 13,406 staged files.

---

## Configuration (`config.json`)

```json
{
  "input_dirs": {
    "fastag": "../internal input data/toll_charges__fastag_e_statements",
    "physical_slips": "../internal input data/toll_charges__physical_slips",
    "new_data": "../internal input data/new data",
    "docs_new_data": "../internal input data/documents for extracttion/new data",
    "docs_fastag": "../internal input data/documents for extracttion/toll_charges__fastag_e_statements",
    "docs_physical": "../internal input data/documents for extracttion/toll_charges__physical_slips",
    "proof_physical": "../internal input data/documents for extracttion/toll_proof_images/physical_slips",
    "proof_monthly": "../internal input data/documents for extracttion/toll_proof_images/monthly_passes",
    "proof_fastag": "../internal input data/documents for extracttion/toll_proof_images/fastag_e_statements"
  },
  "vehicle_mapping": {
    "repo_csv_pattern": "../internal input data/internal vehicle no to vehicle type mapping/vehicle_repo_report*.csv",
    "type_mapping_file": "../internal input data/internal vehicle no to vehicle type mapping/vehicle mapping.md"
  },
  "output_dir": "output",
  "cache_dir": "cache",
  "vision_ai": {
    "provider": "google",
    "model": "gemini-3.1-flash-lite",
    "api_key_env_var": "GOOGLE_API_KEY",
    "max_cost_usd": 5.00,
    "batch_rpm": 10,
    "batch_workers": 3,
    "max_retries": 3
  },
  "direction_detection": {
    "window_hours": 24
  }
}
```

**Adding new input folders:** Just add an entry to `input_dirs` — no code changes needed. Pipeline auto-discovers .pdf/.jpeg/.jpg/.png files recursively.

---

## Validation Rules (Built Into Parsers)

1. Amount must be positive numeric — flag if not
2. Date must be parseable (tries 15+ formats) — flag if all fail
3. Vehicle number must match Indian registration pattern `^[A-Z]{2}\d{2}[A-Z]` — reject Tag IDs like "EB30163"
4. Toll plaza name must not be empty — flag if not
5. Summary/total rows excluded — rows containing "Total" are skipped
6. Credit/reload/payment transactions excluded — only debit/toll rows
7. "Pool to Tag Autopay" duplicate rows excluded — only "Toll Debit" activity
8. Payment rows excluded — "Bharat Bill Pay", "UPI P2P", "Recharge" descriptions skipped
9. Non-toll tables excluded — headers containing "convenience", "gst", "gross amount" → skip entire table
10. Vehicle cross-validation — filename vehicle vs PDF vehicle: mismatch → keep PDF's number, flag for review
11. Vehicle fill from filename — if PDF has no vehicle number → fill from filename, flag with reason

---

## Error Handling

| Scenario | Behavior |
|----------|----------|
| PDF with 0 transactions | Mark "failed" in manifest, continue |
| Amount has ₹ symbol | Strip non-numeric chars |
| Unrecognized date format | Try all 15+ formats, flag if none work |
| Vehicle not in 853K mapping | Set types to None, flag needs_review |
| Same plaza has multiple codes | Use most frequent code for mapping |
| Multi-vehicle corporate PDF | Extract VRN per transaction row |
| Vision AI rate limit | Exponential backoff (12s, 24s, 48s) |
| Vision AI returns garbage JSON | Cache error result, flag for review |
| Pipeline crash mid-run | JSONL preserves all logged records; restart resumes from manifest |
| File corrupted/unreadable | Log error, mark "failed", continue |
| Multi-page table without header | Reuse column map from page 1 |
| Newlines splitting words in cells | Smart join: merge if lowercase→lowercase boundary |

---

## Important Notes for Future Development

- **Plaza codes must stay as strings** — `dtype=str` in pandas, TEXT in databases
- **Transaction log is source of truth** — CSV is regenerated from it; don't edit CSV directly
- **Cached Vision AI responses are immutable** — never modify files in `cache/vision_responses/`
- **Review reasons use pipe `|` separator** — not semicolons (avoids LibreOffice CSV confusion)
- **Direction detection is stateless per run** — re-running enrichments recalculates all directions from scratch
- **toll_lib.py must stay in sync** — if you change normalization logic, all matching/enrichment scripts must produce consistent results
