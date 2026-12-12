"""Use the SDK build identity for both MCP transports."""
from ..__version__ import UPSTREAM_VERSION, __version__


def version() -> str:
    return __version__
