"""Validation layer — rule text lives only in specs/validation.md; code here implements it."""

from __future__ import annotations


class ValidationError(Exception):
    """A validation rule rejected the input. `rule` is the specs/validation.md rule ID (e.g. "V1")."""

    def __init__(self, rule: str, message: str) -> None:
        super().__init__(f"{rule}: {message}")
        self.rule = rule
        self.message = message
