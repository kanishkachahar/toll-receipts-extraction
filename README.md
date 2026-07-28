# Toll Receipt Extraction & Validation Pipeline

A production Python pipeline that processes **33,000+ fleet driver toll reimbursement documents per month** — extracting structured transaction data from FASTag bank statements (6 format variants, 10+ sub-variants), physical toll slip photos, and monthly passes using a combination of **PDF table extraction** (pdfplumber) and **Vision AI** (Google Gemini).

---

## Problem Statement

A fleet management company reimburses drivers for highway toll charges. Each month, drivers submit toll-related documents in diverse formats:

- **FASTag e-statements** — bank-issued PDFs showing toll transactions debited from FASTag wallets (Kotak, HDFC, SBI, ICICI, LogiPe, BlackBuck, Wheeleye, IDFC First Bank)
- **Physical toll slips** — photos/scans of paper receipts from toll booths (when FASTag wasn't used)
- **Monthly/annual passes** — highway passes, MCD/SDMC municipal passes, checkpost receipts

The challenge: these documents come in **16+ distinct formats** with no standardization. Manual processing is infeasible at scale. This pipeline automates the entire extraction, validation, and enrichment workflow.

---

## Production Results

| Metric | Value |
|--------|-------|
| Total input documents processed | 33,343 |
| Digitally parsed (pdfplumber) | 19,937 files |
| Vision AI processed (Gemini) | 13,406 files |
| Total transactions extracted | 638,275 |
| Vehicle types successfully mapped | 99.98% (638,138 / 638,275) |
| Unique toll plazas identified | ~1,437 |
| Records needing human review | ~46,673 (7.3%) |

---

## Architecture

```
Input (33,343 docs)
    │
    ├── PDF with digital text ──→ format_detector.py ──→ Parser (A/B/C/D)
    │                                                          │
    ├── Scanned PDF (no text) ──→ Vision AI (Gemini) ──────────┤
    │                                                          │
    └── JPEG/PNG photos ────────→ Vision AI (Gemini) ──────────┤
                                                               │
                                                               ▼
                                              transactions_log.jsonl (streaming, crash-safe)
                                                               │
                                                               ▼
                                              Post-Processing Pipeline:
                                              ├── Vehicle type mapping (853K lookup)
                                              ├── Plaza code mapping (FASTag → all)
                                              ├── Direction detection (24h window)
                                              ├── Confidence scoring
                                              └── Vehicle cross-validation
                                                               │
                                                               ▼
                                              extracted_toll_data.csv (638K records)
```

---

## Key Features

- **16+ document format parsers** — handles FASTag statements from 8+ banks, each with different table structures
- **Vision AI integration** — Google Gemini 3.1 Flash Lite for scanned/photo documents with structured JSON extraction
- **Rate-limited batch processing** — token-bucket rate limiter, multi-threaded workers, exponential backoff
- **Vertex AI batch support** — 50% cost discount via async batch prediction API
- **Crash-safe streaming** — JSONL append-only log as source of truth; pipeline resumes from where it stopped
- **4-tier toll plaza matching** — plaza code → exact name → compact name → fuzzy match (85% threshold)
- **Direction detection** — pairs single/return trips within 24-hour windows
- **Vehicle cross-validation** — compares extracted vehicle numbers against filename metadata
- **Processing manifest** — MD5-based change detection; only processes new/modified files

---

## Repository Structure

```
toll-receipts/
├── README.md                           ← This file
├── .gitignore                          ← Excludes all data, outputs, cache, secrets
│
├── toll-price-extraction/              ← ALL PIPELINE CODE
│   ├── README.md                       ← Detailed technical documentation
│   ├── main.py                         ← Pipeline orchestrator (7 phases)
│   ├── config.json                     ← Input paths, model config, thresholds
│   ├── gemini_prompt.txt               ← Vision AI extraction prompt (130+ lines)
│   ├── toll_lib.py                     ← Shared normalization utilities
│   ├── enrich_extracted_data.py        ← Adds pass_type/expressway from Gemini JSON
│   ├── match_toll_master.py            ← 4-tier matching vs national toll master
│   ├── geocode_toll_plazas.py          ← Google Places API geocoding
│   ├── vision_batch_run.py             ← Vertex AI batch processing orchestrator
│   ├── requirements.txt                ← Python dependencies
│   │
│   ├── parsers/                        ← Format-specific document parsers
│   │   ├── base.py                     ← Abstract base + parser registry
│   │   ├── format_detector.py          ← Routes PDFs to correct parser (16 rules)
│   │   ├── fastag_format_a.py          ← Simple FASTag statement
│   │   ├── fastag_format_b.py          ← Kotak Corporate + SOA variant
│   │   ├── fastag_format_c.py          ← LogiPe (multi-page continuation)
│   │   ├── fastag_format_d.py          ← Multi-variant catchall (10 sub-formats)
│   │   ├── vision_parser.py            ← Gemini Vision AI integration + caching
│   │   └── vision_batch_processor.py   ← Rate-limited batch processor
│   │
│   ├── processors/                     ← Post-extraction enrichment
│   │   ├── vehicle_mapper.py           ← Vehicle number → type → category
│   │   ├── direction_detector.py       ← Single/return trip detection
│   │   ├── plaza_code_mapper.py        ← Name → NPCI code mapping
│   │   └── confidence_scorer.py        ← Quality scoring + review flagging
│   │
│   ├── models/
│   │   └── transaction.py              ← TollTransaction dataclass (15 fields)
│   │
│   ├── utils/
│   │   ├── file_utils.py              ← File discovery, hashing, vehicle-from-filename
│   │   ├── manifest.py                ← Processing state (resumability)
│   │   └── normalizers.py             ← Vehicle numbers, dates (15+ formats), amounts
│   │
│   ├── data/                           ← Reference data (GITIGNORED)
│   │   └── README.md                   ← Documents what belongs here
│   │
│   └── output/                         ← Generated outputs (GITIGNORED)
│       └── README.md                   ← Full output schema documentation
│
├── docs/                               ← Detailed documentation
│   ├── architecture.md                 ← Pipeline phases, data flow, design decisions
│   ├── parsers.md                      ← All parser formats documented in detail
│   ├── input-data.md                   ← Input file formats, naming conventions
│   ├── output-schema.md                ← Complete output CSV/JSONL schemas
│   └── samples/                        ← Sample JSON schemas (no real data)
│       ├── gemini_response_toll_slip.json
│       ├── gemini_response_monthly_pass.json
│       ├── gemini_response_checkpost.json
│       └── output_row_sample.json
│
├── internal input data/                ← SOURCE DOCUMENTS (GITIGNORED)
│   └── README.md                       ← Describes all input data in detail
│
└── extraction_for_gemini/              ← VISION AI QUEUE (GITIGNORED)
    └── README.md                       ← Describes the 13,406 staged files
```

---

## What's in Git vs What's Not

| In Git (code + documentation) | NOT in Git (private data) |
|-------------------------------|---------------------------|
| All Python scripts | `internal input data/` (33K documents + .env) |
| config.json, gemini_prompt.txt | `extraction_for_gemini/` (13K files) |
| requirements.txt | `toll-price-extraction/output/` (CSVs, JSONL, JSON) |
| All READMEs + docs/ | `toll-price-extraction/data/` (toll master, geocoding CSVs) |
| .gitignore | `toll-price-extraction/cache/` (Vision AI responses) |
| | `.env` files (API keys) |

The `docs/` folder and READMEs inside gitignored folders document the exact structure, schemas, and content of all data files so anyone can understand the pipeline without access to proprietary data.

---

## Quick Start

```bash
# Clone
git clone https://github.com/your-username/toll-receipts.git
cd toll-receipts/toll-price-extraction

# Install dependencies
pip install -r requirements.txt
# System dependency: poppler-utils (for pdf2image)
# Ubuntu/Debian: sudo apt install poppler-utils
# macOS: brew install poppler

# Set up environment
# Create: internal input data/.env
# GOOGLE_API_KEY=<your-gemini-api-key>
# GOOGLE_MAPS_API_KEY=<your-google-places-key>  (only for geocoding)

# Place your input documents in the folders referenced by config.json

# Run the pipeline
python3 main.py                    # Full pipeline (digital + Vision AI)
python3 main.py --skip-vision      # Digital parsing only (no API cost)
python3 main.py --force            # Reprocess all files (ignore cache)
python3 main.py --rebuild-csv      # Regenerate CSV from transaction log
python3 main.py --apply-corrections  # Merge manual corrections
```

---

## Pipeline Phases

| Phase | What Happens |
|-------|-------------|
| 1. Init | Loads config, initializes parsers, loads API keys from `.env` |
| 2. Discover | Scans all 9 configured input directories for PDF/JPEG/PNG files |
| 3. Classify + Parse | Routes each file: digital PDFs → immediate parsing; scanned/images → Vision AI queue |
| 5. Vision AI | Estimates cost, asks for confirmation, processes via rate-limited batch (10 RPM) |
| 6. Post-Process | Vehicle mapping, plaza code mapping, direction detection, confidence scoring, cross-validation |
| 7. Output | Writes `extracted_toll_data.csv`, `review_queue.csv`, `toll_plaza_code_mapping.csv` |

---

## Supported Document Formats

| Format ID | Source | Table Structure | Banks/Issuers |
|-----------|--------|-----------------|---------------|
| `fastag_a` | FASTag | 5-col (Sr No, Date, Remarks, Cr/Dr, Amount) | Generic FASTag |
| `fastag_b` | FASTag | 15-col with Plaza Code, VRN, Trip Number | Kotak Bank Corporate |
| `fastag_b_variant` | FASTag | 9-col dynamic (STATEMENT OF ACCOUNT) | Various |
| `fastag_c` | FASTag | 6-col multi-page continuation | LogiPe |
| `fastag_d` (10 variants) | FASTag | Various 6-14 col | HDFC, SBI, ICICI, Wheeleye, BlackBuck, IDFC First |
| `scanned_image` | Physical | Vision AI (Gemini) | Paper toll slips, monthly passes, MCD/SDMC |

See [`docs/parsers.md`](docs/parsers.md) for complete format documentation with column layouts and extraction logic.

---

## Cost Profile (Vision AI)

| Model | Pricing | Per Document | 13K Documents |
|-------|---------|-------------|---------------|
| Gemini 3.1 Flash Lite (real-time) | $0.25/1M input + $1.50/1M output | ~$0.0013 | ~$17 |
| Gemini 2.5 Flash (Vertex Batch, 50% off) | $0.125/1M input + $0.75/1M output | ~$0.0007 | ~$9 |

The pipeline prompts for confirmation before making API calls and displays cost estimates.

---

## Dependencies

```
pdfplumber>=0.10.0         # PDF table/text extraction
pandas>=2.0.0              # DataFrame operations
google-genai>=2.0.0        # Gemini Vision AI
thefuzz>=0.20.0            # Fuzzy string matching
Pillow>=10.0.0             # Image handling
pdf2image>=1.16.0          # PDF → image conversion
python-Levenshtein>=0.21.0 # Speed up fuzzy matching
```

System: `poppler-utils` (required by pdf2image for PDF rendering)

---

## Adapting for Your Use Case

This pipeline is designed around Indian toll documents but the architecture is adaptable:

1. **Add a new format**: Create a parser in `parsers/`, add detection rules to `format_detector.py`, register in `base.py`
2. **Add new input folders**: Add an entry to `config.json → input_dirs` — no code changes needed
3. **Modify the Gemini prompt**: Edit `gemini_prompt.txt` for different document types
4. **Change vehicle mapping**: Replace the CSV lookup in `vehicle_mapper.py`
5. **Adjust direction detection**: Change `window_hours` in `config.json`

---
