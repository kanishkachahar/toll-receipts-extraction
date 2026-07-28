"""File handling utilities: hashing, discovery, image extraction."""

import hashlib
import os
import glob
from pathlib import Path
from typing import Optional

import pdfplumber
from PIL import Image


def compute_file_hash(file_path: str) -> str:
    """Compute MD5 hash of file content for change detection."""
    hasher = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def discover_files(directory: str, extensions: Optional[list[str]] = None) -> list[str]:
    """
    Discover all files in a directory (non-recursive).
    
    Args:
        directory: Path to scan
        extensions: Optional list of extensions to filter (e.g., ['.pdf', '.jpeg'])
    
    Returns:
        List of absolute file paths
    """
    if not os.path.isdir(directory):
        return []

    files = []
    for entry in os.listdir(directory):
        full_path = os.path.join(directory, entry)
        if not os.path.isfile(full_path):
            continue
        if extensions:
            ext = os.path.splitext(entry)[1].lower()
            if ext not in extensions:
                continue
        files.append(full_path)

    return sorted(files)


def is_pdf_scanned(pdf_path: str) -> bool:
    """
    Check if a PDF is a scanned image (no extractable text).
    
    Returns True if the first page has no text or negligible text.
    """
    try:
        with pdfplumber.open(pdf_path) as pdf:
            if len(pdf.pages) == 0:
                return True
            text = pdf.pages[0].extract_text()
            if text is None or len(text.strip()) < 20:
                return True
            return False
    except Exception:
        return True


def extract_images_from_pdf(pdf_path: str, output_dir: str) -> list[str]:
    """
    Extract images from a scanned PDF and save as individual image files.
    Uses pdf2image for reliable conversion.
    
    Returns list of saved image file paths.
    """
    try:
        from pdf2image import convert_from_path

        images = convert_from_path(pdf_path, dpi=200)
        saved_paths = []
        base_name = Path(pdf_path).stem

        os.makedirs(output_dir, exist_ok=True)

        for i, img in enumerate(images):
            img_path = os.path.join(output_dir, f"{base_name}_page_{i + 1}.png")
            img.save(img_path, "PNG")
            saved_paths.append(img_path)

        return saved_paths
    except Exception as e:
        print(f"  ⚠️  Failed to extract images from {pdf_path}: {e}")
        return []


def extract_vehicle_from_filename(filename: str) -> Optional[str]:
    """
    Extract vehicle number from the standardized filename format.
    
    Format: TRP_FMS_REIMBURSEMENT_{YYYY-MM}_{ID}_{CODE}_{VEHICLE}_...
    Example: TRP_FMS_REIMBURSEMENT_2025-08_219_APAMCT222500063_DL01MA6238_Toll...
    
    Returns normalized vehicle number or None.
    """
    import re

    basename = os.path.basename(filename)
    # Look for Indian vehicle registration pattern in filename
    # Pattern: 2 letters + 2 digits + optional letters + digits
    matches = re.findall(r'[_]([A-Z]{2}\d{2}[A-Z]{0,3}\d{1,5})[_]', basename)
    if matches:
        # Return the last match (vehicle number comes after the internal code)
        return matches[-1]

    # Try less strict pattern
    matches = re.findall(r'[_]([A-Z]{2}\d{1,2}[A-Z]{1,3}\d{1,5})[_]', basename)
    if matches:
        return matches[-1]

    return None
