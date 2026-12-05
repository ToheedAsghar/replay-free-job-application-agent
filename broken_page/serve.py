"""Local serve helper for the break surface — ephemeral port, clean start/stop.

Used by the Task 13 tests and the Task 14 demo: serves a directory (default
``broken_page/``) on 127.0.0.1 with a OS-assigned port (never hardcoded), and
shuts the server down deterministically when the context manager exits.
"""

from __future__ import annotations

import threading
from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class _QuietHandler(SimpleHTTPRequestHandler):
    """Static handler without per-request stderr logging (the callers print their own)."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 — stdlib signature
        pass


@contextmanager
def serve(directory: Path | str, *, host: str = "127.0.0.1") -> Iterator[str]:
    """Serve `directory` on an ephemeral port; yield the base URL; stop on exit.

    Port 0 asks the OS for a free port — nothing is hardcoded, so tests can run
    in parallel and repeated runs never collide on a stale listener.
    """
    handler = partial(_QuietHandler, directory=str(directory))
    server = ThreadingHTTPServer((host, 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Serve the break surface on an ephemeral local port")
    parser.add_argument("--dir", type=Path, default=Path(__file__).resolve().parent, help="directory to serve")
    args = parser.parse_args()
    with serve(args.dir) as base_url:
        print(f"serving {args.dir} at {base_url} — Ctrl-C to stop")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            print("\nstopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
