"""Research Q1 — what does the form-scoped snapshot cost against the full page, in tokens?

For each frozen job (demo/jobs.json) plus the mock form: load the page in the browser (read only, nothing is
filled or clicked), take the snapshot an agent would send to the model, and count its tokens against the full
page HTML. Counting uses tiktoken's encoding for the model the meter prices (no model call, no cost):

    python demo/measure_snapshot.py [--model gpt-4o-mini] [--no-mock]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

import tiktoken  # noqa: E402

DEFAULT_MODEL = "gpt-4o-mini"  # the model Baseline A and B call, so the count matches what the meter bills


def encoder_for(model: str) -> tiktoken.Encoding:
    return tiktoken.encoding_for_model(model)


def count_tokens(text: str, encoding: tiktoken.Encoding) -> int:
    return len(encoding.encode(text, disallowed_special=()))


def compare(page_html: str, snapshot_json: str, encoding: tiktoken.Encoding) -> dict[str, float | int | None]:
    page, snap = count_tokens(page_html, encoding), count_tokens(snapshot_json, encoding)
    return {"page_tokens": page, "snapshot_tokens": snap, "ratio": round(page / snap, 2) if snap else None}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--no-mock", action="store_true", help="skip the mock form")
    args = parser.parse_args(argv)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from driver_common import load_jobs, mock_ats

    from jobagent.baseline.agent_a import _llm_visible_snapshot
    from jobagent.browser.session import BrowserSession

    encoding = encoder_for(args.model)
    print(f"tokenizer: {encoding.name} (for {args.model}) — no model call, no cost")
    rows: list[tuple[str, dict]] = []

    def measure(name: str, url: str) -> None:
        with BrowserSession(expected_domain=urlparse(url).hostname or "") as session:
            session.goto(url)
            snapshot = json.dumps(_llm_visible_snapshot(session.snapshot()))  # what a step decision actually sends
            result = compare(session.page.content(), snapshot, encoding)
        rows.append((name, result))
        print(
            f"{name:<12} snapshot {result['snapshot_tokens']:>6} · page {result['page_tokens']:>7} · ratio {result['ratio']}x"
        )

    for job in load_jobs()["jobs"]:
        measure(job["board"], job["url"])
    if not args.no_mock:
        with mock_ats() as url:
            measure("mock", url)
    snap, page = sum(r["snapshot_tokens"] for _, r in rows), sum(r["page_tokens"] for _, r in rows)
    print(f"TOTAL        snapshot {snap:>6} · page {page:>7} · ratio {round(page / snap, 2) if snap else None}x")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
