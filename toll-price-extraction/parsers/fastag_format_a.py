"""
Parser for FASTag Format A — Simple FASTag statement.

Structure:
    FASTag Statement
    Name: ...
    Vehicle Number: AS25CC7873
    Vehicle Category: VC04(Car/Jeep/VAN)
    ...
    Sr No. | Date & Time | Remarks | Credit/Debit | Amount (Rs.)
    1      | 26/07/2025 01:34 pm | 19/Madanpur Toll Plaza | Debit | 65.00

Key features:
    - Vehicle number in header
    - Simple table with Sr No, Date & Time, Remarks (code/plaza name), Credit/Debit, Amount
    - Remarks format: "{lane_number}/{Plaza Name}" (or just plaza name)
    - Single vehicle per PDF
"""

import re
import os
import pdfplumber
from datetime import datetime
from typing import Optional

from parsers.base import BaseParser
from models.transaction import TollTransaction
from utils.normalizers import normalize_vehicle_number, parse_amount, parse_date_flexible


class FastagFormatAParser(BaseParser):
    """Parser for simple FASTag statement format."""

    @property
    def format_name(self) -> str:
        return "FASTag Format A (Simple Statement)"

    def parse(self, file_path: str) -> list[TollTransaction]:
        """Extract transactions from a Format A FASTag PDF."""
        transactions = []

        try:
            with pdfplumber.open(file_path) as pdf:
                # Extract vehicle info from header (first page)
                vehicle_number_raw = self._extract_vehicle_number(pdf.pages[0])
                vehicle_number = normalize_vehicle_number(vehicle_number_raw) if vehicle_number_raw else ""
                vehicle_category = self._extract_vehicle_category(pdf.pages[0])

                # Process all pages for transactions
                for page in pdf.pages:
                    page_transactions = self._parse_page(
                        page, vehicle_number, vehicle_number_raw, vehicle_category, file_path
                    )
                    transactions.extend(page_transactions)

        except Exception as e:
            print(f"  ⚠️  Error parsing Format A file {os.path.basename(file_path)}: {e}")

        return transactions

    def _extract_vehicle_number(self, page) -> Optional[str]:
        """Extract vehicle number from the header section."""
        text = page.extract_text()
        if not text:
            return None

        # Look for "Vehicle Number: XXXX" pattern
        match = re.search(r'Vehicle\s*Number\s*[:\-]\s*([A-Z0-9]+)', text, re.IGNORECASE)
        if match:
            return match.group(1).strip()

        return None

    def _extract_vehicle_category(self, page) -> Optional[str]:
        """Extract vehicle category from the header section (e.g., 'VC04(Car/Jeep/VAN)')."""
        text = page.extract_text()
        if not text:
            return None

        match = re.search(r'Vehicle\s*Category\s*[:\-]\s*(.+?)(?:\n|$)', text, re.IGNORECASE)
        if match:
            return match.group(1).strip()

        return None

    def _parse_page(
        self, page, vehicle_number: str, vehicle_number_raw: str, vehicle_category: Optional[str], file_path: str
    ) -> list[TollTransaction]:
        """Parse a single page for transaction rows."""
        transactions = []

        tables = page.extract_tables()
        if not tables:
            return transactions

        for table in tables:
            if not table or len(table) < 2:
                continue

            # Check if this is the transaction table (has "Sr No." header)
            header = table[0]
            if not header or not any("Sr" in str(h) for h in header if h):
                continue

            # Process data rows (skip header)
            for row in table[1:]:
                txn = self._parse_row(row, vehicle_number, vehicle_number_raw, vehicle_category, file_path)
                if txn:
                    transactions.append(txn)

        return transactions

    def _parse_row(
        self, row: list, vehicle_number: str, vehicle_number_raw: str, vehicle_category: Optional[str], file_path: str
    ) -> Optional[TollTransaction]:
        """Parse a single transaction row."""
        if not row or len(row) < 5:
            return None

        # Row format: [Sr No, Date & Time, Remarks, Credit/Debit, Amount]
        try:
            # Skip non-debit transactions (credits/reloads)
            credit_debit = str(row[3] or "").strip()
            if "debit" not in credit_debit.lower():
                return None

            # Parse date
            date_str = str(row[1] or "").strip()
            date = parse_date_flexible(date_str)

            # Parse remarks to get plaza name and code
            remarks = str(row[2] or "").strip()
            plaza_name, plaza_code = self._parse_remarks(remarks)

            # Parse amount
            amount_str = str(row[4] or "").strip()
            amount = parse_amount(amount_str)
            if amount is None or amount <= 0:
                return None

            return TollTransaction(
                toll_plaza_name=plaza_name,
                toll_plaza_code=plaza_code,
                toll_plaza_code_source="direct" if plaza_code else None,
                vehicle_number=vehicle_number,
                vehicle_number_raw=vehicle_number_raw or "",
                actual_vehicle_category=vehicle_category,
                amount=amount,
                date=date,
                source="fastag",
                source_file=os.path.basename(file_path),
                confidence="high",
                needs_review=date is None,
                review_reason="date_parse_failed" if date is None else None,
            )

        except Exception as e:
            return None

    def _parse_remarks(self, remarks: str) -> tuple[str, Optional[str]]:
        """
        Parse the Remarks field to extract plaza name and optional code.
        
        Remarks format varies:
        - "19/Madanpur Toll Plaza" → ("Madanpur Toll Plaza", None)
        - "3780060L226072513342\n19/Madanpur Toll Plaza" → ("Madanpur Toll Plaza", None)
        
        The numeric prefix before "/" is a lane number, not a plaza code.
        """
        if not remarks:
            return ("", None)

        # If multi-line, take the line that contains the plaza name
        lines = remarks.split('\n')
        plaza_line = ""
        for line in lines:
            # Plaza name line typically has "/" followed by text
            if '/' in line and any(c.isalpha() for c in line.split('/')[-1]):
                plaza_line = line
                break

        if not plaza_line:
            # Fallback: use the last line or full string
            plaza_line = lines[-1] if lines else remarks

        # Extract plaza name: remove lane number prefix (digits + /)
        match = re.match(r'\d+\s*/\s*(.+)', plaza_line)
        if match:
            plaza_name = match.group(1).strip()
        else:
            plaza_name = plaza_line.strip()

        # Format A doesn't have plaza codes in the standard sense
        return (plaza_name, None)
