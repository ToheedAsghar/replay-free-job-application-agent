"""Gitignored store for playbooks and saved answers — V5 enforced at the door.

specs/validation.md V5: only validated content is written. The AI-answer path
validates with V1 *and* requires a non-empty value before any filesystem touch;
playbook saves refuse steps with no verified strategy. A failed write leaves the
store byte-for-byte unchanged (storage-diff tests in tests/test_recorder.py).
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

from jobagent.config import REPO_ROOT
from jobagent.recorder.builder import Playbook, SelectorStrategy, Step
from jobagent.validation import ValidationError
from jobagent.validation.ai_output import validate_ai_output

DEFAULT_ROOT = REPO_ROOT / "storage"

# ats_family becomes a filename: letters/digits plus . _ : - only (no separators, no "..")
_SAFE_FAMILY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


def _playbook_from_dict(data: dict[str, Any]) -> Playbook:
    steps = [
        Step(
            field=step["field"],
            action=step["action"],
            value=step["value"],
            strategies=[SelectorStrategy(**strategy) for strategy in step["strategies"]],
            aliases=[str(alias) for alias in step.get("aliases", [])],
        )
        for step in data["steps"]
    ]
    return Playbook(ats_family=data["ats_family"], steps=steps, profile_id=data.get("profile_id", ""))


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

    def playbook_path(self, ats_family: str) -> Path:
        """Resolve a family filename that cannot escape playbooks_dir (cf. V1's upload check)."""
        if not _SAFE_FAMILY.match(ats_family or ""):
            raise ValueError(f"invalid ats_family {ats_family!r}: expected a plain name without path separators")
        # ":" is not a legal filename character on Windows (host:hash families), so the file name uses "_"
        path = (self.playbooks_dir / f"{ats_family.replace(':', '_')}.json").resolve()
        if not path.is_relative_to(self.playbooks_dir.resolve()):
            raise ValueError(f"invalid ats_family {ats_family!r}: escapes the playbooks directory")
        return path

    def save(self, playbook: Playbook) -> Path:
        for step in playbook.steps:
            if not step.strategies or all(strategy.successes < 1 for strategy in step.strategies):
                raise ValidationError("V5", f"refusing to persist unvalidated playbook step {step.field!r}")
        path = self.playbook_path(playbook.ats_family)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(playbook), indent=2) + "\n", encoding="utf-8")
        return path

    def load(self, ats_family: str) -> Playbook | None:
        path = self.playbook_path(ats_family)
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
        profile_id: str = "",
    ) -> Path:
        """V5: run V1 first, then require a real value — nothing invalid is ever written."""
        action = validate_ai_output(raw, fields=list(fields), options=options)
        answer = action.get("value")
        if not isinstance(answer, str) or not answer.strip():
            raise ValidationError(
                "V5", f"refusing to persist answer for {question!r}: action {action.get('action')!r} carries no value"
            )
        path = self._answers_path(profile_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        answers: dict[str, str] = {}
        if path.exists():
            answers = json.loads(path.read_text(encoding="utf-8"))
        answers[question] = answer
        path.write_text(json.dumps(answers, indent=2) + "\n", encoding="utf-8")
        return path

    def _answers_path(self, profile_id: str) -> Path:
        """One answers file per profile: an answer given for one person is never another's."""
        return self.memory_dir / (f"answers-{profile_id[:16]}.json" if profile_id else "answers.json")

    def load_answers(self, profile_id: str = "") -> dict[str, str]:
        path = self._answers_path(profile_id)
        if not path.exists():
            return {}
        return json.loads(path.read_text(encoding="utf-8"))
