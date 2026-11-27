"""Private workspace overrides for HTTP provider credentials and model IDs."""

import json
import os
import stat
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

from pydantic import SecretStr, StringConstraints, field_validator, model_validator

from ..store import DomainError
from .contracts import Contract
from .provider_http import API_PROVIDERS

MAX_SETTINGS_BYTES = 32 * 1024


def valid_api_key(value: str) -> bool:
    return 0 < len(value) <= 4096 and all(33 <= ord(char) <= 126 for char in value)


class APISettings(Contract):
    model: Annotated[
        str,
        StringConstraints(
            strip_whitespace=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$"
        ),
    ]
    api_key: SecretStr | None = None

    @field_validator("api_key")
    @classmethod
    def validate_key(cls, secret):
        if secret is None:
            return None
        value = secret.get_secret_value().strip()
        if not value:
            return None
        if not valid_api_key(value):
            raise ValueError("Enter a valid API key without spaces")
        return SecretStr(value)

    @model_validator(mode="after")
    def distinct_model(self):
        if self.api_key and self.model == self.api_key.get_secret_value():
            raise ValueError("Use a model ID in the model field")
        return self


def require_api_provider(provider):
    if provider not in API_PROVIDERS:
        raise DomainError("Choose an API provider to configure")


def _check_private(metadata, *, directory=False):
    has_type = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not has_type(metadata.st_mode)
        or metadata.st_uid != os.getuid()
        or metadata.st_mode & 0o077
    ):
        raise DomainError(
            "Use owner-only permissions for the workspace's provider settings"
        )


class ProviderSettings:
    def __init__(self, artifact_root: Path):
        root = artifact_root.resolve()
        self.directory = root.with_name(f"{root.name}.providers")
        self.path = self.directory / "settings.json"

    def read(self) -> dict[str, APISettings]:
        try:
            _check_private(self.directory.lstat(), directory=True)
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as handle:
                _check_private(os.fstat(handle.fileno()))
                raw = handle.read(MAX_SETTINGS_BYTES + 1)
            if len(raw) > MAX_SETTINGS_BYTES:
                raise DomainError("Workspace provider settings exceed their size limit")
            entries = json.loads(raw)
            if not isinstance(entries, dict) or entries.keys() - API_PROVIDERS.keys():
                raise DomainError("Workspace provider settings are invalid")
            return {
                provider: APISettings.model_validate(value)
                for provider, value in entries.items()
            }
        except FileNotFoundError:
            return {}
        except DomainError:
            raise
        except (OSError, ValueError, RecursionError):
            raise DomainError("Workspace provider settings could not be read") from None

    def save(self, provider: str, fields: APISettings) -> None:
        require_api_provider(provider)
        entries = self.read()
        existing = entries.get(provider)
        key = fields.api_key or (existing.api_key if existing else None)
        try:
            entries[provider] = APISettings(model=fields.model, api_key=key)
        except ValueError:
            raise DomainError("Use a model ID in the model field") from None
        self._write(entries)

    def clear(self, provider: str) -> None:
        require_api_provider(provider)
        entries = self.read()
        if provider in entries:
            del entries[provider]
            self._write(entries)

    def _write(self, entries: dict[str, APISettings]) -> None:
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            _check_private(self.directory.lstat(), directory=True)
            data = {
                provider: {
                    "model": item.model,
                    **(
                        {"api_key": item.api_key.get_secret_value()}
                        if item.api_key
                        else {}
                    ),
                }
                for provider, item in entries.items()
            }
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.directory, delete=False
            ) as handle:
                temporary = Path(handle.name)
                try:
                    json.dump(data, handle, separators=(",", ":"))
                    handle.flush()
                    os.fsync(handle.fileno())
                    os.replace(temporary, self.path)
                finally:
                    temporary.unlink(missing_ok=True)
            folder = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(folder)
            finally:
                os.close(folder)
        except OSError:
            raise DomainError(
                "Workspace provider settings could not be saved"
            ) from None
