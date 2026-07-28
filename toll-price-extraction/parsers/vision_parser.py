"""
Vision AI parser for scanned toll slips and JPEG photos.

Uses Google Gemini 2.5 Flash to extract structured data from images.
Includes cost estimation, caching, and confidence scoring.
"""

import base64
import hashlib
import json
import os
import re
from typing import Optional
from datetime import datetime

from models.transaction import TollTransaction
from utils.normalizers import normalize_vehicle_number, parse_amount, parse_date_flexible


class VisionParser:
    """Parse toll slip images using Google Gemini 2.5 Flash API."""

    PROMPT = """You are an expert Indian toll document extraction engine.
Extract structured data from the provided toll-related document image.

The image may be:
1. Physical toll slip (paper receipt from toll booth)
2. FASTag transaction statement/screenshot
3. Monthly toll pass (highway toll monthly/annual pass)
4. MCD windshield pass
5. SDMC toll pass
6. Checkpost tax receipt
7. Toll transaction history screenshot
8. FASTag SMS screenshot
9. Parking slip, fuel receipt, weighbridge slip, or any other non-toll document

--------------------------------------------------
CRITICAL RULES
--------------------------------------------------
1. Extract ONLY information clearly visible in the image.
2. NEVER guess or infer missing values.
3. Preserve original text exactly as printed (do not normalize names).
4. Dates: extract in DD/MM/YYYY format. If only partial, extract what's visible.
5. Times: extract in HH:MM:SS or HH:MM format as printed.
6. Amounts: extract as numbers only (no currency symbols).
7. Return ONLY valid JSON — no explanations, no markdown, no commentary.

--------------------------------------------------
FIELD VALUE RULES — APPLIES TO EVERY KEY
--------------------------------------------------
For EVERY field in the output, use this logic:
- If the field/information is NOT PRESENT in the document at all: null
- If the field IS PRESENT but text is blurry, cropped, or unreadable: "blurred"
- If the field IS PRESENT and clearly readable: the actual value

This applies to ALL keys without exception.

--------------------------------------------------
VEHICLE NUMBER — SPECIAL RULE
--------------------------------------------------
- Extract vehicle_number ONLY when it is explicitly labeled as a vehicle/registration number.
- Do NOT guess vehicle numbers from random numbers, serial numbers, receipt numbers, or stamp numbers.
- A vehicle number looks like: 2 state letters + 2 digits + 1-3 letters + 1-4 digits
- If no clear vehicle registration label is visible, set vehicle_number to null.
- Receipt numbers, token numbers, serial numbers are NOT vehicle numbers.

--------------------------------------------------
EXHAUSTIVE EXTRACTION — MANDATORY
--------------------------------------------------
8. You MUST extract EVERY SINGLE transaction row visible in the image.
9. Do NOT summarize, condense, or skip any rows.
10. If there are 50 rows visible, output 50 objects in the array.
11. If there are 100 rows visible, output 100 objects in the array.
12. Count your output. If fewer than visible rows, you have FAILED.
13. Each row in a table = one object in the array.
14. For multi-page documents: extract ALL transactions from ALL visible pages.
15. Skip credit/recharge/top-up/payment rows — only extract DEBIT/TOLL transactions.
16. For multi-page documents where each page is a separate receipt/pass/slip: each page = one object in the array. Do NOT merge different pages into one entry.

--------------------------------------------------
OUTPUT FORMAT (3 dicts — choose based on document type)
--------------------------------------------------
{
  "confidence": "high | medium | low",
  "document_type": ["identify freely — predefined: toll_slip, fastag_statement, monthly_pass, mcd_pass, sdmc_pass, checkpost_tax_receipt, transaction_history. Or describe freely: parking_slip, fuel_receipt, diesel_receipt, maintenance_charge, donation_receipt, weighbridge_slip, etc."],

  "toll_plaza_metadata": [
    {
      "toll_plaza_name": "exact name as printed or null",
      "toll_plaza_code": "plaza code/ID if visible or null",
      "vehicle_number": "whatever is visible (full or partial) or null",
      "vehicle_number_confidence": "full | partial | null",
      "vehicle_class": "vehicle category as stated in document or null",
      "amount": numeric_amount_in_rupees_or_null,
      "pass_amount": numeric_pass_amount_or_null,
      "transaction_date": "DD/MM/YYYY or null",
      "transaction_time": "HH:MM:SS or HH:MM or null",
      "toll_type": "one_time | monthly | annual | null",
      "payment_method": "cash | fastag | upi or null",
      "valid_for_month": "month and year if monthly/annual pass or null",
      "valid_from": "DD/MM/YYYY or null",
      "valid_to": "DD/MM/YYYY or null",
      "expressway_name": "any road, expressway, highway, street, or location name associated with the toll or null",
      "state": "state name if visible or null"
    }
  ],

  "checkpost_metadata": [
    {
      "checkpost_name": "name of checkpost or toll plaza or null",
      "toll_plaza_name": "toll plaza name if visible or null",
      "vehicle_number": "whatever is visible (full or partial) or null",
      "vehicle_number_confidence": "full | partial | null",
      "vehicle_class": "vehicle class or null",
      "pass_type": "one_time | monthly | annual | null",
      "tax_mode": "tax mode as printed or null",
      "tax_amount": numeric_or_null,
      "pass_amount": numeric_pass_amount_or_null,
      "valid_for_month": "month and year if monthly pass or null",
      "valid_from": "DD/MM/YYYY or null",
      "valid_to": "DD/MM/YYYY or null",
      "payment_date": "DD/MM/YYYY or null",
      "expressway_name": "any road, expressway, highway, street, or location name associated with the toll or null",
      "state": "state name or null"
    }
  ],

  "other_formats": [
    {
      "document_type": "the identified non-toll document type (parking_slip, fuel_receipt, diesel_receipt, weighbridge_slip, donation_receipt, maintenance_charge, etc.)",
      "vehicle_number": "whatever is visible (full or partial) or null",
      "vehicle_number_confidence": "full | partial | null",
      "amount": numeric_amount_or_null,
      "date": "DD/MM/YYYY or null",
      "raw_text": "complete readable text extracted from the document exactly as visible"
    }
  ]
}

--------------------------------------------------
DOCUMENT-SPECIFIC OUTPUT RULES
--------------------------------------------------
- toll_slip, fastag_statement, transaction_history: use "toll_plaza_metadata" with toll_type = "one_time"
- monthly_pass (highway toll monthly/annual pass): use "toll_plaza_metadata" with toll_type = "monthly" or "annual"
- mcd_pass: use "checkpost_metadata" with pass_type = "monthly"
- sdmc_pass (any document with SDMC in name): use "checkpost_metadata" with pass_type = "monthly"
- checkpost_tax_receipt: use "checkpost_metadata" with pass_type from tax_mode or "one_time"
- NON-TOLL documents (parking, fuel, diesel, weighbridge, donation, maintenance, etc.): use "other_formats" ONLY. Do NOT put them in toll_plaza_metadata or checkpost_metadata.
- Only include the dict(s) relevant to the document. OMIT the rest entirely.
- If a document has mixed content (toll + non-toll), include relevant dicts for each.
- "document_type" is always an array.

--------------------------------------------------
CONFIDENCE RULES
--------------------------------------------------
high: All critical fields clearly readable
medium: Some fields partially readable or slightly blurry
low: Image very blurry, cropped, or mostly unreadable

--------------------------------------------------
EXTRACTION NOTES
--------------------------------------------------
- For monthly/annual passes: set toll_type = "monthly" or "annual", extract validity and pass_amount
- For MCD/SDMC passes: put in checkpost_metadata with pass_type = "monthly"
- For checkpost receipts: extract tax amount, checkpost name, vehicle class
- For transaction history/statements: extract EVERY SINGLE ROW as a separate object
- If amount appears multiple times (fee + total), use the INDIVIDUAL line item amount, NOT the combined total.
- If a document shows multiple charges (e.g., SDMC pass + checkpost tax), extract each as a SEPARATE entry with its own individual amount.
- SDMC pass amount goes in "pass_amount" field. Checkpost tax amount goes in "tax_amount" field. They are separate entries.
- For NON-TOLL documents: put in "other_formats" with raw_text containing all readable text. Do NOT force them into toll or checkpost dicts.
- REMINDER: For every field — null if not present, "blurred" if unreadable, actual value if clear.
- REMINDER: Do NOT guess vehicle numbers from serial numbers or receipt numbers."""

    def __init__(self, api_key: Optional[str] = None, model: str = "gemini-3.1-flash-lite"):
        self.model = model
        self.api_key = api_key or os.environ.get("GOOGLE_API_KEY")
        self.cache_dir = None
        self._client = None
        
        # Load prompt from file if available, otherwise use class PROMPT
        prompt_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gemini_prompt.txt")
        if os.path.exists(prompt_path):
            with open(prompt_path, "r") as f:
                self._prompt = f.read().strip()
        else:
            self._prompt = self.PROMPT

    def _get_client(self):
        """Lazy-initialize the Gemini client."""
        if self._client is None:
            if not self.api_key:
                raise ValueError("No API key. Set GOOGLE_API_KEY environment variable.")
            from google import genai
            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def set_cache_dir(self, cache_dir: str):
        """Set directory for caching Vision AI responses."""
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)

    def estimate_cost(self, file_paths: list[str]) -> dict:
        """
        Estimate the cost of processing a batch of images/PDFs.
        
        Gemini 3.1 Flash Lite pricing:
          - Input:  $0.25 / 1M tokens
          - Output: $1.50 / 1M tokens
        
        Token estimates per document:
          - Prompt text: ~1,700 tokens
          - Image (JPEG): ~1,120 tokens (default resolution)
          - PDF per page: ~560 tokens (medium resolution)
          - Output (JSON): ~400 tokens (single page), ~1,500 tokens (multi-page)
        
        Cost per single-page document: ~$0.0013 (image) / ~$0.0012 (PDF)
        """
        INPUT_PRICE_PER_TOKEN = 0.25 / 1_000_000   # $0.25 per 1M tokens
        OUTPUT_PRICE_PER_TOKEN = 1.50 / 1_000_000  # $1.50 per 1M tokens
        PROMPT_TOKENS = 1700
        IMAGE_TOKENS = 1120  # JPEG/PNG at default resolution
        PDF_PAGE_TOKENS = 560  # PDF page at medium resolution
        OUTPUT_TOKENS_SINGLE = 400
        OUTPUT_TOKENS_MULTI = 1500

        # Filter out already-cached files
        uncached = []
        for fp in file_paths:
            if not self._get_cached_response(fp):
                uncached.append(fp)

        # Estimate cost per file based on extension
        total_cost = 0.0
        for fp in uncached:
            ext = os.path.splitext(fp)[1].lower()
            if ext == ".pdf":
                # Assume average 2 pages per PDF for estimation
                avg_pages = 2
                input_tokens = PROMPT_TOKENS + (PDF_PAGE_TOKENS * avg_pages)
                output_tokens = OUTPUT_TOKENS_MULTI
            else:
                # JPEG/PNG — single image
                input_tokens = PROMPT_TOKENS + IMAGE_TOKENS
                output_tokens = OUTPUT_TOKENS_SINGLE

            cost = (input_tokens * INPUT_PRICE_PER_TOKEN) + (output_tokens * OUTPUT_PRICE_PER_TOKEN)
            total_cost += cost

        avg_cost = total_cost / len(uncached) if uncached else 0.0

        return {
            "total_files": len(file_paths),
            "already_cached": len(file_paths) - len(uncached),
            "to_process": len(uncached),
            "avg_cost_per_document_usd": round(avg_cost, 6),
            "estimated_total_cost_usd": round(total_cost, 4),
            "estimated_total_cost_inr": round(total_cost * 85, 2),
            "files_to_process": [os.path.basename(f) for f in uncached],
            "pricing_note": "Gemini 3.1 Flash Lite: $0.25/1M input + $1.50/1M output",
        }

    def extract(self, image_path: str) -> dict:
        """
        Extract toll data from an image using Gemini 2.5 Flash.
        
        Uses cached response if available. Stores response in cache on success.
        
        Returns dict with extracted fields + raw_response for audit.
        """
        # Check cache first
        cached = self._get_cached_response(image_path)
        if cached:
            return cached

        # Make API call
        if not self.api_key:
            return {
                "error": "No API key configured. Set GOOGLE_API_KEY environment variable.",
                "confidence": "low",
                "needs_review": True,
            }

        try:
            client = self._get_client()
            from google.genai import types

            # Read image file
            image_bytes = open(image_path, "rb").read()

            # Determine media type
            ext = os.path.splitext(image_path)[1].lower()
            mime_type = {
                ".jpeg": "image/jpeg",
                ".jpg": "image/jpeg",
                ".png": "image/png",
                ".pdf": "application/pdf",
            }.get(ext, "image/png")

            # Create the image part
            image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)

            # Call Gemini
            response = client.models.generate_content(
                model=self.model,
                contents=[self._prompt, image_part],
                config=types.GenerateContentConfig(
                    temperature=0,
                    max_output_tokens=65536,
                ),
            )

            # Parse response
            raw_text = response.text.strip()

            # Extract JSON from response (may have markdown code block)
            json_str = raw_text
            if "```" in raw_text:
                parts = raw_text.split("```")
                if len(parts) >= 2:
                    json_match = parts[1]
                    if json_match.startswith("json"):
                        json_match = json_match[4:]
                    json_str = json_match.strip()

            result = json.loads(json_str)
            result["source_file"] = os.path.basename(image_path)

            # Cache the response (clean — without raw_response to save space)
            self._cache_response(image_path, result)

            return result

        except json.JSONDecodeError as e:
            result = {
                "error": f"Failed to parse AI response as JSON: {e}",
                "confidence": "low",
            }
            self._cache_response(image_path, result)
            return result

        except Exception as e:
            return {
                "error": f"Vision API call failed: {str(e)}",
                "confidence": "low",
            }

    def convert_to_transaction(
        self, result: dict, image_path: str, fallback_vehicle: Optional[str] = None
    ) -> list[TollTransaction]:
        """Convert Vision AI result dict to a list of TollTransactions (supports multi-transaction images)."""
        if "error" in result:
            return [TollTransaction(
                toll_plaza_name="EXTRACTION_FAILED",
                vehicle_number=fallback_vehicle or "",
                vehicle_number_raw=fallback_vehicle or "",
                amount=0.0,
                source="physical_slip",
                source_file=os.path.basename(image_path),
                confidence="low",
                needs_review=True,
                review_reason=result["error"],
            )]

        transactions_out = []
        confidence = result.get("confidence", "low")
        doc_type = result.get("document_type", ["unknown"])
        if isinstance(doc_type, str):
            doc_type = [doc_type]

        # Determine source type
        source = "physical_slip"
        if any(t in doc_type for t in ["monthly_pass", "mcd_pass"]):
            source = "monthly_pass"

        # Handle toll_plaza_metadata array (new prompt format)
        txn_list = result.get("toll_plaza_metadata", [])

        # Backward compatibility: also check "transactions" key (old format)
        if not txn_list:
            txn_list = result.get("transactions", [])

        # Also check "toll_information" key (intermediate format)
        if not txn_list:
            txn_list = result.get("toll_information", [])

        # Handle monthly_pass_metadata (extract as toll transactions too)
        pass_list = result.get("monthly_pass_metadata", [])
        if isinstance(pass_list, dict):
            pass_list = [pass_list]
        for pass_data in pass_list:
            txn_list.append({
                "toll_plaza_name": pass_data.get("toll_plaza_name"),
                "toll_plaza_code": None,
                "vehicle_number": pass_data.get("vehicle_number"),
                "vehicle_number_confidence": pass_data.get("vehicle_number_confidence"),
                "vehicle_class": pass_data.get("vehicle_class"),
                "amount": pass_data.get("pass_amount"),
                "transaction_date": pass_data.get("valid_from"),
                "transaction_time": None,
                "toll_type": pass_data.get("pass_type"),
                "expressway_name": pass_data.get("expressway_name"),
                "state": pass_data.get("state"),
            })

        # Handle checkpost_metadata
        checkpost_list = result.get("checkpost_metadata", [])
        if isinstance(checkpost_list, dict):
            checkpost_list = [checkpost_list]
        for cp_data in checkpost_list:
            # For SDMC/MCD passes, use pass_amount; for checkpost receipts, use tax_amount
            cp_amount = cp_data.get("pass_amount") if cp_data.get("pass_amount") else cp_data.get("tax_amount")
            txn_list.append({
                "toll_plaza_name": cp_data.get("checkpost_name") or cp_data.get("toll_plaza_name"),
                "toll_plaza_code": None,
                "vehicle_number": cp_data.get("vehicle_number"),
                "vehicle_number_confidence": cp_data.get("vehicle_number_confidence"),
                "vehicle_class": cp_data.get("vehicle_class"),
                "amount": cp_amount,
                "transaction_date": cp_data.get("payment_date") or cp_data.get("valid_from"),
                "transaction_time": None,
                "toll_type": cp_data.get("pass_type") or "one_time",
                "state": cp_data.get("state"),
            })

        # Backward compatibility: if no arrays found, treat as single flat record
        if not txn_list and "toll_plaza_name" in result:
            txn_list = [result]

        for txn_data in txn_list:
            plaza_name = txn_data.get("toll_plaza_name") or ""
            plaza_code = txn_data.get("toll_plaza_code") or None
            amount_raw = txn_data.get("amount")
            date_str = txn_data.get("transaction_date")
            time_str = txn_data.get("transaction_time")
            vehicle_raw = txn_data.get("vehicle_number") or fallback_vehicle or ""
            vehicle_class = txn_data.get("vehicle_class")
            toll_type = txn_data.get("toll_type")

            # Parse amount
            if isinstance(amount_raw, (int, float)):
                amount = float(amount_raw)
            else:
                amount = parse_amount(str(amount_raw)) if amount_raw else None

            # Parse date + time
            full_date_str = date_str or ""
            if time_str:
                full_date_str = f"{date_str} {time_str}" if date_str else ""
            date = parse_date_flexible(full_date_str) if full_date_str else None

            # Determine if needs review
            needs_review = (
                confidence == "low"
                or amount is None
                or amount <= 0
                or not plaza_name
            )

            review_reasons = []
            if confidence == "low":
                review_reasons.append("ocr_low_confidence")
            if amount is None or amount <= 0:
                review_reasons.append("amount_parse_failed")
            if not plaza_name:
                review_reasons.append("plaza_name_empty")
            if date is None:
                review_reasons.append("date_not_found")

            transactions_out.append(TollTransaction(
                toll_plaza_name=plaza_name,
                toll_plaza_code=plaza_code,
                toll_plaza_code_source="direct" if plaza_code else None,
                vehicle_number=normalize_vehicle_number(vehicle_raw),
                vehicle_number_raw=vehicle_raw,
                actual_vehicle_category=vehicle_class,
                amount=amount or 0.0,
                direction=None,  # direction detected in post-processing, not by Gemini
                date=date,
                source=source,
                source_file=os.path.basename(image_path),
                confidence=confidence,
                needs_review=needs_review,
                review_reason=" | ".join(review_reasons) if review_reasons else None,
            ))

        # If no transactions extracted at all, return a placeholder
        if not transactions_out:
            transactions_out.append(TollTransaction(
                toll_plaza_name="",
                vehicle_number=normalize_vehicle_number(fallback_vehicle) if fallback_vehicle else "",
                vehicle_number_raw=fallback_vehicle or "",
                amount=0.0,
                source=source,
                source_file=os.path.basename(image_path),
                confidence="low",
                needs_review=True,
                review_reason="no_transactions_extracted",
            ))

        return transactions_out

    def _get_cache_path(self, image_path: str) -> Optional[str]:
        """Get cache file path for a given image."""
        if not self.cache_dir:
            return None
        file_hash = hashlib.md5(open(image_path, "rb").read()).hexdigest()
        return os.path.join(self.cache_dir, f"{file_hash}.json")

    def _get_cached_response(self, image_path: str) -> Optional[dict]:
        """Check if we have a cached response for this image."""
        cache_path = self._get_cache_path(image_path)
        if cache_path and os.path.exists(cache_path):
            try:
                with open(cache_path, "r") as f:
                    return json.load(f)
            except Exception:
                pass
        return None

    def _cache_response(self, image_path: str, result: dict):
        """Cache the API response for future runs."""
        cache_path = self._get_cache_path(image_path)
        if cache_path:
            os.makedirs(os.path.dirname(cache_path), exist_ok=True)
            with open(cache_path, "w") as f:
                json.dump(result, f, indent=2)
