"""Shared helpers for the scenario drivers: self-asserting checks, meter reads, output parsers.

Every driver prints only measured numbers and exits non-zero on any violated criterion. The runs'
own tokens.jsonl is the single source for meter numbers (JOBAGENT_RUNS_DIR moves it).
"""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:  # a script run as `python demo/x.py` has demo/, not the repo root, on its path
    sys.path.insert(0, str(REPO))

from jobagent.llm.meter import DEFAULT_METER_PATH  # noqa: E402

JOBS_PATH = REPO / "demo" / "jobs.json"
METER_PATH = DEFAULT_METER_PATH
PY = sys.executable
# the demos run on the made-up test profile, never on the user's ~/.jobagent folder
PROFILE_ARGS = ["--profile", str(REPO / "test_data" / "profile.json")]
MOCK_PORT = 8000


class DemoFailure(AssertionError):
    """An acceptance criterion did not hold — the driver exits non-zero."""


def check(condition: bool, message: str) -> None:
    if not condition:
        raise DemoFailure(message)
    print(f"  OK   {message}")


def load_jobs(path: Path = JOBS_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def meter_rows(path: Path | None = None) -> list[dict[str, Any]]:
    path = path or METER_PATH
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def leg_meter(rows_before: int, path: Path | None = None) -> dict[str, Any]:
    """Meter rows this leg appended (the file is append-only, one leg at a time)."""
    new = meter_rows(path)[rows_before:]
    return {
        "rows": len(new),
        "purposes": dict(Counter(row["purpose"] for row in new)),
        "tokens": sum(row["prompt_tokens"] + row["completion_tokens"] for row in new),
        "cost": sum(row["cost_usd"] for row in new),
    }


def show(label: str, meter: dict[str, Any]) -> None:
    """The visible token counter: one line per leg."""
    purposes = ", ".join(f"{name}={count}" for name, count in sorted(meter["purposes"].items())) or "none"
    print(f"  meter: {meter['rows']} row(s) [{purposes}] · {meter['tokens']} tokens · ${meter['cost']:.6f}  ({label})")


def run_cli(args: list[str], *, echo: bool = False) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run([PY, *args], cwd=REPO, capture_output=True, text=True, check=False)
    if echo:  # the token counter each run prints is part of the demo
        for line in proc.stdout.splitlines():
            if re.search(r"LLM calls|success gate|learn gate|REPLAY DETERMINISM", line):
                print(f"    | {line}")
    return proc


# ── parsers (unit-tested on sample output) ────────────────────────────

ACTION_LINE = re.compile(r"^  .+: \w+=.* \[(?:playbook|template|matcher|profile|saved|asked)\]$", re.MULTILINE)


def parse_replay(stdout: str) -> dict[str, Any]:
    return {
        "oks": re.findall(r"^  ok: (True|False)$", stdout, re.MULTILINE),
        "determinism": (re.search(r"REPLAY DETERMINISM: (\w+)", stdout) or [None, None])[1],
        "actions": ACTION_LINE.findall(stdout),
        "no_playbook": "no playbook for ats_family" in stdout,
    }


def parse_apply(stdout: str) -> dict[str, Any]:
    replay = re.search(r"replay LLM calls: (\d+), tokens: (\d+), cost \$([\d.]+)", stdout)
    gate = re.search(r"^success gate: ok=(True|False)", stdout, re.MULTILINE)
    learn = re.search(r"^learn gate: ok=(True|False)", stdout, re.MULTILINE)
    required = re.search(r"^required fields: (\d+) of (\d+) filled$", stdout, re.MULTILINE)
    return {
        "required": None if required is None else (int(required.group(1)), int(required.group(2))),
        "learned": learn is not None,
        "learn_ok": None if learn is None else learn.group(1) == "True",
        "replay_calls": None if replay is None else int(replay.group(1)),
        "replay_tokens": None if replay is None else int(replay.group(2)),
        "gate_ok": None if gate is None else gate.group(1) == "True",
        "actions": ACTION_LINE.findall(stdout),
    }


def parse_baseline(stdout: str) -> dict[str, Any]:
    total = re.search(r"Baseline [AB] run \w+: (\d+) LLM calls, (\d+) tokens", stdout)
    gate = re.search(r"^success gate: ok=(True|False)", stdout, re.MULTILINE)
    return {
        "calls": None if total is None else int(total.group(1)),
        "tokens": None if total is None else int(total.group(2)),
        "gate_ok": None if gate is None else gate.group(1) == "True",
    }


def serve_dir(directory: Path):
    """The break surface's localhost static server (broken_page/serve.py): a context manager yielding the base URL."""
    spec = importlib.util.spec_from_file_location("broken_serve", REPO / "broken_page" / "serve.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.serve(directory)


# ── the mock ATS (localhost only) ─────────────────────────────────────


@contextmanager
def mock_ats(port: int = MOCK_PORT):
    import uvicorn

    from mock_ats.app import app

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    else:
        raise DemoFailure(f"the mock ATS did not start on port {port}")
    bound = server.servers[0].sockets[0].getsockname()[1]  # port=0 asks the OS for a free one
    try:
        yield f"http://127.0.0.1:{bound}/"
    finally:
        server.should_exit = True
        thread.join(timeout=5)
