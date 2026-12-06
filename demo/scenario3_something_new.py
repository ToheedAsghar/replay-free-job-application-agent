"""Scenario 3 — something new: a paraphrased fact is free, a template is labeled, one new question costs 1 call.

docs/plan.md demo 3. A learned form (one field, "Full name") meets a page with three more required
questions. `python -m jobagent.replay` runs twice and:

  - "Do you have the right to work in the US?"  — a paraphrase of a profile fact: answered by the matcher, free
  - "Why do you want to work here?"              — a profile template: rendered by code, labeled [template], free
  - "What is your favorite color?"               — truly new: exactly 1 metered `new-question` call (PAID,
                                                   about $0.0002), saved under V5
  - the re-run                                   — 0 meter rows: the saved answer is reused

The pages are served from a temp folder on localhost; the playbook is built by code, so the learn leg costs nothing.

    python demo/scenario3_something_new.py
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from driver_common import (
    PROFILE_ARGS,
    REPO,
    DemoFailure,
    check,
    leg_meter,
    meter_rows,
    parse_replay,
    run_cli,
    serve_dir,
    show,
)

from jobagent.config import load_profile, profile_fingerprint
from jobagent.recorder import PlaybookBuilder, PlaybookStore

FAMILY = "scenario3-local"
WORK_AUTH = "Do you have the right to work in the US?"
WHY = "Why do you want to work here?"
NEW = "What is your favorite color?"
PAGE = f"""<!doctype html><html><head><title>Job Application for Engineer at Acme</title></head><body><form>
  <label for="full_name">Full name</label><input id="full_name" name="full_name" required>
  <label for="auth">{WORK_AUTH}</label>
  <select id="auth" name="auth" required><option value="">Select</option><option>Yes</option><option>No</option></select>
  <label for="why">{WHY}</label><textarea id="why" name="why" required></textarea>
  <label for="color">{NEW}</label><input id="color" name="color" required>
  <button type="submit">Submit application</button>
</form></body></html>"""


def source_of(actions: list[str], question: str) -> str | None:
    """The [source] label of the action that answered `question`."""
    for line in actions:
        if line.startswith(f"  {question}: "):
            return line.rsplit("[", 1)[1].rstrip("]")
    return None


def main() -> int:
    (REPO / "storage").mkdir(parents=True, exist_ok=True)  # gitignored: absent on a fresh clone
    store = Path(tempfile.mkdtemp(prefix="scenario3-", dir=REPO / "storage"))
    (store / "site").mkdir()
    (store / "site" / "index.html").write_text(PAGE, encoding="utf-8")
    profile = load_profile(Path(PROFILE_ARGS[1]))
    builder = PlaybookBuilder(FAMILY, profile_fingerprint(profile))
    builder.record_success(
        field="Full name",
        action="fill_text",
        value="Jordan Example",
        selector='[id="full_name"]',
        selector_type="css",
        verified=True,
    )
    PlaybookStore(root=store).save(builder.build())
    print(f"store: {store} (playbook {FAMILY!r} knows only 'Full name')")

    with serve_dir(store / "site") as base:
        replay = ["-m", "jobagent.replay", f"{base}/index.html", "--store-root", str(store), "--family", FAMILY]
        replay += ["--role", "Engineer", "--company", "Acme", *PROFILE_ARGS]

        print("\n== 1. REPLAY on the page with three new questions")
        before = len(meter_rows())
        first = run_cli(replay, echo=True)
        meter, parsed = leg_meter(before), parse_replay(first.stdout)
        show("first replay", meter)
        check(parsed["oks"] == ["True", "True"], f"result.ok on both attempts (measured: {parsed['oks']})")
        check(source_of(parsed["actions"], WORK_AUTH) == "matcher", "the paraphrased fact is answered by the matcher")
        check(source_of(parsed["actions"], WHY) == "template", "the template answer is labeled [template]")
        check(meter["rows"] == 1, f"exactly 1 metered call in the whole replay (measured: {meter['rows']})")
        check(meter["purposes"] == {"new-question": 1}, "that call is the truly new question, nothing else")

        print("\n== 2. RE-RUN: the new answer was saved")
        before = len(meter_rows())
        second = run_cli(replay, echo=True)
        meter2, again = leg_meter(before), parse_replay(second.stdout)
        show("re-run", meter2)
        check(meter2["rows"] == 0, "the re-run adds 0 meter rows")
        check(again["oks"] == ["True", "True"], "result.ok on both attempts of the re-run")
        check(again["determinism"] == "IDENTICAL", "REPLAY DETERMINISM: IDENTICAL")
    print("ALL SCENARIO 3 CHECKS PASSED")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except DemoFailure as exc:
        print(f"SCENARIO 3 FAILED: {exc}")
        raise SystemExit(1) from exc
