"""Persistent file logging and structured JSONL findings log."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")


def setup_logging(log_dir: str | Path = "logs") -> Path:
    """Configure root logger to write to both console and ./logs/trading_assistant.log."""
    log_path = Path(log_dir)
    log_path.mkdir(parents=True, exist_ok=True)
    log_file = log_path / "trading_assistant.log"

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s - %(message)s")

    # Avoid duplicate handlers if setup_logging is called multiple times
    existing_files = {
        getattr(h, "baseFilename", None)
        for h in root.handlers
        if isinstance(h, logging.FileHandler)
    }
    if str(log_file.resolve()) not in existing_files:
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)

    if not any(isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler) for h in root.handlers):
        stream_handler = logging.StreamHandler()
        stream_handler.setFormatter(formatter)
        root.addHandler(stream_handler)

    return log_file


def record_finding(
    event_type: str,
    details: dict[str, Any],
    findings_file: str | Path = "logs/findings.jsonl",
) -> None:
    """Append a timestamped finding/activity event to ./logs/findings.jsonl."""
    path = Path(findings_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp_ist": datetime.now(IST).isoformat(),
        "event": event_type,
        **details,
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def record_latest_quote(
    symbol: str,
    price: float,
    action: str,
    reason: str,
    quotes_file: str | Path = "logs/quotes.json",
) -> None:
    """Persist the latest fetched price and status per symbol atomically."""
    path = Path(quotes_file)
    path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, dict[str, Any]] = {}
    if path.exists():
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if raw:
                loaded = json.loads(raw)
                if isinstance(loaded, dict):
                    data = loaded
        except (json.JSONDecodeError, OSError):
            data = {}

    key = symbol.upper()
    prev_entry = data.get(key, {})
    prev_price = prev_entry.get("price")

    data[key] = {
        "symbol": key,
        "price": round(price, 2),
        "previous_price": prev_price,
        "action": action,
        "reason": reason,
        "updated_at_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
    }

    fd, tmp_path = tempfile.mkstemp(
        dir=str(path.parent),
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)
        raise
