# Architecture & Design Decisions

Deep dive into how the pipeline works, why specific choices were made, and how the components interact.

---

## High-Level Data Flow

```
┌──────────────────────────────────────────────────────────────────────────────────┐
│                              INPUT LAYER                                          │
│                                                                                  │
│  9 configured directories (config.json → input_dirs)                             │
│  33,343 files: .pdf, .jpeg, .jpg, .png                                          │
│                                                                                  │
│  File naming convention:                                                         │
│  TRP_FMS_REIMBURSEMENT_{YYYY-MM}_{CostCenter}_{Contract}_{Vehicle}_{Cat}_...     │
└──────────────────────────────────────┬───────────────────────────────────────────┘
                                       │
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────────┐
│                           CLASSIFICATION LAYER                                    │
│                                                                                  │
│  ┌─────────────────┐    ┌──────────────────────────┐                             │
│  │ Extension check  │───→│ format_detector.py        │                            │
│  │ .jpeg/.png → AI  │    │ (16 priority rules)       │                            │
│  └─────────────────┘    │                            │                            │
│                          │ Reads first page text,     │                            │
│                          │ pattern-matches to:        │                            │
│                          │ fastag_a/b/c/d/scanned/   │                            │
│                          │ unknown                    │                            │
│                          └──────────────────────────┘                             │
└──────────────────────────────────────┬───────────────────────────────────────────┘
                                       │
                          ┌────────────┴────────────┐
                          │                         │
                          ▼                         ▼
┌──────────────────────────────┐  ┌──────────────────────────────────────────────┐
│     DIGITAL PARSING           │  │          VISION AI                            │
│                               │  │                                              │
│  fastag_format_a.py           │  │  vision_parser.py (per-file)                 │
│  fastag_format_b.py           │  │  vision_batch_processor.py (batch)           │
│  fastag_format_c.py           │  │  vision_batch_run.py (Vertex AI)             │
│  fastag_format_d.py           │  │                                              │
│                               │  │  Model: Gemini 3.1 Flash Lite                │
│  Uses: pdfplumber tables      │  │  Prompt: gemini_prompt.txt (130+ lines)      │
│  Output: TollTransaction[]    │  │  Cache: MD5-based (never re-process)         │
│                               │  │  Rate: 10 RPM, 3 workers                    │
└──────────────┬───────────────┘  └──────────────────┬───────────────────────────┘
               │                                      │
               └──────────────────┬───────────────────┘
                                  │
                                  ▼
┌──────────────────────────────────────────────────────────────────────────────────┐
│                         STREAMING LOG (Source of Truth)                           │
│                                                                                  │
│  transactions_log.jsonl — one JSON object per line, append-only                  │
│  Crash-safe: partial writes don't corrupt; pipeline resumes from manifest        │
└──────────────────────────────────────┬───────────────────────────────────────────┘
                                       │
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────────┐
│                         POST-PROCESSING PIPELINE                                  │
│                                                                                  │
│  6a. Vehicle Mapper ──→ 853K vehicle lookup → type + normalized category         │
│  6b. Plaza Code Mapper ──→ builds name→code from FASTag, applies to all          │
│  6c. Direction Detector ──→ 24h window pairing → single/return                   │
│  6d. Confidence Scorer ──→ high/medium/low + review flagging                     │
│  6e. Vehicle Cross-Validation ──→ filename vs PDF content                        │
│  6f. Re-map Vehicles ──→ re-run mapping for filename-filled records              │
└──────────────────────────────────────┬───────────────────────────────────────────┘
                                       │
                                       ▼
┌──────────────────────────────────────────────────────────────────────────────────┐
│                              OUTPUT LAYER                                         │
│                                                                                  │
│  extracted_toll_data.csv        (638,275 rows × 15 columns)                      │
│  review_queue.csv               (46,673 flagged records)                         │
│  toll_plaza_code_mapping.csv    (1,437 name→code mappings)                       │
│  processing_manifest.json       (file tracking for resumability)                 │
└──────────────────────────────────────────────────────────────────────────────────┘
```

---

## Design Decisions

### 1. Table Extraction Over Regex

**Choice:** Use pdfplumber's `extract_tables()` as the primary extraction method for digital PDFs.

**Why:**
- FASTag PDFs are generated by banking systems with structured table layouts
- Table extraction handles column alignment, merged cells, and multi-line cells reliably
- Regex-based extraction breaks when banks change spacing/formatting
- pdfplumber preserves the positional relationship between columns

**Tradeoff:** Some compact formats (Format C — LogiPe) have text that runs together without clear table boundaries. For these, table extraction is tried first, then regex fallback.

### 2. Streaming JSONL as Source of Truth

**Choice:** Write each transaction to an append-only JSONL file immediately after extraction, rather than accumulating in memory and writing CSV at the end.

**Why:**
- Processing 33K files takes hours — if the process crashes at file 25,000, all 25,000 already-parsed transactions are safe
- Each JSON line is atomic — partial writes (power failure mid-line) corrupt only that one line
- The CSV is regenerated from JSONL (`--rebuild-csv`) — never edit the CSV directly
- Memory efficient: don't need to hold 638K records in RAM during extraction phase

### 3. Format Detector with Priority Rules

