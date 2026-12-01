from __future__ import annotations

from pathlib import Path

import pytest

from procura.llm import Usage

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "project_alpha"


class FakeLLM:
    """Returns canned model outputs keyed by task name; records calls like the real one."""

    def __init__(self, responses: dict[str, dict]):
        self.responses = responses
        self.usage = Usage(model="fake")

    def parse(self, *, system, user, schema, task):
        self.usage.calls += 1
        self.usage.log.append({"task": task})
        key = next(k for k in self.responses if task.startswith(k))
        return schema.model_validate(self.responses[key])


@pytest.fixture
def data_dir() -> Path:
    return DATA


@pytest.fixture(autouse=True)
def _log_to_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("PROCURA_LOG_DIR", str(tmp_path / "runs"))
