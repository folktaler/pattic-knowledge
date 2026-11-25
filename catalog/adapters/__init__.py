"""Register adapter classes here; settings and the scrape command share this registry."""
from .anrf import ANRF
from .base import Adapter, Call
from .indian import adapters

ADAPTERS = {'anrf': ANRF, **dict(adapters())}
