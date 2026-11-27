"""Run the installed provider CLI as a child of a named macOS Codex sandbox."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

from .cli_macos import claude_invocation, claude_proxy, hook_python

PROVIDERS = ("codex-cli", "claude-cli")
CODEX_HOSTS = ("chatgpt.com", "auth.openai.com", "api.openai.com")
MACOS_CA_CERTIFICATES = "/private/etc/ssl/cert.pem"
PROFILE = "asterism-cli"
PROTOCOL = "--asterism-isolation-v1"


def _map(entries):
    return (
        "{"
        + ",".join(
            f"{json.dumps(str(path))}={json.dumps(mode)}" for path, mode in entries
        )
        + "}"
    )


def _invocation(provider, executable, *, network):
    workspace = Path.cwd().resolve()
    outer_home = workspace / "isolation"
    outer_home.mkdir(mode=0o700, exist_ok=True)
    outer = os.environ.pop("ASTERISM_CODEX_ISOLATOR", "")
    if not outer or not Path(outer).is_absolute():
        raise ValueError("The installed Codex macOS sandbox is unavailable")

    executable = Path(executable).resolve(strict=True)
    permissions = [
        (":minimal", "read"),
        ("/private/tmp", "deny"),
        ("/private/var/tmp", "deny"),
        ("/private/var/folders", "deny"),
        (workspace, "write"),
        (executable, "read"),
        (Path("/Library/Developer/CommandLineTools"), "read"),
    ]
    env_args = []
    if provider == "codex-cli":
        profile = Path(os.environ["CODEX_HOME"]).resolve(strict=True)
        credentials = profile / "auth.json"
        if not credentials.is_file() or credentials.is_symlink():
            raise ValueError(
                "The installed Codex login requires a native file-backed profile"
            )
        permissions.append((credentials, "write"))
        clean_profile = workspace / "codex-profile"
        clean_profile.mkdir(mode=0o700, exist_ok=True)
        link = clean_profile / "auth.json"
        if not link.is_symlink():
            link.symlink_to(credentials)
        env_args.append(f"CODEX_HOME={clean_profile}")
        if network:
            # The child cannot query the host Keychain for TLS trust roots.
            permissions.append((MACOS_CA_CERTIFICATES, "read"))
            env_args.extend(
                f"{key}={MACOS_CA_CERTIFICATES}"
                for key in ("CODEX_CA_CERTIFICATE", "SSL_CERT_FILE")
            )

    root = f"permissions.{PROFILE}"
    args = [
        outer,
        "sandbox",
        "-C",
        str(workspace),
        "--permission-profile",
        PROFILE,
        "-c",
        f"{root}.filesystem={_map(permissions)}",
    ]
    if network:
        settings = {
            "features.network_proxy": "true",
            f"{root}.network.enabled": "true",
            # Native sign-in and Responses need POST and end-to-end TLS.
            # The domain allowlist still gates every proxy destination.
            f"{root}.network.mode": '"full"',
            f"{root}.network.proxy_url": '"http://127.0.0.1:0"',
            f"{root}.network.enable_socks5": "false",
            f"{root}.network.allow_local_binding": "false",
            f"{root}.network.allow_upstream_proxy": "false",
            f"{root}.network.domains": _map((host, "allow") for host in CODEX_HOSTS),
        }
        for key, value in settings.items():
            args.extend(("-c", f"{key}={value}"))
    else:
        args.extend(("-c", f"{root}.network.enabled=false"))

    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("PYTHONPATH", "CLAUDE_CONFIG_DIR", "CODEX_HOME")
    }
    env["CODEX_HOME"] = str(outer_home)
    return args + ["--", "/usr/bin/env", *env_args, str(executable)], env


def _status(provider, executable, *, discovery):
    if provider == "codex-cli":
        arguments, env = _invocation(provider, executable, network=False)
        command = ["-c", 'cli_auth_credentials_store="file"', "login", "status"]
    else:
        arguments, env = claude_invocation(executable, search=discovery)
        if (
            discovery
            and subprocess.run(
                arguments[:3] + [str(hook_python()), "--version"],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            ).returncode
        ):
            return False
        command = ["auth", "status", "--text"]
    status = subprocess.run(
        arguments + command,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=4,
        check=False,
    )
    return status.returncode == 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "action", choices=("check", "run", "check-search", "run-search")
    )
    parser.add_argument("provider", choices=PROVIDERS)
    parser.add_argument("auth", choices=("signin",))
    parser.add_argument("executable")
    parser.add_argument("vendor_args", nargs=argparse.REMAINDER)
    if sys.argv[1:2] != [PROTOCOL] or sys.platform != "darwin":
        return 1
    arguments = parser.parse_args(sys.argv[2:])
    provider, action, executable = (
        arguments.provider,
        arguments.action,
        arguments.executable,
    )
    discovery = action.endswith("search")
    if discovery and provider != "claude-cli":
        return 1
    try:
        if action.startswith("check"):
            ready = _status(provider, executable, discovery=discovery)
            print(
                json.dumps(
                    {
                        "version": 1,
                        "provider": provider,
                        "isolated_filesystem": ready,
                        "provider_only_egress": ready,
                        "tools_disabled": not discovery,
                        "auth_ready": ready,
                        "native_search_only": discovery,
                        "search_hook_enforced": discovery,
                    }
                )
            )
            return 0
        if not arguments.vendor_args or sys.argv[6:7] != ["--"]:
            return 1
        if provider == "claude-cli":
            with claude_proxy() as port:
                command, env = claude_invocation(
                    executable, search=discovery, port=port
                )
                return subprocess.run(
                    command + arguments.vendor_args, env=env, check=False
                ).returncode
        command, env = _invocation(provider, executable, network=True)
        return subprocess.run(
            command + arguments.vendor_args, env=env, check=False
        ).returncode
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
