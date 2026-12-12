"""Load the shared modules from the checkout without running the SDK's __init__.

The historical SSE adapter only requires integrations/mcp/requirements.txt.
Keep the SDK's import-time cache initialization out of these callers.
"""
from pathlib import Path

__path__ = [str(Path(__file__).resolve().parents[2] / "crawl4ai")]
