"""Freeze the job set the three agents are compared on.

Picks N real Greenhouse jobs, one per company, with a fixed seed, from the public boards API
(no key, no model call), and writes them to demo/jobs.json together with the seed, the date and
the board names. The same seed gives the same list while the boards' job lists do not change.
Each pick is checked against `?questions=true` (a job with no questions is not a form worth running)
and its canonical URL must still be on a Greenhouse host after redirects (several companies bounce it to
their own careers site, where the V8 domain check would stop a run).

    python demo/pick_jobs.py [--seed 20261206] [--count 5] [--out demo/jobs.json]
"""

from __future__ import annotations

import argparse
import datetime
import json
import random
from pathlib import Path
from typing import Any

import httpx

API = "https://boards-api.greenhouse.io/v1/boards"
CANONICAL = "https://job-boards.greenhouse.io"
DEFAULT_SEED = 20261206
DEFAULT_COUNT = 5
OUT = Path(__file__).resolve().parent / "jobs.json"
# the mock ATS the drivers start themselves (localhost only; --mock is never allowed elsewhere)
MOCK = {"url": "http://127.0.0.1:8000/", "start": "uvicorn mock_ats.app:app --host 127.0.0.1 --port 8000"}
# Candidate boards: public Greenhouse boards of well-known companies. Boards that have moved or
# have no open jobs are skipped at pick time, so this list only needs to be long enough.
BOARDS = [
    "affirm",
    "airbnb",
    "asana",
    "cloudflare",
    "coinbase",
    "databricks",
    "discord",
    "dropbox",
    "duolingo",
    "figma",
    "gitlab",
    "instacart",
    "lyft",
    "mongodb",
    "okta",
    "pinterest",
    "reddit",
    "robinhood",
    "stripe",
    "twilio",
]


def _get(client: httpx.Client, url: str) -> dict[str, Any] | None:
    response = client.get(url, timeout=20.0)
    if response.status_code != 200:
        return None  # a board that moved or closed: skipped, not an error
    return response.json()


def _stays_on_greenhouse(client: httpx.Client, url: str) -> bool:
    """The page loads and, after redirects, is still on a Greenhouse host (else V8's domain check stops a run)."""
    try:
        response = client.get(url, timeout=20.0, follow_redirects=True)
    except httpx.HTTPError:
        return False
    host = (response.url.host or "").lower()
    return response.status_code == 200 and (host == "greenhouse.io" or host.endswith(".greenhouse.io"))


def pick_jobs(
    client: httpx.Client,
    *,
    boards: list[str] = BOARDS,
    seed: int = DEFAULT_SEED,
    count: int = DEFAULT_COUNT,
    today: str | None = None,
) -> dict[str, Any]:
    """One job per board, `count` boards, in a seeded order; raises if fewer than `count` are usable."""
    rng = random.Random(seed)
    order = sorted(boards)
    rng.shuffle(order)
    jobs: list[dict[str, Any]] = []
    for board in order:
        if len(jobs) == count:
            break
        listing = _get(client, f"{API}/{board}/jobs")
        candidates = sorted((listing or {}).get("jobs", []), key=lambda job: job["id"])
        if not candidates:
            continue
        job = rng.choice(candidates)
        detail = _get(client, f"{API}/{board}/jobs/{job['id']}?questions=true")
        if not detail or not detail.get("questions"):
            continue
        if not _stays_on_greenhouse(client, f"{CANONICAL}/{board}/jobs/{job['id']}"):
            continue  # company-hosted careers pages (airbnb, okta, stripe, ...) are not Greenhouse forms
        jobs.append(
            {
                "board": board,
                "id": job["id"],
                "title": str(detail.get("title") or job.get("title") or ""),
                "url": f"{CANONICAL}/{board}/jobs/{job['id']}",  # the canonical form the domain check accepts
                "questions": len(detail["questions"]),
            }
        )
    if len(jobs) < count:
        raise RuntimeError(f"only {len(jobs)} of {count} boards had a usable job — extend BOARDS")
    jobs.sort(key=lambda job: job["board"])
    return {
        "seed": seed,
        "date": today or datetime.date.today().isoformat(),
        "source": "boards-api.greenhouse.io (public, no key)",
        "boards": [job["board"] for job in jobs],
        "jobs": jobs,
        "mock": MOCK,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Freeze the demo job set")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args(argv)
    with httpx.Client() as client:
        data = pick_jobs(client, seed=args.seed, count=args.count)
    args.out.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    for job in data["jobs"]:
        print(f"{job['board']:<12} {job['id']}  {job['title']}  ({job['questions']} questions)")
    print(f"wrote {args.out} (seed {data['seed']}, {data['date']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
