"""Write the seed playbook for the Docker smoke run — no API call, no cost.

Learns the mock ATS form once with a scripted stand-in for the model (the same script the
`apply` tests use), then copies the saved playbook to docker/seed/playbooks/. Run it again
whenever test_data/profile.json or the mock form changes: `PYTHONPATH=. python docker/make_seed.py`.
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import uvicorn

from jobagent import apply, config
from jobagent.llm.client import LLMClient
from jobagent.llm.meter import Meter
from mock_ats.app import app

SEED_DIR = Path(__file__).resolve().parent / "seed" / "playbooks"
PRICING = {"gpt-4o-mini": {"input_per_1m": 0.15, "output_per_1m": 0.60}}
FILLS = [
    ("fill_text", "Full name", "Jordan Example"),
    ("fill_text", "Email", "jordan.example@example.com"),
    ("fill_text", "Phone", "(555) 123-4567"),
    ("fill_text", "City", "Springfield"),
    ("upload_file", "Resume", str(config.TEST_PROFILE_PATH.parent / "resume.pdf")),
    ("check", "Are you authorized to work in the United States?", "Yes"),
    ("fill_text", "Why do you want to work here?", "Because."),
]


def script() -> list[str]:
    steps = [json.dumps({"action": a, "field": f, "value": v}) for a, f, v in FILLS]
    return [*steps, json.dumps({"action": "click", "field": "Submit application"})]


def main() -> None:
    # single-shot script: it patches `apply` at module level and exits, so do not import it
    replies = script()

    def create(**_kwargs):
        return MagicMock(
            usage=MagicMock(prompt_tokens=0, completion_tokens=0),
            choices=[MagicMock(message=MagicMock(content=replies.pop(0)))],
        )

    def client(meter: Meter | None = None, *, run_id: str = "") -> LLMClient:
        sdk = MagicMock()
        sdk.chat.completions.create.side_effect = create
        return LLMClient(meter=meter, run_id=run_id, sdk=sdk)

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        apply.LLMClient = client
        apply.Meter = lambda: Meter(path=tmp_path / "tokens.jsonl", pricing=PRICING)
        code = apply.main(
            [
                url,
                "--store-root",
                str(tmp_path),
                "--profile",
                str(config.TEST_PROFILE_PATH),
                "--mock",
                "--company",
                "Globex",
            ]
        )
        server.should_exit = True
        if code != 0:
            raise SystemExit(f"learn failed (exit {code}); no seed written")
        SEED_DIR.mkdir(parents=True, exist_ok=True)
        for old in SEED_DIR.glob("*.json"):
            old.unlink()
        for playbook in (tmp_path / "playbooks").glob("*.json"):
            # no machine-specific path in a committed file; replay always uploads the profile's own resume
            text = playbook.read_text(encoding="utf-8").replace(str(config.REPO_ROOT) + "/", "")
            (SEED_DIR / playbook.name).write_text(text, encoding="utf-8")
            print(f"seed written: {SEED_DIR / playbook.name}")


if __name__ == "__main__":
    main()
