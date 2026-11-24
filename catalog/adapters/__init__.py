"""Source adapters. Each module defines:

ORGANIZATION  canonical fields for the funder's Organization, created when the adapter is enabled.
calls(fetch)  the calls the source lists, as dicts of Scheme facts (see pipeline.FACTS) plus `series` (slug prefix
              shared by every round of the scheme) and `documents` (URLs whose text the LLM reads).
              fetch(url) returns a FetchedDocument.
clean(text)   optional: removes text that changes on every visit (dates, counters), so unchanged pages aren't
              re-extracted.
"""
from . import anrf

ADAPTERS = {'anrf': anrf}
