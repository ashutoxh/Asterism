# Live provider setup

Each investigation uses the providers selected for planning, public-web discovery, extraction and verification. Open **Settings** for local configuration and health. A ready CLI has passed the local launcher and sign-in checks. The provider checks its remote session when Asterism makes a request.

## Existing sign-ins on macOS

On macOS with Apple Command Line Tools installed, sign in with the installed Claude Code and Codex CLIs from your terminal. Confirm the native sessions with `claude auth status` and `codex login status`. Start Asterism with the signed-in launchers enabled.

```sh
.venv/bin/python -m asterism serve-web --use-existing-cli-logins
```

When both launchers are ready, new investigations select **Claude Code CLI** for Discovery and **Codex CLI** for Planning, Extraction and Verification. These selections use the existing sign-ins. Open **Providers** on the research plan to change a role. Run a separately supervised worker with `work-web --use-existing-cli-logins` to enable the same launchers. The bundled launcher uses the default Claude Code sign-in and an existing file-backed Codex login. Asterism invokes the installed binaries directly. Vendor processes handle their own credentials. If Claude reports a revoked OAuth token, run `claude auth login` in your terminal before starting another request. [Claude Code authentication](https://code.claude.com/docs/en/authentication) · [Codex authentication](https://learn.chatgpt.com/docs/auth)

Each task has private scratch storage and provider-only outbound network access. The macOS Codex launcher uses the system CA bundle and permits the native Responses POST and WebSocket tunnel through its exact host allowlist. The Claude Code launcher allows its native account metadata and the macOS credential helper's access to the selected login Keychain. Claude discovery admits a single native WebSearch tool invocation with the approved query and domain restrictions. The vendor may perform several internal searches within that invocation. Asterism only uses structured results associated with the admitted tool call. [Claude Code tools](https://code.claude.com/docs/en/tools-reference)

## API providers

To use an HTTP adapter, open **Settings**, enter its API key and model ID, and save. Saved settings apply to the server and worker. Environment variables are also supported. **Reset to environment** removes the saved override. **Test API access** queries model metadata for OpenAI or Anthropic. Permission to run a search is checked when a search is dispatched.

| Provider | Environment key | Environment model ID |
| --- | --- | --- |
| `openai` | `OPENAI_API_KEY` | `ASTERISM_OPENAI_MODEL` |
| `anthropic` | `ANTHROPIC_API_KEY` | `ASTERISM_ANTHROPIC_MODEL` |
| `zai` | `ZAI_API_KEY` | `ASTERISM_ZAI_MODEL` |

Asterism’s OpenAI adapter accepts both allowed and excluded domain lists. The Anthropic API and Claude Code adapters accept one of the two lists per search. The Z.AI adapter accepts unrestricted-domain searches. Each result is a lead for the application to capture under the approved source and date limits. [OpenAI web search](https://developers.openai.com/api/docs/guides/tools-web-search) · [Anthropic web search](https://platform.claude.com/docs/en/agents-and-tools/tool-use/web-search-tool) · [Z.AI web search](https://docs.z.ai/api-reference/tools/web-search)

## Custom isolation launchers

The CLI adapters also accept an operator-supplied launcher for other profiles or platforms. Asterism checks tool events and the result before accepting it. The helper enforces access restrictions before execution. [Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode) · [Claude Code programmatic usage](https://code.claude.com/docs/en/headless) · [Cursor CLI permissions](https://cursor.com/docs/cli/reference/permissions)

| Adapter | Configuration prefix | Default executable | Key |
| --- | --- | --- | --- |
| `codex-cli` | `ASTERISM_CODEX_CLI` | `codex` | `OPENAI_API_KEY` |
| `claude-cli` | `ASTERISM_CLAUDE_CLI` | `claude` | `ANTHROPIC_API_KEY` |
| `cursor-cli` | `ASTERISM_CURSOR_CLI` | `cursor-agent` | `CURSOR_API_KEY` |

Append `_MODEL` for the model ID and `_SANDBOX` for the absolute helper executable. Append `_BINARY` to choose the absolute vendor executable explicitly. The default `_AUTH` is `api-key`. To use the same provider account sign-in, set `_AUTH=signin`, supply `_PROFILE` as an absolute, dedicated profile directory, and sign in directly with the unmodified vendor CLI under that profile. Asterism passes the profile directory through the vendor's supported configuration environment variable. It does not read or copy the login credentials. Claude Code product integrations should follow Anthropic’s authentication terms. [Codex authentication](https://developers.openai.com/codex/auth) · [Claude Code terms](https://code.claude.com/docs/en/legal-and-compliance) · [Cursor CLI configuration](https://cursor.com/docs/cli/reference/configuration)

## Isolation helper protocol

The operator controls and trusts the actual helper executable. `check` receives no prompt or API key, makes no remote call, and emits one bounded JSON object. It must reject unrecognized binaries, disallowed profiles, and platforms where it cannot apply all three controls. `auth_ready` describes readiness for the selected key or profile mechanism, not confirmation that an account has accepted a request.

```text
HELPER --asterism-isolation-v1 check PROVIDER AUTH /absolute/vendor-cli
HELPER --asterism-isolation-v1 run PROVIDER AUTH /absolute/vendor-cli -- VENDOR_ARGS...
HELPER --asterism-isolation-v1 check-search claude-cli AUTH /absolute/claude
HELPER --asterism-isolation-v1 run-search claude-cli AUTH /absolute/claude -- VENDOR_ARGS...
```

```json
{
  "version": 1,
  "provider": "codex-cli",
  "isolated_filesystem": true,
  "provider_only_egress": true,
  "tools_disabled": true,
  "auth_ready": true
}
```

For `run`, enforce the policy again, launch the specified vendor binary with the given argument vector, and pass through its stdout JSON events. Read the bounded request from stdin. The child uses an empty working directory, isolated home and only the selected vendor credential or profile. The helper must confine filesystem access to runtime support, that workspace, and the selected credential mechanism. It must confine egress to provider authentication and model endpoints and disable both local and hosted tools. Never produce an attestation based solely on whether a command-line flag was present. The completion adapter rejects extra tool events, malformed or oversized output, failures, and timeouts.

For the Claude discovery actions, attest `native_search_only` and `search_hook_enforced` in place of `tools_disabled`. Preserve the exact controlled hook settings and task directory passed by Asterism.
