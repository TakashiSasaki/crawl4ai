"""Compatibility imports for the original SSE adapter."""
if __package__:
    from ._facade.agent_mcp.agent_tools import *  # noqa: F403
else:
    from _facade.agent_mcp.agent_tools import *  # noqa: F403
