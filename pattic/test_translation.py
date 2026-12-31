import json
import re
from io import BytesIO, StringIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.cache import caches
from django.core.management import CommandError, call_command
from django.test import RequestFactory, override_settings
from django.urls import reverse

from . import pdf, public, translation, views
from .choices import KIND_PATHS, Kind, Source, Status
from .models import KnowledgeItem, Translation
from .test_pdf import MEMORY
from .test_site import SiteTestCase

BUTTON = translation.LANGUAGES['hi']['button']


@override_settings(CACHES=MEMORY, PATTIC_TYPST_KEY='test-key', PATTIC_BHASHINI_KEY='secret-key')
class TranslationTests(SiteTestCase):
    def setUp(self):
        caches['pdf'].clear()
        self.sent, self.cards = [], []
        self.hindi = lambda source: f'हिन्दी {self.said(source)}'
        self.enterContext(patch('pattic.translation.urllib.request.OpenerDirector.open', side_effect=self.bhashini))
        self.enterContext(patch('pattic.translation.time.sleep'))
        self.enterContext(patch('pattic.pdf.lay_out', side_effect=lambda data: self.cards.append(data) or b'%PDF hindi'))

    def bhashini(self, request, timeout):
        self.request = request
        sources = [row['source'] for row in json.loads(request.data)['inputData']['input']]
        self.sent += sources
        return BytesIO(json.dumps({'pipelineResponse': [{'output': [{'source': source, 'target': self.hindi(source)} for source in sources]}]}).encode())

    def said(self, source):
        """The source with the Hindi of its fixed terms and no other English word, as a good translation has it."""
        pattern, rows = translation.TERMS['hi']
        return re.sub(r'(?<![<{\w])[A-Za-z]+(?![\w}>])', 'शब्द', pattern.sub(lambda match: rows[match.lastindex - 1][1], source))

    def translate(self, *options):
        out = StringIO()
        call_command('translate_records', 'hi', *options, stdout=out)
        return out.getvalue()

    def url(self, item):
        return reverse(f'{KIND_PATHS[item.kind]}-pdf-hi', args=[item.slug])

    def page(self, item):
        return self.client.get(item.get_absolute_url())

    def shown(self, text):
        return [(translation.PLACEHOLDER.sub('_', source), held) for source, held in translation.Words('hi').masked(text)]

    def test_what_must_not_change_is_not_sent(self):
        for text, sent, held in [
            ('File Form 10BD by 31st May, 2026 under section 80G(5) and section 12AB of the Income Tax Act, 2025.',
             'File Form _ by _ under section _ and section _ of the _.', ['10BD', '31 मई, 2026', '80G(5)', '12AB', 'Income Tax Act, 2025']),
            ('Pay Rs. 2.5 lakh or ₹15 Crore in FC-3A/3B at https://fcraonline.gov.in/a_b.', 'Pay _ or _ in _ at _.',
             ['Rs. 2.5 लाख', '₹15 करोड़', 'FC-3A/3B', 'https://fcraonline.gov.in/a_b']),
            ('NGOs and Asha Rao of Helpful Trust ask under the Companies (CSR Policy) Rules, 2014.', '_ and _ of _ ask under the _.',
             ['NGO', 'Asha Rao', 'Helpful Trust', 'Companies (CSR Policy) Rules, 2014']),
            ('Dated 11.11.2026, for clause (b) of the EPF & MP Act, 1952', 'Dated _, for clause _ of the _', ['11.11.2026', '(b)', 'EPF & MP Act, 1952']),
            ('Donations under Rs. 2,000 in F.Y. 2025-26', 'Donations below _ in financial year 2025-26', ['Rs. 2,000']),
            ('No TDS applies', 'No any _ applies', ['TDS']),
            # An address stays as it is, also where it holds an abbreviation.
            ('See https://a.in/Form10BD_FY2025.pdf for FY2025', 'See _ for financial year 2025', ['https://a.in/Form10BD_FY2025.pdf']),
            ('Write {1} or {27} in the FC-4', 'Write _ or _ in the _', ['{1}', '{27}', 'FC-4']),
            # Capitals for stress are not an abbreviation.
            ('You must NOT use the SBI account AND/OR pay', 'You must not use the _ account and/or pay', ['SBI']),
            ('Pay vs. Rao v. State', 'Pay versus Rao versus State', []), ('v. it', 'v. it', []), ('On 31 MAY you MAY NOT use Form NO 5', 'On 31 _ you may not use Form _ 5', ['MAY', 'NO']),
        ]:
            with self.subTest(text):
                self.assertEqual(self.shown(text), [(sent, held)])

    def test_sentences_are_sent_one_by_one_and_abbreviations_do_not_end_one(self):
        self.assertEqual([source for source, _ in self.shown('Deposit: see No. 5. Pay Rs. 500, e.g. by post. Is it due? Yes.')],
                         ['Deposit:', 'see number 5.', 'Pay _, for example by post.', 'Is it due?', 'Yes.'])
        self.assertEqual([source for source, _ in self.shown('Pay it. DO NOT wait.')], ['Pay it.', 'Do not wait.'])
        self.assertEqual([source for source, _ in self.shown('No. AY 2026-27 covers it.')], ['No.', 'assessment year 2026-27 covers it.'])

    def test_the_marks_of_a_list_are_kept_out(self):
        words = translation.Words('hi')
        body = 'You need:\n\n- **EPF:** a safe fund. It lasts.\n1. **Wages** are fixed.\niv. Fill it.\nv. Send it.\nb) Wait.\n\n**A heading**'
        self.assertEqual(words.markdown(body), body.replace('**Wages**', 'Wages'))
        self.assertEqual(words.missing, {'You need', 'a safe fund.', 'It lasts.', 'Wages are fixed.', 'Fill it.', 'Send it.', 'Wait.', 'A heading'})

    def test_a_translation_is_checked_against_its_source(self):
        self.assertEqual(translation.problem('hi', 'Keep {1} for 3 years, from 4:00', '{1} को ३ वर्ष, 4 बजे से'), '')
        for text in ['को 3 वर्ष, 4', '{1} {1} को 3 वर्ष, 4', '{1} को वर्ष, 4', '{1} को 8 वर्ष, 4', '{1} को 3 वर्ष, 4, 5']:
            self.assertNotEqual(translation.problem('hi', 'Keep {1} for 3 years, from 4:00', text), '', text)

    def test_a_sentence_that_is_still_in_english_fails(self):
        for source, text in [('Keep the books.', 'Keep the books.'), ('Keep the books.', 'the books रखें।'), ('Pay {1} now', '{1}')]:
            self.assertIn('not translated', translation.problem('hi', source, text))
        self.assertEqual(translation.problem('hi', 'The {1}', '{1}'), '')

    def test_a_record_with_braces_of_its_own_has_a_page(self):
        KnowledgeItem.objects.filter(pk=self.qa.pk).update(body='Replace {1} and {9} with the name of the NGO.')
        self.assertEqual(self.page(self.qa).status_code, 200)
        self.translate()
        self.client.get(self.url(self.qa))
        self.assertIn('{1} शब्द {9}', json.dumps(self.cards[-1], ensure_ascii=False))

    def test_a_record_with_a_whole_translation_has_a_second_pdf(self):
        self.assertNotContains(self.page(self.qa), BUTTON)
        self.assertEqual(self.client.get(self.url(self.qa)).status_code, 404)
        self.assertIn('4 records are offered, 0 are not', self.translate())
        for item in [self.qa, self.news, self.deadline, self.course]:
            with self.subTest(item.kind):
                page = self.page(item)
                self.assertContains(page, BUTTON)
                self.assertContains(page, f'href="{self.url(item)}"')
                self.assertContains(page, 'Download PDF')
                response = self.client.get(self.url(item))
                self.assertEqual((response.content, response['Content-Disposition']), (b'%PDF hindi', f'attachment; filename="{item.slug}-hi.pdf"'))
        self.assertRedirects(self.client.get(f'/updates/{self.qa.slug}.hi.pdf'), self.url(self.qa), fetch_redirect_response=False)
        self.qa.live = False
        self.qa.save()
        self.assertEqual(self.client.get(self.url(self.qa)).status_code, 404)

    def test_the_pdf_has_the_facts_of_the_english_one_and_says_what_it_is(self):
        self.translate()
        english, hindi = [self.client.get(url) and self.cards[-1] for url in [f'/answers/{self.qa.slug}.pdf', self.url(self.qa)]]
        self.assertEqual(hindi['sections'][0], dict(zip(('heading', 'lines'), [translation.LANGUAGES['hi']['notice'][0],
                                                                               [translation.LANGUAGES['hi']['notice'][1]]])))
        self.assertEqual(hindi['title'], 'हिन्दी शब्द शब्द शब्द शब्द FCRA शब्द शब्द?')
        self.assertEqual((english['lang'], hindi['lang']), ('en', 'hi'))
        printed = json.dumps(hindi, ensure_ascii=False)
        for fact in ['Asha Rao', 'Section 7', 'https://source.example/answer', 'http://testserver/answers/answer/']:
            self.assertIn(fact, printed)
        self.assertEqual([row['url'] for row in english['foot']], [row['url'] for row in hindi['foot']])
        del hindi['sections'][0]
        self.assertEqual(*(translation.numbers(json.dumps(data, ensure_ascii=False)) for data in [english, hindi]))

    def test_every_fixed_word_has_a_translation(self):
        self.translate()
        labels = translation.LANGUAGES['hi']['labels']
        for name in [*Kind.labels, *views.STATUS_LABELS.values(), 'Ended', pdf.DISCLAIMER, *(f'PATTIC {name}' for name in Source.labels), 'PATTIC']:
            self.assertIn(name, labels)
        self.assertEqual(set(views.STATUS_LABELS), set(Status) - {Status.NEEDS_REVIEW})
        concept = self.item('concept', 'What is a corpus?', 'corpus', body='A fund.', applies_to='Trusts', question='Unused')
        self.translate()
        for item in public.with_details(public.items()):
            words = translation.words('hi', item)
            rows = list(public.with_details(public.items()))
            pdf.card(RequestFactory().get('/'), item, 'Current', rows, words)
        self.assertEqual(concept.kind, 'concept')

    def test_the_card_prints_no_text_that_was_not_asked_for(self):
        self.item('concept', 'What is a corpus?', 'corpus', body='A fund.', applies_to='Trusts', law_area=self.gst)
        self.item('qa', 'Approval', 'approval', question='What must we do?', body='- Register')
        self.translate()
        for item in public.with_details(public.items()):
            words = translation.words('hi', item)
            pdf.card(RequestFactory().get('/'), item, 'Current', [], words)
            self.assertEqual(words.missing, set(), item.kind)

    def test_nothing_is_sent_twice_and_an_edited_record_waits_for_its_new_sentence(self):
        self.qa.body = 'Keep the books. Ask a lawyer.'
        self.qa.save()
        self.translate()
        self.assertEqual(len(self.sent), len(set(self.sent)))
        self.sent.clear()
        self.assertIn(' 0 to send', self.translate())
        self.assertEqual(self.sent, [])
        self.qa.body = 'Keep the books. Ask an auditor.'
        self.qa.save()
        self.assertNotContains(self.page(self.qa), BUTTON)
        self.assertContains(self.page(self.news), BUTTON)
        self.assertEqual(self.sent, [])  # A visitor never causes a request.
        self.translate()
        self.assertEqual(self.sent, ['Ask an auditor.'])
        self.assertContains(self.page(self.qa), BUTTON)

    def test_a_record_that_lost_a_number_is_not_offered(self):
        KnowledgeItem.objects.filter(pk=self.qa.pk).update(body='Keep them for 6 years in Form 10BD.')
        self.hindi = lambda source: 'हिन्दी ' + re.sub(r'\b6\b', '8', self.said(source))
        out = self.translate()
        self.assertIn('3 records are offered, 1 are not. 1 sentences failed the check.', out)
        self.assertIn('numbers missing: 6; added: 8', out)
        self.assertNotContains(self.page(self.qa), BUTTON)
        self.assertEqual(self.client.get(self.url(self.qa)).status_code, 404)

    def test_a_lost_placeholder_is_tried_once_more_with_another(self):
        self.hindi = lambda source: re.sub(r'\{\d\}', '', self.said(source)).replace('<ID1>', '<आईडी1>')
        self.assertEqual(translation.translate('hi', ['File {1} now.']), {'File {1} now.': 'शब्द {1} शब्द.'})
        self.assertEqual(self.sent, ['File {1} now.', 'File <ID1> now.'])
        self.hindi = lambda source: re.sub(r'(?<!")\{\d\}|<ID1>|X1', '', self.said(source))
        self.assertEqual(translation.translate('hi', ['File {1} now.']), {'File {1} now.': 'शब्द {1} शब्द.'})
        self.assertEqual(self.sent[2:], ['File {1} now.', 'File <ID1> now.', 'File X1 now.', 'File "{1}" now.'])

    def test_a_fixed_term_is_in_the_translation_or_the_sentence_fails(self):
        for source, good, bad in [
            ('File annual returns.', 'वार्षिक रिटर्न दाखिल करें।', 'रिटर्न दाखिल करें।'), ('Board resolutions', 'बोर्ड के संकल्पों', 'बोर्ड के समाधान'),
            ('Key functionaries', 'प्रमुख पदाधिकारियों', 'प्रमुख लोग'), ('A tax audit by an auditor', 'लेखा परीक्षक की कर लेखा-परीक्षा', 'लेखा परीक्षक का कर'),
            ('Section {1}: file Form {2}', 'धारा {1}: फॉर्म {2} भरें', 'खंड {1}: फॉर्म {2} भरें'),
            # A term inside another word is not the term.
            ('A donation', 'एक दान', 'एक अनुदान, योगदान या प्रदान'), ('A donor', 'दाताओं', 'करदाता'), ('Forms 1 and pension', 'फॉर्म 1 और पेंशनें', 'प्लेटफॉर्म 1 और पेंशन'),
            ('Section 2, sub-section 1', 'धारा 2, उपधारा 1', '2, उप-धारा 1'),
        ]:
            with self.subTest(source):
                self.assertEqual(translation.problem('hi', source, good), '')
                self.assertIn('fixed terms missing', translation.problem('hi', source, bad))

    def test_the_word_after_a_date_is_the_one_for_a_date(self):
        words = translation.Words('hi')
        words.known = {'File {1} by {2} on {3}.': '{3} पर {2} द्वारा {1} भरें।', 'Paid by {1} on {2}.': '{1} द्वारा {2} पर भुगतान.',
                       'On {1} projects end.': '{1} परियोजनाएं समाप्त।'}
        self.assertEqual(words.text('File Form CSR-1 by 31 March 2026 on 1.4.2026.'.replace('Form ', '')), '1.4.2026 को 31 मार्च 2026 तक CSR-1 भरें।')
        self.assertEqual(words.text('Paid by NGOs on https://a.in.'), 'NGO द्वारा https://a.in पर भुगतान।')
        self.assertEqual(words.text('On 1.4.2026 projects end.'), '1.4.2026 परियोजनाएं समाप्त।')

    def test_a_word_with_two_senses_is_fixed_only_where_they_can_be_told_apart(self):
        for source, found in [
            ('The return is due.', ['रिटर्न']), ('It gets nothing in return for high returns, returns earned or 100% of returns.', []),
            ('Income tax returns', ['आयकर रिटर्न']), ('Deemed application and the application form', ['उपयोग']), ('This section of the form', []),
            ('A society for civil society', ['सोसायटी']), ('Our objects and objects of art', ['उद्देश्य']), ('A sub-grant to non-auditors', []),
            ('It opens documents and returns any it receives.', []), ('They must return the money, and it returns the form', []), ('Fees apply to returns', ['रिटर्न']),
            ('That return', ['रिटर्न']), ('He objects to dispute resolution', []), ('Comptroller and Auditor General', []),
        ]:
            self.assertEqual(translation.terms('hi', source), found, source)

    def test_what_bhashini_says_for_a_fixed_term_is_replaced(self):
        for source, said, text in [
            ('Foreign contributions', 'विदेशी योगदानों', 'विदेशी अंशदानों'), ('Due dates of returns', 'विवरणियों की नियत तिथियाँ', 'रिटर्नों की अंतिम तिथियाँ'),
            ('Trustees', 'ट्रस्टियों', 'न्यासियों'), ('An audit', 'ऑडिटर', 'ऑडिटर'),
            ('Foreign money', 'विदेशी योगदान', 'विदेशी योगदान'), ('The return.', 'वापसी।', 'रिटर्न।'), ('Our objects', 'हमारी वस्तुएं', 'हमारी उद्देश्य'), ('Section {1}', 'खंड {1}', 'धारा {1}'),
            # Not when it may stand for another word of the sentence.
            ('Section {1}, clause {2}', 'अनुभाग {1}, खंड {2}', 'धारा {1}, खंड {2}'), ('Section {1}, clause {2}', '{1}, खंड {2}', '{1}, खंड {2}'),
            ('The provision and the proviso', 'प्रावधान और प्रावधान', 'प्रावधान और प्रावधान'),
            ('Another entity than a society', 'कोई अन्य संस्था', 'कोई अन्य संस्था'), ('Apply as application of income', 'आवेदन', 'आवेदन'),
            ('Two objects', 'वस्तु, वस्तु, वस्तु', 'वस्तु, वस्तु, वस्तु'), ('An audit by an auditor', 'ऑडिट ऑडिट', 'ऑडिट ऑडिट'),
        ]:
            self.assertEqual(translation.with_terms('hi', source, said), text)

    def test_a_term_that_is_lost_is_sent_in_hindi_and_the_others_in_english(self):
        self.hindi = lambda source: self.said(source.replace('resolution', 'x'))
        self.assertEqual(translation.translate('hi', ['Trustees pass a resolution.']), {'Trustees pass a resolution.': 'न्यासी शब्द शब्द संकल्प.'})
        self.assertEqual(self.sent, ['Trustees pass a resolution.', 'Trustees pass a संकल्प.'])

    def test_a_changed_term_makes_its_sentences_new(self):
        self.qa.body = 'Ask the trustee. Keep the books.'
        self.qa.save()
        self.translate()
        self.sent.clear()
        pattern, rows = translation.TERMS['hi']
        with patch.dict(translation.TERMS, {'hi': (pattern, [(english, 'ट्रस्टी' if english == 'trustee' else term, others) for english, term, others in rows])}):
            self.assertNotContains(self.page(self.qa), BUTTON)
            self.translate()
        self.assertEqual(self.sent, ['Ask the trustee.'])

    def test_a_related_title_without_a_translation_stays_in_english(self):
        self.item('qa', 'More on FCRA for July 2025', 'more', law_area=self.fcra)
        self.translate('--slugs', 'answer')
        self.assertEqual(self.client.get(self.url(self.qa)).status_code, 200)
        self.assertIn('सवाल-जवाब: More on FCRA for July 2025', self.cards[-1]['sections'][-1]['lines'])

    def test_only_public_records_are_sent(self):
        self.item('qa', 'A draft', 'draft', live=False)
        self.assertIn('4 records', self.translate('--dry-run'))
        self.assertEqual(self.sent, [])
        self.translate()
        self.assertNotIn('A draft', self.sent)
        with self.assertRaisesMessage(CommandError, 'No public record: draft'):
            self.translate('--slugs', 'draft')

    def test_a_service_that_fails_stops_the_command_and_the_key_is_not_printed(self):
        for error, requests in [(HTTPError('https://a.example', 401, 'no', {}, BytesIO()), 1), (TimeoutError(), translation.TRIES)]:
            with self.subTest(error), patch('pattic.translation.urllib.request.OpenerDirector.open', side_effect=error) as opened:
                with self.assertRaisesMessage(CommandError, 'Run the command again') as raised:
                    self.translate()
                self.assertEqual(opened.call_count, requests)
                self.assertNotIn('secret-key', str(raised.exception))
        self.assertEqual(Translation.objects.count(), 0)
        with override_settings(PATTIC_BHASHINI_KEY=''), self.assertRaisesMessage(CommandError, 'PATTIC_BHASHINI_KEY is not set.'):
            self.translate()
