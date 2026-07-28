"""Data models for toll transaction records and processing state."""

from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import Optional


@dataclass
class TollTransaction:
    """Single toll crossing record extracted from any source."""

    toll_plaza_name: str
    toll_plaza_code: Optional[str] = None
    toll_plaza_code_source: Optional[str] = None  # "direct" | "mapped_from_fastag" | None
    vehicle_number: str = ""  # Normalized format
    vehicle_number_raw: str = ""  # As-extracted (for audit)
    vehicle_type: Optional[str] = None  # From mapping CSV (e.g., "Truck 17Ft")
    normalized_category: Optional[str] = None  # One of 6 categories
    actual_vehicle_category: Optional[str] = None  # From FASTag PDF header (e.g., "VC04(Car/Jeep/VAN)")
    amount: float = 0.0
    direction: Optional[str] = None  # "single" | "return" (set in post-processing)
    date: Optional[datetime] = None
    source: str = ""  # "fastag" | "physical_slip" | "monthly_pass"
    source_file: str = ""  # Original filename
    confidence: str = "high"  # "high" | "medium" | "low"
    needs_review: bool = False
    review_reason: Optional[str] = None

    def to_dict(self) -> dict:
        """Convert to dictionary for CSV export."""
        d = asdict(self)
        if d["date"] is not None:
            d["date"] = d["date"].isoformat()
        return d


@dataclass
class ProcessingManifestEntry:
    """Tracks processing state per input file."""

    file_path: str
    file_hash: str  # MD5 of file content
    status: str = "pending"  # "success" | "failed" | "skipped" | "pending_review"
    records_extracted: int = 0
    processed_at: Optional[str] = None  # ISO timestamp
    error_message: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "ProcessingManifestEntry":
        return cls(**d)
