"""Page fingerprint → ats_family: the routing gate for playbook reuse.

Same family → the same playbook is routed to the form; per-field matching inside
the playbook means custom questions never block reuse of standard fields
(`docs/plan.md`, "Routing gate"). Known ATS hosts map without a snapshot; unknown
hosts need the snapshot (host + DOM hash) — `ats_family(url)` alone then returns
just the host label.
"""

from __future__ import annotations

import hashlib
from urllib.parse import urlparse

# Greenhouse/Lever are the plan's scope; everything else falls back to host+DOM.
_KNOWN_FAMILIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("greenhouse", ("greenhouse.io",)),
    ("lever", ("lever.co",)),
)


def ats_family(url: str, snapshot: dict | None = None) -> str:
    """Map a page URL (and optionally its snapshot) to a stable ats_family key.

    Known ATS hosts map to their family name; unknown hosts get host + a short
    hash of the DOM signature (tag, type, legend, label) so identical forms stay
    stable and different ones split. An empty hostname (e.g. file:// URLs) falls
    back to the non-empty label "local" — never an empty or colon-only key.
    """
    host = (urlparse(url).hostname or "").lower().removeprefix("www.") or "local"
    for family, suffixes in _KNOWN_FAMILIES:
        if any(host == suffix or host.endswith("." + suffix) for suffix in suffixes):
            return family
    if snapshot is None:
        return host
    signature = "\n".join(
        sorted(
            f"{field.get('tag', '')}:{field.get('type', '')}:{field.get('legend') or ''}:"
            f"{field.get('label') or field.get('name') or field.get('id') or ''}"
            for field in snapshot.get("fields", [])
        )
    )
    digest = hashlib.sha256(f"{host}|{signature}".encode()).hexdigest()[:12]
    return f"{host}:{digest}"
