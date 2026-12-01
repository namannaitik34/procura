"""Append-only run log: every specialist call and every LLM call, one JSON line each.

Written to $PROCURA_LOG_DIR (default ./runs/). A project manager or Amber can
replay exactly what was asked, which model answered, what it cost and what came back.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def log_dir() -> Path:
    d = Path(os.getenv("PROCURA_LOG_DIR", "runs"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def record(specialist: str, inputs: dict[str, Any], envelope: dict[str, Any], llm_calls: list[dict]) -> str:
    run_id = f"{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
    entry = {
        "run_id": run_id,
        "at": datetime.now(timezone.utc).isoformat(),
        "specialist": specialist,
        "inputs": inputs,
        "llm_calls": llm_calls,
        "confidence": envelope.get("confidence"),
        "needs_human": envelope.get("needs_human"),
        "meta": envelope.get("meta"),
    }
    with open(log_dir() / "actions.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
    with open(log_dir() / f"{run_id}.json", "w", encoding="utf-8") as f:
        json.dump(envelope, f, indent=2)
    return run_id
