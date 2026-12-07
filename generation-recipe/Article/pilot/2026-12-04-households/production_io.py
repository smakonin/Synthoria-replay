"""Resolve plain CSV inputs and the matching files from earlier compressed runs."""
from pathlib import Path


def input_csv(path: Path) -> Path:
    compressed = path.with_suffix(path.suffix + ".gz")
    if path.is_file() or not compressed.is_file():
        return path
    return compressed
