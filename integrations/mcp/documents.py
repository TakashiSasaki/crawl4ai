"""Compatibility imports for the original SSE adapter."""
if __package__:
    from ._facade.agent_mcp.documents import *  # noqa: F403
else:
    from _facade.agent_mcp.documents import *  # noqa: F403
