"""Shared helpers for path sanitization, checksums, and formatting."""

import binascii
import os


def sanitize_path(root: str, requested: str) -> str:
    """Resolve requested path against root, preventing directory traversal."""
    if ".." in requested:
        raise ValueError("Path traversal detected")
    joined = os.path.join(root, requested.lstrip("/"))
    real = os.path.realpath(joined)
    real_root = os.path.realpath(root)
    if not real.startswith(real_root):
        raise ValueError("Path traversal detected")
    return real


def crc32_file(path: str) -> int:
    """Compute CRC32 checksum of an entire file."""
    crc = 0
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            crc = binascii.crc32(chunk, crc)
    return crc & 0xFFFFFFFF


def format_size(n: int) -> str:
    """Format byte count as human-readable string."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024
    return f"{n:.1f} TB"
