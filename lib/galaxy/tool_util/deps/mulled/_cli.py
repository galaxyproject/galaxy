"""CLI helpers for mulled command-line tools."""

from __future__ import annotations

import argparse
from typing import Any


def arg_parser(argv: list[str] | None, globals: dict[str, Any]) -> argparse.ArgumentParser:
    """Build an argparser for this CLI tool."""
    doc: str = globals["__doc__"]
    description, epilog = doc.split("\n", 1)
    parser = argparse.ArgumentParser(
        description=description,
        epilog=epilog,
        formatter_class=argparse.RawTextHelpFormatter,
    )
    return parser


__all__ = ("arg_parser",)
