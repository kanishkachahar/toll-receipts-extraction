"""Base parser interface and parser registry."""

from abc import ABC, abstractmethod
from typing import Optional

from models.transaction import TollTransaction


class BaseParser(ABC):
    """Abstract base class for all toll data parsers."""

    @abstractmethod
    def parse(self, file_path: str) -> list[TollTransaction]:
        """
        Extract toll transactions from a file.
        
        Args:
            file_path: Path to the input file
            
        Returns:
            List of TollTransaction records extracted from the file
        """
        pass

    @property
    @abstractmethod
    def format_name(self) -> str:
        """Human-readable name for this parser's format."""
        pass


# Parser registry
_PARSERS: dict[str, BaseParser] = {}


def register_parser(format_key: str, parser: BaseParser):
    """Register a parser for a given format key."""
    _PARSERS[format_key] = parser


def get_parser(format_key: str) -> Optional[BaseParser]:
    """Get the parser for a given format key."""
    return _PARSERS.get(format_key)


def init_parsers():
    """Initialize and register all parsers."""
    from parsers.fastag_format_a import FastagFormatAParser
    from parsers.fastag_format_b import FastagFormatBParser
    from parsers.fastag_format_c import FastagFormatCParser
    from parsers.fastag_format_d import FastagFormatDParser

    register_parser("fastag_a", FastagFormatAParser())
    register_parser("fastag_b", FastagFormatBParser())
    register_parser("fastag_b_variant", FastagFormatBParser())  # Same parser handles both
    register_parser("fastag_c", FastagFormatCParser())
    register_parser("fastag_d", FastagFormatDParser())
