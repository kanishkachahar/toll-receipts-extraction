"""Processing manifest for tracking file processing state across runs."""

import json
import os
from datetime import datetime
from typing import Optional

from models.transaction import ProcessingManifestEntry
from utils.file_utils import compute_file_hash


class ProcessingManifest:
    """
    Tracks which files have been processed, enabling rerunnable pipeline.
    
    On each run:
    - New files (hash not in manifest) → process
    - Changed files (path exists but hash differs) → reprocess
    - Unchanged files (hash matches) → skip
    """

    def __init__(self, manifest_path: str):
        self.manifest_path = manifest_path
        self.entries: dict[str, ProcessingManifestEntry] = {}  # keyed by file_hash
        self._load()

    def _load(self):
        """Load existing manifest from disk."""
        if os.path.exists(self.manifest_path):
            try:
                with open(self.manifest_path, "r") as f:
                    data = json.load(f)
                for entry_dict in data.get("entries", []):
                    entry = ProcessingManifestEntry.from_dict(entry_dict)
                    self.entries[entry.file_hash] = entry
            except (json.JSONDecodeError, KeyError) as e:
                print(f"  ⚠️  Warning: Could not load manifest: {e}. Starting fresh.")
                self.entries = {}

    def save(self):
        """Save manifest to disk."""
        os.makedirs(os.path.dirname(self.manifest_path), exist_ok=True)
        data = {
            "last_run": datetime.now().isoformat(),
            "total_files": len(self.entries),
            "entries": [e.to_dict() for e in self.entries.values()],
        }
        with open(self.manifest_path, "w") as f:
            json.dump(data, f, indent=2)

    def is_processed(self, file_path: str) -> bool:
        """Check if a file has already been successfully processed (by content hash)."""
        file_hash = compute_file_hash(file_path)
        entry = self.entries.get(file_hash)
        return entry is not None and entry.status == "success"

    def filter_unprocessed(self, file_paths: list[str]) -> list[str]:
        """Return only files that haven't been successfully processed."""
        unprocessed = []
        for fp in file_paths:
            if not self.is_processed(fp):
                unprocessed.append(fp)
        return unprocessed

    def mark_processed(
        self,
        file_path: str,
        records_extracted: int,
        status: str = "success",
        error_message: Optional[str] = None,
    ):
        """Mark a file as processed in the manifest."""
        file_hash = compute_file_hash(file_path)
        self.entries[file_hash] = ProcessingManifestEntry(
            file_path=file_path,
            file_hash=file_hash,
            status=status,
            records_extracted=records_extracted,
            processed_at=datetime.now().isoformat(),
            error_message=error_message,
        )

    def get_stats(self) -> dict:
        """Get summary statistics."""
        statuses = {}
        for entry in self.entries.values():
            statuses[entry.status] = statuses.get(entry.status, 0) + 1
        return {
            "total_files": len(self.entries),
            "by_status": statuses,
            "total_records": sum(e.records_extracted for e in self.entries.values()),
        }
