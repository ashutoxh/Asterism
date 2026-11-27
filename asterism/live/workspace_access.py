"""Issue an operator's private browser link for the lifetime of the local server."""

import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


@contextmanager
def announce_workspace(address, token):
    url = f"{address}/#access={token}"
    if sys.stdout.isatty():
        print(f"Private Asterism link: {url}", flush=True)
        yield
        return

    # Supervisors often capture stdout. Keep the credential out of their logs.
    with TemporaryDirectory(prefix="asterism-session-") as directory:
        path = Path(directory) / "private-link.txt"
        path.touch(mode=0o600)
        path.write_text(url + "\n", encoding="utf-8")
        print(f"Open the private Asterism link saved in {path}", flush=True)
        yield
