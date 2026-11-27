"""macOS sandbox and HTTPS tunnels for Claude Code's native sign-in and search."""

import json
import os
import select
import socket
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import ip_address
from pathlib import Path
from threading import Thread
from time import monotonic

from .capture import CaptureGap, _dns_records, _is_public

CLAUDE_HOSTS = frozenset(("api.anthropic.com", "claude.ai", "platform.claude.com"))
SANDBOX = "/usr/bin/sandbox-exec"


def hook_python() -> Path:
    """Use the real interpreter, since the /usr/bin shim invokes xcrun."""
    return Path("/Library/Developer/CommandLineTools/usr/bin/python3").resolve(
        strict=True
    )


def _literals(values):
    return " ".join(f"(literal {json.dumps(str(value))})" for value in values)


def claude_invocation(executable, *, search=False, port=None):
    workspace = Path.cwd().resolve()
    profile = Path(os.environ["CLAUDE_CONFIG_DIR"]).resolve(strict=True)
    if profile.name != ".claude":
        raise ValueError("Use the native default Claude Code profile for macOS sign-in")
    home = profile.parent
    executable = Path(executable).resolve(strict=True)
    executables = [executable, "/usr/bin/security", "/bin/sh"]
    runtime = [
        "/dev/null",
        "/dev/random",
        "/dev/urandom",
        "/dev/tty",
        "/private/etc/ssl/cert.pem",
        "/private/etc/ssl/openssl.cnf",
        home / ".CFUserTextEncoding",
        home / ".claude.json",
    ]
    if search:
        interpreter = hook_python()
        framework_executable = (
            interpreter.parents[1] / "Resources/Python.app/Contents/MacOS/Python"
        )
        executables.extend((interpreter, framework_executable, "/bin/bash"))
    literals = _literals((*executables, *runtime, *workspace.parents))
    executable_paths = _literals(executables)
    login_database = json.dumps(str(home / "Library/Keychains/login.keychain-db"))
    auth_state = _literals(
        [
            *(
                profile / name
                for name in (
                    ".oauth_refresh.lock",
                    ".oauth_refresh.lock.owner",
                    ".storage-write.lock",
                    ".storage-write.lock.owner",
                    ".credentials.json",
                )
            ),
            home / ".claude.lock",
        ]
    )
    auth_temporary = " ".join(
        f"(prefix {json.dumps(str(profile / name))})"
        for name in (
            ".oauth_refresh.lock.owner.tmp.",
            ".storage-write.lock.owner.tmp.",
            ".credentials.json.tmp.",
        )
    )
    work = json.dumps(str(workspace))
    rules = [
        "(version 1)",
        "(deny default)",
        '(import "system.sb")',
        f"(allow process-exec {executable_paths})",
        "(allow process-fork)",
        "(allow signal (target same-sandbox))",
        "(allow process-info* (target same-sandbox))",
        "(allow sysctl-read system-info file-read-metadata)",
        f'(allow file-read-data {literals} (subpath "/private/var/db/mds"))',
        f"(allow file-map-executable {executable_paths})",
        # Only the Apple credential helper needs the encrypted login database.
        f"(allow file-read-data (require-all (literal {login_database}) "
        "(process-attribute is-platform-binary)))",
        '(allow file-write-data (literal "/dev/null"))',
        f"(allow file-read* file-write* (subpath {work}))",
        f"(allow file-read* file-write* {auth_state} {auth_temporary})",
        '(allow ipc-posix-shm-read* ipc-posix-shm-write* (ipc-posix-name "com.apple.AppleDatabaseChanged"))',
        '(allow mach-lookup (global-name "com.apple.SecurityServer") '
        '(global-name "com.apple.securityd.xpc") (global-name "com.apple.securityd.general") '
        '(global-name "com.apple.TrustEvaluationAgent") (global-name "com.apple.trustd.agent") '
        '(global-name "com.apple.trustd") (global-name "com.apple.logd"))',
    ]
    if search:
        rules.append(
            '(allow file-read* file-map-executable (subpath "/Library/Developer/CommandLineTools"))'
        )

    env = {
        key: value
        for key, value in os.environ.items()
        if key
        not in (
            "PYTHONPATH",
            "ASTERISM_CODEX_ISOLATOR",
            "CLAUDE_CONFIG_DIR",
            "CODEX_HOME",
        )
    }
    env.update(
        CLAUDE_CODE_TMPDIR=str(workspace),
        HOME=str(home),
        USER=home.name,
        LOGNAME=home.name,
        SHELL="/bin/sh",
        DISABLE_AUTOUPDATER="1",
    )
    if port is not None:
        rules.append(f'(allow network-outbound (remote tcp "localhost:{port}"))')
        for key in ("HTTPS_PROXY", "HTTP_PROXY"):
            env[key] = f"http://127.0.0.1:{port}"
        env["NO_PROXY"] = ""
    return [SANDBOX, "-p", "\n".join(rules), str(executable)], env


def _connect(hostname):
    addresses = _dns_records(hostname, 443, monotonic() + 5)
    if not addresses or any(
        not _is_public(ip_address(item[4][0])) for item in addresses
    ):
        raise OSError("Nonpublic provider address")
    for family, kind, protocol, _, destination in addresses:
        wire = socket.socket(family, kind, protocol)
        try:
            wire.settimeout(5)
            wire.connect(destination)
            return wire
        except OSError:
            wire.close()
    raise OSError("Provider unavailable")


class _ProviderTunnel(BaseHTTPRequestHandler):
    # TLS is negotiated only by the vendor binary and vendor endpoint.
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_message(self, *_):
        pass

    def do_CONNECT(self):
        hostname, _, port = self.path.partition(":")
        if hostname not in CLAUDE_HOSTS or port != "443":
            self.send_error(403)
            return
        try:
            wire = _connect(hostname)
        except (CaptureGap, OSError, ValueError):
            self.send_error(502)
            return
        with wire:
            self.send_response_only(200, "Connection established")
            self.end_headers()
            try:
                while True:
                    readers, _, _ = select.select((self.connection, wire), (), (), 90)
                    if not readers:
                        return
                    for peer in readers:
                        block = peer.recv(65_536)
                        if not block:
                            return
                        other = wire if peer is self.connection else self.connection
                        other.sendall(block)
            except OSError:
                return


@contextmanager
def claude_proxy():
    with ThreadingHTTPServer(("127.0.0.1", 0), _ProviderTunnel) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server.server_port
        finally:
            server.shutdown()
            thread.join()
