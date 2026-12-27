"""OpenRouter credentials live in the OS vault. Only the model ID is a preference."""

import os
import re
import tempfile
from collections.abc import Mapping
from pathlib import Path

import httpx
from pydantic import Field, SecretStr

from kestrel.core.config import ProviderConfig, default_config_path
from kestrel.providers.openrouter import OPENROUTER_URL

SERVICE = "Kestrel OpenRouter"
ACCOUNT = "api-key"
KEY_ENV = "OPENROUTER_API_KEY"


class RouterConfig(ProviderConfig):
    """An in-memory credential scoped to the official OpenRouter endpoint."""

    credential: SecretStr = Field(exclude=True, repr=False)

    def api_key(self, env: Mapping[str, str]) -> str | None:
        if self.base_url == OPENROUTER_URL:
            return self.credential.get_secret_value()
        return None


def vault(action: str, secret: str = "") -> str | None:
    """Use only native keyring backends. Never fall back to a file."""
    import keyring

    try:
        store = keyring.get_keyring()
        if type(store).__module__ not in {
            "keyring.backends.macOS",
            "keyring.backends.Windows",
            "keyring.backends.SecretService",
            "keyring.backends.kwallet",
        }:
            raise RuntimeError
        if action == "get":
            return store.get_password(SERVICE, ACCOUNT)
        if action == "save":
            store.set_password(SERVICE, ACCOUNT, secret)  # pyright: ignore[reportUnknownMemberType]
        elif action == "delete" and store.get_password(SERVICE, ACCOUNT):
            store.delete_password(SERVICE, ACCOUNT)
    except Exception:
        raise RuntimeError(
            "OS keyring unavailable or locked. Unlock it or use OPENROUTER_API_KEY."
        ) from None
    return None


def preference(env: Mapping[str, str]) -> Path:
    """Account-wide model preference independent of the project history."""
    return default_config_path(env).with_name("openrouter-model")


def preferred(env: Mapping[str, str]) -> str:
    """Ignore malformed or missing preferences."""
    try:
        name = preference(env).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError):
        return ""
    return name if re.fullmatch(r"[\w./:+-]{1,200}", name) else ""


def remember(env: Mapping[str, str], model: str) -> None:
    """Replace the model preference atomically."""
    path = preference(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, mode="w", encoding="utf-8", delete=False
    ) as f:
        f.write(model + "\n")
    os.replace(f.name, path)


async def verify(key: str) -> None:
    """Check a newly supplied key without a completion or any project content."""
    if not key.isascii() or not key.isprintable() or " " in key:
        raise RuntimeError("Invalid API key format.")
    async with httpx.AsyncClient(timeout=12, trust_env=False) as client:
        response = await client.get(
            OPENROUTER_URL + "/key", headers={"Authorization": "Bearer " + key}
        )
    if response.status_code in (401, 403):
        raise RuntimeError("OpenRouter rejected this key. Nothing saved.")
    response.raise_for_status()
