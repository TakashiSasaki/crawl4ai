"""Docker compatibility alias. Keep policy state shared with the SDK host."""

import sys

from crawl4ai import egress_proxy

sys.modules[__name__] = egress_proxy
