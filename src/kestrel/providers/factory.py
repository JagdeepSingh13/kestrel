"""Open the configured backend with its model-specific defaults."""

import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from kestrel.core.config import ProviderConfig
from kestrel.core.types import Provider
from kestrel.providers.openai_compat import OpenAICompatProvider
from kestrel.providers.profiles import DEFAULT_MAX_TOKENS, THINK_STYLES, backend_kind


@asynccontextmanager
async def open_provider(name: str, config: ProviderConfig) -> AsyncGenerator[Provider]:
    """Create the provider for `config` and close it afterwards. Tests replace this."""
    api_key = config.api_key(os.environ)
    kind = backend_kind(name, config.base_url)
    async with OpenAICompatProvider(
        config.base_url,
        name=name,
        api_key=api_key,
        think_style=THINK_STYLES[kind],
        default_max_tokens=DEFAULT_MAX_TOKENS.get(kind),
    ) as provider:
        yield provider
