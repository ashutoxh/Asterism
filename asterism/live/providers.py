"""Select approved live provider transports without silent fallback."""

import os

from pydantic import BaseModel

from ..store import DomainError
from .contracts import Scope
from .provider_cli import CLI_PROVIDERS, check_cli, cli_config, complete_cli, search_cli
from .provider_health import can_test
from .provider_http import API_PROVIDERS, check_search_scope, complete_api, search_api
from .provider_settings import require_api_provider, valid_api_key


LABELS = {
    "openai": "OpenAI API",
    "anthropic": "Anthropic API",
    "zai": "Z.AI API",
    "codex-cli": "Codex CLI",
    "claude-cli": "Claude Code CLI",
    "cursor-cli": "Cursor CLI",
}
_ROLES = {"planning", "discovery", "extraction", "verification"}
_DISCOVERY_PROVIDERS = {*API_PROVIDERS, "claude-cli"}


class Providers:
    """Provider calls take only the task data their caller has approved for egress."""

    def __init__(self, env=None, *, settings=None):
        self._env = os.environ if env is None else env
        self._settings = settings

    def _overrides(self):
        return self._settings.read() if self._settings is not None else {}

    def _api_values(self, provider, overrides):
        _, key_name = API_PROVIDERS[provider]
        model_name = f"ASTERISM_{provider.upper()}_MODEL"
        saved = overrides.get(provider)
        saved_key = saved.api_key if saved else None
        key = (
            saved_key.get_secret_value()
            if saved_key
            else self._env.get(key_name, "").strip()
        )
        source = (
            ("workspace" if saved_key else "environment")
            if valid_api_key(key)
            else None
        )
        model = saved.model if saved else self._env.get(model_name, "").strip()
        return key, model if model != key else "", source, key_name, model_name

    def api_credentials(self, provider: str, *, overrides=None) -> tuple[str, str]:
        require_api_provider(provider)
        if overrides is None:
            overrides = self._overrides()
        key, model, source, key_name, model_name = self._api_values(provider, overrides)
        if not source or not model:
            raise DomainError(f"Configure {key_name} and {model_name}")
        return key, model

    def _ready(self, provider: str, *, discovery: bool = False, overrides=None) -> None:
        if provider in API_PROVIDERS:
            self.api_credentials(provider, overrides=overrides)
        elif provider in CLI_PROVIDERS:
            check_cli(cli_config(provider, self._env), self._env, discovery=discovery)
        else:
            raise DomainError("Unknown live research provider")

    def capabilities(self, *, overrides=None) -> dict[str, dict]:
        if overrides is None:
            overrides = self._overrides()
        result = {}
        for provider, label in LABELS.items():
            discovery = provider in API_PROVIDERS
            try:
                self._ready(provider, overrides=overrides)
            except DomainError as exc:
                ready = False
                requirement = str(exc)
            else:
                ready = True
                requirement = (
                    "API key and model configured"
                    if provider in API_PROVIDERS
                    else "Signed-in launcher passed local checks"
                )
            if provider == "claude-cli" and ready:
                try:
                    self._ready(provider, discovery=True)
                except DomainError:
                    pass
                else:
                    discovery = True
                    requirement = "Claude Code search launcher passed local checks"
            result[provider] = {
                "label": label,
                "ready": ready,
                "discovery": discovery,
                "requirement": requirement,
            }
        return result

    def settings_view(self) -> dict[str, dict]:
        overrides = self._overrides()
        result = self.capabilities(overrides=overrides)
        for provider, capability in result.items():
            configurable = provider in API_PROVIDERS
            model = source = None
            if configurable:
                _, model, source, _, _ = self._api_values(provider, overrides)
            capability.update(
                configurable=configurable,
                can_test=can_test(provider),
                model=model or None,
                credential_source=source,
                customized=provider in overrides,
            )
        return result

    def validate(self, roles: dict, scope: Scope | None = None) -> None:
        if isinstance(roles, BaseModel):
            roles = roles.model_dump()
        if not isinstance(roles, dict) or not roles or roles.keys() - _ROLES:
            raise DomainError("Provide valid live-research role selections")
        if not all(
            isinstance(provider, str) and provider in LABELS
            for provider in roles.values()
        ):
            raise DomainError("Unknown live research provider")
        if discovery := roles.get("discovery"):
            if discovery not in _DISCOVERY_PROVIDERS:
                raise DomainError(
                    "CLI discovery requires a qualified, auditable native search transport"
                )
            if scope is not None:
                check_search_scope(discovery, scope)
        checks = {
            (provider, role == "discovery" and provider in CLI_PROVIDERS)
            for role, provider in roles.items()
        }
        for provider, search in sorted(checks):
            self._ready(provider, discovery=search)

    def complete(
        self,
        provider: str,
        instruction: str,
        data: dict,
        response_model: type[BaseModel],
    ) -> tuple[BaseModel, dict]:
        if provider in API_PROVIDERS:
            key, model = self.api_credentials(provider)
            return complete_api(provider, key, model, instruction, data, response_model)
        if provider in CLI_PROVIDERS:
            return complete_cli(
                cli_config(provider, self._env),
                self._env,
                instruction,
                data,
                response_model,
            )
        raise DomainError("Unknown live research provider")

    def search(self, provider: str, query: str, scope: Scope) -> tuple[list[str], dict]:
        if query not in scope.queries:
            raise DomainError("Search query is outside the approved scope")
        if provider == "claude-cli":
            return search_cli(cli_config(provider, self._env), self._env, query, scope)
        if provider not in API_PROVIDERS:
            raise DomainError(
                "CLI discovery requires a qualified, auditable native search transport"
            )
        key, model = self.api_credentials(provider)
        return search_api(provider, key, model, query, scope)
