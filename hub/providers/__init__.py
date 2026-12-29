from .base import Provider, ProviderError
from .muse2api import Muse2api

PROVIDERS: dict[str, Provider] = {p.name: p for p in (Muse2api(),)}
__all__ = ["PROVIDERS", "Provider", "ProviderError"]
