"""Single-file transport for backups whose artifacts exceed the inline JSON limit."""

from contextlib import contextmanager
from hashlib import sha256
import os
from pathlib import Path
import tempfile

from .store import DomainError

# Framing: magic, 4-byte big-endian JSON header length, UTF-8 header, then
# raw blobs with the sizes in header["artifacts"], in sorted digest order.
MAGIC = b"Asterism private bundle\x00\x01\n"


@contextmanager
def atomic_output(path: Path):
    fd, temporary = tempfile.mkstemp(prefix=".asterism-bundle-", dir=path.parent)
    staged = Path(temporary)
    try:
        with os.fdopen(fd, "wb") as handle:
            yield handle
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(staged, path)
        except FileExistsError as error:
            raise DomainError("Bundle destination already exists.") from error
    finally:
        staged.unlink(missing_ok=True)


class PackedArtifacts:
    def __init__(self, handle, sizes, limits):
        self.handle = handle
        self.entries = {}
        offset = handle.tell()
        if not isinstance(sizes, dict) or sizes.keys() != limits.keys():
            raise DomainError("Bundle artifacts do not match the manifest.")
        for digest in sorted(sizes):
            size = sizes[digest]
            if type(size) is not int or not 0 <= size <= limits[digest]:
                raise DomainError("Bundle artifact exceeds its size limit.")
            self.entries[digest] = (offset, size)
            offset += size
        if handle.seek(0, os.SEEK_END) != offset:
            raise DomainError("Bundle length does not match its artifact manifest.")

    def read(self, digest):
        offset, size = self.entries[digest]
        self.handle.seek(offset)
        content = self.handle.read(size)
        if len(content) != size or sha256(content).hexdigest() != digest:
            raise DomainError("Bundle artifact checksum mismatch.")
        return content
