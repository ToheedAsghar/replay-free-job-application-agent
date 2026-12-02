"""Gitignored store for playbooks and saved answers — V5 enforced at the door.

specs/validation.md V5: only validated content is written. The AI-answer path
validates with V1 *before* any filesystem touch; a failed answer leaves the
store byte-for-byte unchanged (storage-diff test in tests/test_recorder.py).
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Sequence

from jobagent.config import REPO_ROOT
from jobagent.recorder.builder import Playbook, SelectorStrategy, Step
from jobagent.validation.ai_output import validate_ai_output

DEFAULT_ROOT = REPO_ROOT / "storage"


def _playbook_from_dict(data: dict[str, Any]) -> Playbook:
    steps = [
        Step(
            field=step["field"],
            action=step["action"],
            value=step["value"],
            strategies=[SelectorStrategy(**strategy) for strategy in step["strategies"]],
        )
        for step in data["steps"]
    ]
    return Playbook(ats_family=data["ats_family"], steps=steps)


class PlaybookStore:
    """Loads/saves playbooks per ats_family and validated answers under memory/."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else DEFAULT_ROOT

    @property
    def playbooks_dir(self) -> Path:
        return self.root / "playbooks"

    @property
    def memory_dir(self) -> Path:
        return self.root / "memory"

    def save(self, playbook: Playbook) -> Path:
        path = self.playbooks_dir / f"{playbook.ats_family}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(playbook), indent=2) + "\n", encoding="utf-8")
        return path

    def load(self, ats_family: str) -> Playbook | None:
        path = self.playbooks_dir / f"{ats_family}.json"
        if not path.exists():
            return None
        return _playbook_from_dict(json.loads(path.read_text(encoding="utf-8")))

    def save_answer(
        self,
        *,
        question: str,
        raw: str,
        fields: Sequence[str],
        options: dict[str, Sequence[str]] | None = None,
    ) -> Path:
        """V5: run V1 first — an invalid answer raises before the store is touched."""
        action = validate_ai_output(raw, fields=list(fields), options=options)
        answer = str(action.get("value", ""))
        path = self.memory_dir / "answers.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        answers: dict[str, str] = {}
        if path.exists():
            answers = json.loads(path.read_text(encoding="utf-8"))
        answers[question] = answer
        path.write_text(json.dumps(answers, indent=2) + "\n", encoding="utf-8")
        return path

    def load_answers(self) -> dict[str, str]:
        path = self.memory_dir / "answers.json"
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))