**Choice:** A single `detect_format()` function with 16 ordered rules rather than a machine-learning classifier.

**Why:**
- Bank formats are deterministic — specific keywords like "Wallet Statement Report" or "FASTag E-Statement" uniquely identify formats
- Rule-based detection is debuggable (you can see exactly which rule fired)
- Adding a new format = adding one `if` statement with a keyword check
- 100% accuracy on known formats (no false positives)
- Falls through to Vision AI for genuinely unknown formats

### 4. No Deduplication

**Choice:** All transactions are retained as-is, even if the same transaction appears in multiple documents.

**Why:** Business requirement — the accounting team handles deduplication in their own systems. The pipeline's job is faithful extraction, not reconciliation.

### 5. Filename as Authoritative Vehicle

**Choice:** When a PDF has no vehicle number in its content, the vehicle from the filename is used (and flagged for review).

**Why:** The filename follows a strict internal naming convention where the vehicle number is always correct (assigned by the fleet management system). PDFs lacking vehicle numbers are usually scanned physical slips where the vehicle wasn't printed on the receipt.

### 6. Plaza Codes as Strings

**Choice:** NPCI plaza geocodes are stored as zero-padded 6-digit strings ("002003"), never as integers.

**Why:** Leading zeros are semantically important (code "002003" ≠ "2003" in the NPCI system). Excel/pandas will silently strip leading zeros if loaded as integers. All code uses `dtype=str` for this column.

### 7. Immutable Vision AI Cache

**Choice:** Once a Gemini API response is cached (keyed by file MD5), it's never modified or deleted.

**Why:**
- Serves as an audit trail (what did the AI actually return?)
- Eliminates unnecessary API calls on re-runs (saves $17+ per full reprocess)
- If extraction logic changes, the raw response can be re-interpreted without re-calling the API

### 8. Direction Detection via Sliding Window

**Choice:** Group by (vehicle, plaza), sort chronologically, pair sequentially within 24h.

**Why:**
- Toll plazas charge differently for single vs return trips (return = discount)
- A 24h window captures genuine return trips (driver goes to destination and comes back same day)
- Sequential pairing handles multiple crossings: 1st=single, 2nd=return, 3rd=single, 4th=return...
- The window is configurable in `config.json → direction_detection.window_hours`

---

## Error Recovery

| Scenario | Pipeline Behavior |
|----------|-------------------|
| Crash mid-run | JSONL preserves all logged records; manifest tracks completion state; restart resumes |
| Vision AI rate limit (429) | Exponential backoff: 12s → 24s → 48s; auto-retry up to 3 times |
| Corrupt/unreadable PDF | Logs error, marks "failed" in manifest, continues to next file |
| Gemini returns invalid JSON | Caches error result; flags for review; doesn't block pipeline |
| User presses Ctrl+C | Graceful interrupt; saves progress via cache; can resume later |
| File content changed | MD5 hash mismatch → file is reprocessed on next run |

---

## Cost Control

The pipeline has multiple budget gates:

1. **Manifest-based skipping** — files already processed are never re-processed (by content hash)
2. **Vision AI cache** — cached responses are reused indefinitely
3. **Cost estimation** — before any API calls, shows projected cost and asks for confirmation
4. **Max cost config** — `config.json → vision_ai.max_cost_usd` (default $5.00)
5. **Batch processing** — Vertex AI batch API gives 50% discount over real-time

---

## Concurrency Model

Vision AI processing uses a **thread pool with a shared token-bucket rate limiter**:

```
                    ┌─────────────────────────────┐
                    │     Rate Limiter (10 RPM)    │
                    │     Shared across workers    │
                    └──────────────┬──────────────┘
                                   │
                    ┌──────────────┼──────────────┐
                    │              │              │
              ┌─────▼─────┐ ┌─────▼─────┐ ┌─────▼─────┐
              │  Worker 1  │ │  Worker 2  │ │  Worker 3  │
              │  (Thread)  │ │  (Thread)  │ │  (Thread)  │
              │            │ │            │ │            │
              │ VisionPar- │ │ VisionPar- │ │ VisionPar- │
              │ ser inst.  │ │ ser inst.  │ │ ser inst.  │
              └────────────┘ └────────────┘ └────────────┘
```

- Each worker has its own `VisionParser` instance (thread-safe; separate API client)
- Workers call `rate_limiter.acquire()` before each API call
- The rate limiter enforces `60 / RPM` seconds between any two requests globally
- I/O-bound workload → threads are appropriate (no GIL contention on network calls)

---

## Processing Manifest

The manifest (`processing_manifest.json`) enables the pipeline to be rerunnable without reprocessing:

```json
{
  "last_run": "2025-07-28T10:30:00",
  "total_files": 33343,
  "entries": [
    {
      "file_path": "/path/to/file.pdf",
      "file_hash": "a1b2c3d4...",       // MD5 of file content
      "status": "success",               // success | failed | skipped
      "records_extracted": 15,
      "processed_at": "2025-07-28T10:30:00",
      "error_message": null
    }
  ]
}
```

**Logic:**
- New file (hash not in manifest) → process
- Same file, same hash → skip
- Same path, different hash (content changed) → reprocess
- `--force` flag → ignore manifest, process everything
