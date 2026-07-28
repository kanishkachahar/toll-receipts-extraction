"""Detect the format of a PDF file to route to the correct parser."""

import pdfplumber
from typing import Optional


def detect_format(pdf_path: str) -> str:
    """
    Classify a PDF into one of the known formats.
    
    Returns:
        "fastag_a" - Simple FASTag statement (vehicle header + simple table)
        "fastag_b" - Kotak bank corporate format (15-column transaction table)
        "fastag_c" - Third-party issuer (Vehicle Statement / Fastag Statement)
        "fastag_b_variant" - STATEMENT OF ACCOUNT format (similar to B)
        "scanned_image" - No extractable text (needs Vision AI)
        "unknown" - Unrecognized format (flag for review)
    """
    try:
        with pdfplumber.open(pdf_path) as pdf:
            if len(pdf.pages) == 0:
                return "scanned_image"

            # Extract text from first page
            first_page_text = pdf.pages[0].extract_text()

            if first_page_text is None or len(first_page_text.strip()) < 20:
                return "scanned_image"

            text = first_page_text.strip()

            # Format A: Simple FASTag statement
            # Key markers: "FASTag Statement" in header, "Sr No." column
            if "FASTag Statement" in text and "Sr No." in text:
                return "fastag_a"

            # Format D1: "FASTag E-Statement" (different from Format A — has Customer Details but different table structure)
            if "FASTag E-Statement" in text:
                return "fastag_d"

            # Format D2: HDFC "Wallet Statement Report"
            if "Wallet Statement Report" in text or "HDFC Bank FasTag" in text:
                return "fastag_d"

            # Format B: Kotak bank corporate
            # Key markers: "Customer Details" + "Statement Date" + "Plaza Code" in column header
            # IMPORTANT: Must distinguish from FASTag E-Statement which also has Customer Details
            if "Customer Details" in text and "Statement Date" in text:
                # Check for the distinctive Kotak "Plaza Code" column header
                if "Plaza Code" in text and "Toll Txn" in text:
                    return "fastag_b"
                # Check for "Transaction Details" header with Kotak-specific columns
                elif "Transaction Details" in text and "Unique" in text and "Plaza Code" in text:
                    return "fastag_b"
                # If has "Txn Time" and "Toll Plaza Name" → it's Format D (E-Statement)
                elif "Txn Time" in text and "Toll Plaza Name" in text:
                    return "fastag_d"
                # If has "Transaction Details" but with different structure
                elif "Transaction Details" in text:
                    return "fastag_b"

            # Format B variant: STATEMENT OF ACCOUNT
            if "STATEMENT OF ACCOUNT" in text and "Plaza Name" in text:
                return "fastag_b_variant"

            # Format C: Third-party issuer
            if "Vehicle Statement" in text or "Fastag Statement" in text:
                return "fastag_c"

            # Format D3: "Generated on" + "Statement of Account" (simple)
            if "Generated on" in text and "Statement of Account" in text:
                return "fastag_d"

            # Format D: "FASTAG ACCOUNT SUMMARY" variant
            if "FASTAG ACCOUNT SUMMARY" in text:
                return "fastag_d"

            # Format D: SBI "Toll Transactions Report"
            if "Toll Transactions Report" in text or ("TRANSACTIONID" in text and "TOLL_PLAZA_NAME" in text):
                return "fastag_d"

            # Format D: ICICI eToll Payment History
            if "ICICI Bank eToll Payment" in text or ("Trip No" in text and "Location (Plaza" in text and "Toll" in text):
                return "fastag_d"

            # Format D4: Trip-based format (VEHICLE SNO DATE Trip at...)
            if "VEHICLE" in text and "SNO" in text and "Trip at" in text:
                return "fastag_d"

            # Format D5: Starts directly with "Transaction Details" + has "Toll Txn" (no header)
            if "Transaction Details" in text and "Toll Txn" in text:
                return "fastag_d"

            # Format D6: Has Plaza Code / Plaza Name in transaction rows (no formal header)
            if "Plaza Code" in text or "Plaza Name:" in text:
                return "fastag_d"

            # If we have text but don't recognize the format
            return "unknown"

    except Exception as e:
        print(f"  ⚠️  Error detecting format for {pdf_path}: {e}")
        return "unknown"


def get_first_page_text(pdf_path: str) -> Optional[str]:
    """Helper to get first page text for external use."""
    try:
        with pdfplumber.open(pdf_path) as pdf:
            if pdf.pages:
                return pdf.pages[0].extract_text()
    except Exception:
        pass
    return None
