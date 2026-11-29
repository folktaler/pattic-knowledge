from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, TestCase

from . import llm
from .models import Job, LLMRequest, PipelineSettings


class GeminiTests(SimpleTestCase):
    def response(self, **changes):
        return {
            'candidates': [{'finishReason': 'STOP', 'content': {'parts': [
                {'thought': True, 'text': 'Not the structured answer'},
                {'text': '{"ok":'}, {'text': 'true}'}]}}],
            'usageMetadata': {'promptTokenCount': 100, 'cachedContentTokenCount': 20,
                              'candidatesTokenCount': 12, 'thoughtsTokenCount': 30},
            **changes,
        }

    def test_request_schema_auth_and_thinking_usage(self):
        schema = {'type': 'object'}
        with patch('catalog.llm._post', return_value=self.response()) as post:
            data, usage = llm.complete('gemini', 'secret', 'gemini-3.8-flash', 'Prompt', schema, 'Source')
        self.assertEqual(data, {'ok': True})
        self.assertEqual(usage, {'input_tokens': 80, 'cache_read_tokens': 20,
                                 'cache_write_tokens': 0, 'output_tokens': 42})
        url, body, headers = post.call_args.args
        self.assertEqual(url, 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.8-flash:generateContent')
        self.assertEqual(headers, {'x-goog-api-key': 'secret'})
        self.assertNotIn('secret', url)
        self.assertEqual(body['systemInstruction'], {'parts': [{'text': 'Prompt'}]})
        self.assertEqual(body['contents'], [{'role': 'user', 'parts': [{'text': 'Source'}]}])
        self.assertEqual(body['generationConfig']['responseJsonSchema'], schema)
        self.assertEqual(body['generationConfig']['responseMimeType'], 'application/json')
        self.assertEqual(body['generationConfig']['thinkingConfig'], {'thinkingLevel': 'low'})

    def test_older_models_do_not_receive_unsupported_thinking_level(self):
        with patch('catalog.llm._post', return_value=self.response()) as post:
            llm._gemini('secret', 'gemini-2.5-flash', 'Prompt', {}, 'Source')
        self.assertNotIn('thinkingConfig', post.call_args.args[1]['generationConfig'])

    def test_blocked_truncated_and_empty_results_are_not_accepted(self):
        variants = [
            {'candidates': [], 'promptFeedback': {'blockReason': 'SAFETY'}},
            {'candidates': [{'finishReason': 'MAX_TOKENS', 'content': {'parts': [{'text': '{"ok":true}'}]}}]},
            {'candidates': [{'finishReason': 'STOP', 'content': {'parts': []}}]},
        ]
        for variant in variants:
            with self.subTest(variant=variant), patch('catalog.llm._post', return_value=self.response(**variant)):
                with self.assertRaises(llm.LLMError) as error:
                    llm.complete('gemini', 'secret', 'gemini-3.8-flash', 'Prompt', {}, 'Source')
                self.assertEqual(error.exception.usage['output_tokens'], 42)

    def test_concurrency_limits(self):
        field = PipelineSettings._meta.get_field('llm_concurrency')
        for number in [0, 33]:
            with self.subTest(number=number), self.assertRaises(ValidationError):
                field.clean(number, PipelineSettings())
        for number in [1, 6, 32]:
            self.assertEqual(field.clean(number, PipelineSettings()), number)


class GeminiCacheTests(TestCase):
    def test_success_is_cached_and_failure_usage_survives(self):
        args = ('gemini', 'secret', 'gemini-3.8-flash', 'Prompt', {}, 'Source')
        with patch('catalog.llm._gemini', return_value=({'ok': True}, {'output_tokens': 42})) as request:
            self.assertEqual(llm.complete(*args, cache=True)[1], {'output_tokens': 42})
            self.assertEqual(llm.complete(*args, cache=True), ({'ok': True}, {}))
            request.assert_called_once()
        with patch('catalog.llm._gemini', side_effect=llm.LLMError('MAX_TOKENS', {'output_tokens': 100})):
            with self.assertRaises(llm.LLMError):
                llm.complete(*args, cache=True, force=True)
        self.assertEqual(LLMRequest.objects.filter(output__isnull=True).get().usage, {'output_tokens': 100})


class PendingAdapterTests(TestCase):
    def test_only_unfinished_enabled_adapters_are_queued_once(self):
        from .jobs import queue_pending
        PipelineSettings.objects.create(adapters=['anrf', 'dst', 'dbt', 'icmr', 'isro', 'drdo', 'dhr'])
        Job.objects.create(adapter='dst', status='success')
        failed = Job.objects.create(adapter='dbt', status='failed', llm_only=True)
        partial = Job.objects.create(adapter='icmr', status='partial')
        Job.objects.create(adapter='isro', status='cancelled', llm_only=True)
        Job.objects.create(adapter='drdo', status='queued')
        Job.objects.create(adapter='dhr', status='running')
        Job.objects.create(adapter='disabled', status='failed')
        self.assertEqual(queue_pending(), 4)
        self.assertEqual(queue_pending(), 0)
        self.assertEqual(Job.objects.get(adapter='dbt', status='queued').retry_of, failed)
        self.assertTrue(Job.objects.get(adapter='dbt', status='queued').llm_only)
        self.assertEqual(Job.objects.get(adapter='icmr', status='queued').retry_of, partial)
        self.assertFalse(Job.objects.get(adapter='isro', status='queued').llm_only)
        self.assertTrue(Job.objects.filter(adapter='anrf', status='queued').exists())
        self.assertFalse(Job.objects.filter(adapter__in=['dst', 'disabled'], status='queued').exists())
