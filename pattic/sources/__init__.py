"""Register source adapters here, keyed by pattic.choices.Source, and Aikyam Jobs."""
from .bookstack import BookStack
from .discourse import Discourse
from .ghost import Ghost
from .jobs import AikyamJobs

SOURCES = {'forum': Discourse, 'library': BookStack, 'newsletter': Ghost, 'jobs': AikyamJobs}
