"""Docker compatibility alias. Keep policy state shared with the SDK host."""

import sys

from crawl4ai import egress_broker

sys.modules[__name__] = egress_broker
