"""Register source adapters here, keyed by pattic.choices.Source."""
from .bookstack import BookStack
from .discourse import Discourse
from .ghost import Ghost

SOURCES = {'forum': Discourse, 'library': BookStack, 'newsletter': Ghost}
