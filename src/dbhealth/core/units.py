"""Sizes: 1 MB is 1024 * 1024 bytes, as in PostgreSQL."""

MB = 1024 * 1024


def format_size(size_bytes: float) -> str:
    if size_bytes < 1024:
        return f"{size_bytes:.0f} bytes"
    for unit in ("kB", "MB", "GB", "TB"):
        size_bytes /= 1024
        if size_bytes < 1024 or unit == "TB":
            break
    return f"{size_bytes:,.1f} {unit}"
