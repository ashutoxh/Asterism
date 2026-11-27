"""Supervise short-lived document parsers handling untrusted source bytes."""

import ctypes
from functools import lru_cache
import struct
import subprocess
import sys
from time import monotonic


class ParserLimit(ValueError):
    """The parser exceeded a resource limit."""


class MonitorUnavailable(ValueError):
    """The required resource limits could not be enforced."""


@lru_cache(maxsize=1)
def _libproc():
    lib = ctypes.CDLL("/usr/lib/libproc.dylib")
    lib.proc_pidinfo.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    lib.proc_pidinfo.restype = ctypes.c_int
    return lib


def _resident_bytes(pid: int) -> int:
    # Darwin does not enforce RLIMIT_AS. proc_taskinfo reports the child's RSS
    # without launching a monitoring process or reading unrelated process data.
    info = ctypes.create_string_buffer(96)
    if _libproc().proc_pidinfo(pid, 4, 0, info, len(info)) != len(info):
        raise MonitorUnavailable("Cannot monitor document parser memory")
    return struct.unpack_from("=Q", info, 8)[0]


def wait_for_parser(proc, *, deadline: float, memory_bytes: int) -> None:
    try:
        while proc.poll() is None:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ParserLimit("Document parsing exceeded its time limit")
            try:
                proc.wait(timeout=min(remaining, 0.025))
                break
            except subprocess.TimeoutExpired:
                pass
            if sys.platform == "darwin":
                try:
                    resident = _resident_bytes(proc.pid)
                except MonitorUnavailable:
                    # A Darwin process can lose its task info just before waitpid
                    # observes its exit. Only accept this if it actually exits.
                    try:
                        proc.wait(timeout=min(remaining, 0.025))
                    except subprocess.TimeoutExpired:
                        raise MonitorUnavailable(
                            "Cannot monitor document parser memory"
                        ) from None
                    break
                if resident > memory_bytes:
                    raise ParserLimit("Document parsing exceeded its memory limit")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
