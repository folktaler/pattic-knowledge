from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase

from . import categories
from .adapters import ADAPTERS
from .management.commands.setup_catalog import Command as Setup
from .models import Category

SETTINGS = SimpleNamespace(llm_provider='anthropic', llm_secret='key', model='m')


class CategoryTests(TestCase):
    def setUp(self):
        Setup().seed_categories()

    def classify(self, key, chosen, name='Call'):
        with patch('catalog.llm.complete', return_value=({'subjects': [], 'categories': chosen}, {'input_tokens': 1})) as request:
            result = categories.classify(SETTINGS, ADAPTERS[key](None), name, {}, 'text')
        return result, request

    def test_declared_slugs_exist(self):
        slugs = set(Category.objects.values_list('slug', flat=True))
        for key, adapter in ADAPTERS.items():
            for fields in (adapter.fields, *(rule[1] for rule in adapter.field_rules)):
                self.assertLessEqual(set(fields), slugs, key)

    def test_single_remit_is_fixed_without_llm(self):
        self.assertEqual(categories.fixed(ADAPTERS['icmr'](None), 'Any call'), ['medical-and-health-sciences'])
        self.assertEqual(categories.fixed(ADAPTERS['insa'](None), 'INSA History of Science Young Associate'), ['history-and-archaeology'])
        self.assertIsNone(categories.fixed(ADAPTERS['insa'](None), 'INSA Visiting Scientist Programme'))

    def test_choices_are_restricted_to_the_remit(self):
        (_, _, usage), request = self.classify('birac', ['veterinary-science'])
        enum = request.call_args[0][4]['properties']['categories']['items']['enum']
        self.assertIn('veterinary-science', enum)
        self.assertNotIn('philosophy-ethics-and-religion', enum)
        self.assertNotIn('agricultural-and-veterinary-sciences', enum)  # Broad fields only when declared.
        self.assertEqual(usage, {'input_tokens': 1})

    def test_normalisation(self):
        # Duplicates removed, subfields of a chosen broad field dropped.
        self.assertEqual(self.classify('anrf', ['natural-sciences', 'mathematics', 'mathematics', 'law'])[0][0],
                         ['law', 'natural-sciences'])
        # Many subfields of one declared broad field collapse to it.
        engineering = ['civil-engineering', 'mechanical-engineering', 'materials-engineering', 'chemical-engineering']
        self.assertEqual(self.classify('anrf', engineering)[0][0], ['engineering-and-technology'])
        # No stated subject falls back to the remit; an open source falls back to none.
        self.assertEqual(self.classify('wennergren', [])[0][0], ['history-and-archaeology', 'sociology'])
        self.assertEqual(self.classify('erc', [])[0][0], [])
