"""Text normalization utilities for vehicle numbers and plaza names."""

import re
from typing import Optional


def normalize_vehicle_number(raw: str) -> str:
    """
    Normalize Indian vehicle registration numbers to a consistent format.
    
    Handles variations like:
    - "DL1MA6238" → "DL01MA6238" (single digit district)
    - "DL 01 MA 6238" → "DL01MA6238" (spaces)
    - "dl01ma6238" → "DL01MA6238" (lowercase)
    - "DL-01-MA-6238" → "DL01MA6238" (hyphens)
    
    Returns uppercase, no-space, no-hyphen normalized form.
    """
    if not raw:
        return ""

    # Remove spaces, hyphens, dots
    cleaned = re.sub(r'[\s\-\.]', '', raw.upper())

    # Handle single-digit district code: "DL1MA" → "DL01MA"
    # Pattern: 2 state letters + single digit + letter(s)
    match = re.match(r'^([A-Z]{2})(\d)([A-Z])', cleaned)
    if match:
        cleaned = f"{match.group(1)}0{match.group(2)}{cleaned[3:]}"

    return cleaned


def normalize_plaza_name(name: str) -> str:
    """
    Normalize toll plaza names for consistent matching.
    
    Transformations:
    1. Lowercase
    2. Remove "toll plaza", "toll", "plaza" suffixes/words
    3. Remove extra whitespace
    4. Strip special characters (except spaces)
    
    Examples:
        "Madanpur Toll Plaza" → "madanpur"
        "HoskoteToll Plaza" → "hoskote"
        "Kopra Kharghar Toll Plaza" → "kopra kharghar"
        "MANESHAR7A" → "maneshar7a"
    """
    if not name:
        return ""

    result = name.lower().strip()

    # Remove common suffixes
    result = re.sub(r'\s*toll\s*plaza\s*', ' ', result)
    result = re.sub(r'\s*toll\s*$', '', result)
    result = re.sub(r'\s*plaza\s*$', '', result)

    # Remove special characters except alphanumeric and spaces
    result = re.sub(r'[^a-z0-9\s]', '', result)

    # Collapse whitespace
    result = re.sub(r'\s+', ' ', result).strip()

    return result


def parse_amount(raw: str) -> Optional[float]:
    """
    Parse amount string to float, handling currency symbols and formatting.
    
    Handles: "₹320.00", "320.00", "Rs. 320", "320", "1,250.00"
    Returns None if parsing fails.
    """
    if not raw:
        return None

    # Remove currency symbols, "Rs.", commas, whitespace
    cleaned = re.sub(r'[₹,\s]', '', raw)
    cleaned = re.sub(r'Rs\.?', '', cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.strip()

    if not cleaned:
        return None

    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_date_flexible(date_str: str) -> Optional["datetime"]:
    """
    Parse date string trying multiple Indian date formats.
    
    Supported formats:
    - DD/MM/YYYY HH:MM:SS (or HH:MM)
    - DD-MM-YYYY HH:MM:SS
    - YYYY-MM-DD HH:MM:SS
    - DD/MM/YYYY
    - DD-MM-YYYY
    - YYYY-MM-DD
    
    Returns datetime or None if all formats fail.
    """
    from datetime import datetime

    if not date_str:
        return None

    date_str = date_str.strip()

    formats = [
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %I:%M %p",
        "%d/%m/%Y %I:%M:%S %p",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d%H:%M:%S",  # No space (Format C quirk)
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%Y-%m-%d",
        # US format (MM/DD/YYYY) — some Kotak PDFs use this
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y",
    ]

    for fmt in formats:
        try:
            return datetime.strptime(date_str, fmt)
        except ValueError:
            continue

    return None
