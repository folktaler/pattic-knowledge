import json
import re
from io import BytesIO, StringIO
from unittest.mock import patch
from urllib.error import HTTPError

from django.core.cache import caches
from django.core.management import CommandError, call_command
from django.db import connection
from django.test import RequestFactory, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from . import pdf, public, translation, views
from .choices import KIND_PATHS, Kind, Source, Status
from .languages import HELD
from .models import KnowledgeItem, Translation
from .templatetags.pattic import LANGUAGES
from .test_pdf import MEMORY
from .test_site import SiteTestCase

ENTRY = 'rel="nofollow">हिन्दी</a>'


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
        data = json.loads(request.data)
        sources = [row['source'] for row in data['inputData']['input']]
        language = data['pipelineTasks'][0]['config']['language']['targetLanguage']
        self.sent += sources
        return BytesIO(json.dumps({'pipelineResponse': [{'output': [{'source': source, 'target': self.hindi(source) if language == 'hi' else self.said(source, language)} for source in sources]}]}).encode())

    def said(self, source, language='hi'):
        """The source with the fixed terms of the language and no other English word, as a good translation has it."""
        pattern, rows = translation.TERMS[language]
        return re.sub(r'(?<![<{\w])[A-Za-z]+(?![\w}>])', 'शब्द' if language == 'hi' else translation.LANGUAGES[language]['name'], pattern.sub(lambda match: rows[match.lastindex - 1][1], source))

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
            ('File Form No 10BD and Form No. 10BE', 'File Form number _ and Form number _', ['10BD', '10BE']),
            ('Give the Registration No and PAN No of the donor', 'Give the Registration number and _ number of the donor', ['PAN']),
            ('Under Section 5 no tax applies', 'Under Section 5 no tax applies', []),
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
        self.assertNotContains(self.page(self.qa), ENTRY)
        self.assertEqual(self.client.get(self.url(self.qa)).status_code, 404)
        self.assertIn('4 records are offered, 0 are not', self.translate())
        for item in [self.qa, self.news, self.deadline, self.course]:
            with self.subTest(item.kind):
                page = self.page(item)
                self.assertContains(page, ENTRY)
                self.assertContains(page, f'href="{self.url(item)}"')
                self.assertContains(page, 'Download PDF')
                self.assertContains(page, 'Translated PDF</span>', 1)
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
        for name in [*Kind.labels, *views.STATUS_LABELS.values(), 'Ended', pdf.DISCLAIMER, *(KnowledgeItem(source=source).source_name for source in Source.values), 'PATTIC']:
            self.assertIn(name, labels)
        self.assertEqual(set(views.STATUS_LABELS), set(Status) - {Status.NEEDS_REVIEW})
        concept = self.item('concept', 'What is a corpus?', 'corpus', body='A fund.', applies_to='Trusts', question='Unused')
        self.translate()
        for item in public.with_details(public.items()):
            words = translation.words(['hi'], item)['hi']
            rows = list(public.with_details(public.items()))
            pdf.card(RequestFactory().get('/'), item, 'Current', rows, words)
        self.assertEqual(concept.kind, 'concept')

    def test_the_card_prints_no_text_that_was_not_asked_for(self):
        self.item('concept', 'What is a corpus?', 'corpus', body='A fund.', applies_to='Trusts', law_area=self.gst)
        self.item('qa', 'Approval', 'approval', question='What must we do?', body='- Register')
        self.translate()
        for item in public.with_details(public.items()):
            words = translation.words(['hi'], item)['hi']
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
        self.assertNotContains(self.page(self.qa), ENTRY)
        self.assertContains(self.page(self.news), ENTRY)
        self.assertEqual(self.sent, [])  # A visitor never causes a request.
        self.translate()
        self.assertEqual(self.sent, ['Ask an auditor.'])
        self.assertContains(self.page(self.qa), ENTRY)

    def test_a_record_that_lost_a_number_is_not_offered(self):
        KnowledgeItem.objects.filter(pk=self.qa.pk).update(body='Keep them for 6 years in Form 10BD.')
        self.hindi = lambda source: 'हिन्दी ' + re.sub(r'\b6\b', '8', self.said(source))
        out = self.translate()
        self.assertIn('3 records are offered, 1 are not. 1 sentences failed the check.', out)
        self.assertIn('numbers missing: 6; added: 8', out)
        self.assertNotContains(self.page(self.qa), ENTRY)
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

    def test_only_the_languages_a_record_is_translated_to_are_listed(self):
        self.assertNotContains(self.page(self.qa), 'Translated PDF')
        out = StringIO()
        call_command('translate_records', 'all', '--slugs', 'answer', stdout=out)
        self.assertEqual(re.findall('== (.+)', out.getvalue()), translation.OFFERED)
        page = self.page(self.qa).content.decode()
        self.assertEqual(re.findall(r'hreflang="(\w+)" href="([^"]+)" rel="nofollow">([^<]+)<', page),
                         [(language, f'/answers/answer.{language}.pdf', translation.LANGUAGES[language]['name']) for language in translation.OFFERED])
        self.assertEqual(page.count('Machine translations, made with Bhashini.'), 1)
        self.assertRegex(page, r'<button[^>]+aria-describedby="pdf-languages-note"')  # A screen reader does not read it in the menu.
        self.assertIn('<p id="pdf-languages-note"', page)
        for language in translation.OFFERED:
            self.assertEqual(self.client.get(f'/answers/answer.{language}.pdf').status_code, 200)
            self.assertEqual((self.cards[-1]['lang'], self.cards[-1]['sections'][0]['heading']), (language, translation.LANGUAGES[language]['notice'][0]))
        Translation.objects.filter(language='ml').delete()
        self.assertEqual(self.client.get('/answers/answer.ml.pdf').status_code, 404)
        page = self.page(self.qa)
        self.assertNotContains(page, '.ml.pdf')
        self.assertContains(page, '.ta.pdf')

    def test_a_language_that_is_held_is_not_offered_or_sent(self):
        for language in HELD:  # Their translations are complete.
            out = StringIO()
            call_command('translate_records', language, '--slugs', 'answer', stdout=out)
            self.assertIn('1 records are offered', out.getvalue())
        with patch('pattic.translation.translate', side_effect=lambda language, sources: {source: self.said(source, language) for source in sources}) as sent:
            call_command('translate_records', 'all', stdout=StringIO())
        self.assertEqual({call.args[0] for call in sent.call_args_list}, {*translation.LANGUAGES} - {*HELD})
        page = self.page(self.qa)
        self.assertContains(page, ENTRY)
        for language in HELD:
            self.assertNotContains(page, f'.{language}.pdf')
            self.assertEqual(self.client.get(f'/answers/answer.{language}.pdf').status_code, 404)

    def test_every_language_of_the_menu_has_what_hindi_has(self):
        self.assertEqual({code.split('-')[0]: name for code, name in LANGUAGES if code != 'en'},
                         {language: strings['name'] for language, strings in translation.LANGUAGES.items()})
        hindi = translation.LANGUAGES['hi']
        for language, strings in translation.LANGUAGES.items():
            with self.subTest(language):
                self.assertEqual(strings['labels'].keys(), hindi['labels'].keys())
                self.assertEqual((len(strings['months']), strings['units'].keys()), (12, hindi['units'].keys()))
                self.assertEqual([*strings['answers']], ['Yes.', 'No.'])
                for english, text in strings['labels'].items():
                    self.assertEqual(text.count('{}'), english.count('{}'), english)
                for text in [*strings['notice'], *strings['labels'].values(), *strings['months'], *strings['units'].values(), *strings['answers'].values()]:
                    self.assertNotRegex(text, rf'(?![{strings["letters"]}])[{translation.SCRIPTS}]')
                for name, (term, *_) in strings['terms'].items():
                    self.assertEqual(translation.lost_terms(language, name, term), {})

    def test_the_checks_know_the_words_and_letters_of_every_language(self):
        for language, source, said, wrong in [
            # The term with an ending, a joiner or a hyphen is right. Inside another word it is not.
            ('ml', 'A trustee', 'ട്രസ്റ്റിയുടെ', ''), ('ta', 'The audit', 'தணிக்கையின்', ''), ('bn', 'The audit', 'নিরীক্ষার', ''),
            ('bn', 'A donation', 'দানের', ''), ('bn', 'A donation', 'অনুদানের', 'fixed terms missing: দান'),
            ('sa', 'The tax year', 'कर-वर्षस्य', ''), ('sa', 'The tax year', 'वर्षस्य', 'fixed terms missing: करवर्षम्'),
            ('ta', 'Pay 10', 'செலுத்து', 'numbers missing: 10; added: none'), ('bn', 'Pay the bill', 'बिल দিন', 'letters of another script'),
            ('or', 'Pay the bill', 'bill ଦିଅ', 'not translated'), ('mni', 'Pay the bill', 'ꯕꯤꯜ', ''),
        ]:
            with self.subTest(language, said=said):
                self.assertEqual(translation.problem(language, source, said), wrong)

    def test_a_translation_that_lost_its_not_says_the_opposite_and_fails(self):
        for language, source, good, bad in [
            ('hi', 'Do not delete it.', 'इसे न हटाएँ।', 'इसे हटाएँ। नकद नाम'), ('ne', 'Do not delete it.', 'यसलाई मेटाउनु हुँदैन।', 'यसलाई मेटाउनुहोस्।'),
            ('ne', 'Do not mix it without a record.', 'अभिलेख बिना नमिसाउनुहोस्।', 'अभिलेख बिना मिसाउनुहोस्।'),
            ('ne', 'I did not get it.', 'मैले पाएनँ।', 'मैले नियम पाएँ।'), ('as', 'It is not kept.', 'ইয়াক ৰখা নহয়।', 'নতুন নিয়ম ৰাখে।'),
            ('sa', 'He does not go.', 'सः न गच्छति।', 'सः नियमेन गच्छति।'), ('te', 'It cannot be sent.', 'పంపలేము.', 'పంపవచ్చు.'),
            ('ta', 'It is not automatic.', 'தானாக வருவதல்ல.', 'நல்ல பதில்.'), ('kn', 'Those who do not pay', 'ಪಾವತಿಸದ', 'ಪಾವತಿಸಿದ'),
        ]:
            with self.subTest(language, source=source):
                self.assertEqual(translation.problem(language, source, good), '')
                self.assertEqual(translation.problem(language, source, bad), translation.LOST_NOT)
        for source in ['A not-for-profit company', 'Whether or not it pays', 'It is not only this']:
            self.assertEqual(translation.problem('hi', source, 'शब्द'), '')

    def test_a_common_word_that_looks_like_a_not_does_not_count_as_one(self):
        for language, good, bad in [
            ('hi', 'यह मत है। इसे न हटाएँ।', 'यह मत है। इसे हटाएँ।'), ('as', 'নিয়ম মতে ইয়াক মচিব নালাগে।', 'নিয়ম মতে ইয়াক মচক নেকি।'), ('bn', 'আপনি এটি মুছবেন না।', 'আপনি এটি মুছুন।'),
            ('gu', 'રાજ્ય ના નિયમથી તેને કાઢશો નહીં.', 'રાજ્ય ના નિયમથી તેને કાઢો.'), ('kn', 'ರಾಜ್ಯದ ಎಲ್ಲಾ ದಾಖಲೆ ಅಳಿಸಬಾರದು.', 'ರಾಜ್ಯದ ಎಲ್ಲಾ ದಾಖಲೆ ಅಳಿಸಿ.'),
            ('ml', 'ഇത് അല്ലെങ്കിൽ അത് മായ്ക്കരുത്.', 'ഇത് അല്ലെങ്കിൽ അത് മായ്ക്കുക.'), ('mr', 'हा नकाशा हटवू नका.', 'हा नकाशा हटवा.'), ('or', 'ଏହି ନକଲ ହଟାନ୍ତୁ ନାହିଁ।', 'ଏହି ନକଲ ହଟାନ୍ତୁ।'),
            ('pa', 'ਇਹ ਨਾਂ ਨਾ ਹਟਾਓ।', 'ਇਹ ਨਾਂ ਹਟਾਓ।'), ('te', 'ఈ నమోదు లేదా నగదు తొలగించవద్దు.', 'ఈ నమోదు లేదా నగదు తొలగించండి.'), ('ta', 'சாதாரண சான்றிதழை நீக்க வேண்டாம்.', 'சாதாரண சான்றிதழை நீக்கவும்.'),
            ('ne', 'यो दिन लेनदेन नमेटाउनुहोस्, यो हुँदैन।', 'यो दिन लेनदेन मेटाउनुहोस्।'), ('sa', 'नियमेन एतत् न अपाकुरुत।', 'नियमेन एतत् अपाकुरुत।'), ('mni', 'ꯃꯁꯤ ꯅꯠꯇ꯭ꯔꯒ ꯃꯗꯨ ꯂꯧꯊꯣꯛꯀꯅꯨ꯫', 'ꯃꯁꯤ ꯅꯠꯇ꯭ꯔꯒ ꯃꯗꯨ ꯂꯧꯊꯣꯛꯎ꯫'),
        ]:
            with self.subTest(language):
                self.assertEqual(translation.problem(language, 'Do not delete it.', good), '')
                self.assertEqual(translation.problem(language, 'Do not delete it.', bad), translation.LOST_NOT)

    def test_every_word_for_not_is_counted(self):
        for source, good, bad in [
            ('No fee applies.', 'कोई शुल्क नहीं लगता।', 'कोई शुल्क लगता है।'), ('Neither a trust nor a company pays.', 'न ट्रस्ट न कंपनी देती है।', 'ट्रस्ट और कंपनी देती हैं।'),
            ('None of them pays.', 'उनमें से कोई नहीं देता।', 'उनमें से हर एक देता है।'), ('Pay without delay.', 'बिना देरी के भरें।', 'देरी के साथ भरें।'),
            ('Pay, unless it is closed.', 'भरें, जब तक यह बंद न हो।', 'भरें, यदि यह बंद हो।'),
            ('Do not pay if it is not due.', 'यदि देय नहीं है तो न भरें।', 'यदि देय नहीं है तो भरें।'),
        ]:
            with self.subTest(source):
                self.assertEqual(translation.problem('hi', source, good), '')
                self.assertEqual(translation.problem('hi', source, bad), translation.LOST_NOT)
        for source in ['Pay no later than May', 'Give no more than half', 'See No. {1}', 'Get a No Objection Certificate', 'Is it yes or no', 'Allowed unless', 'Whether or not it pays']:
            self.assertEqual(translation.problem('hi', source, '{1} शब्द' if '{1}' in source else 'शब्द'), '', source)

    def test_a_word_with_two_signs_of_a_not_counts_once(self):
        for language, words in {'ml': 'ഇല്ലാതെ ഇല്ലാത്ത അനുമതിയില്ലാതെ അല്ലാത്ത', 'kn': 'ಇಲ್ಲದಿದ್ದರೆ ಇಲ್ಲದಿರುವ', 'ta': 'அல்லாத அல்லாமல்', 'hi': 'नहीं', 'mni': 'ꯌꯥꯔꯣꯏꯗꯕꯅꯤ'}.items():
            for word in words.split():
                self.assertEqual(translation.negatives(language, word), 1, word)
        self.assertEqual(translation.negatives('ml', 'അനുമതിയില്ലാതെ പണം നൽകരുത്'), 2)
        for language, text in {'ml': 'അനുമതിയില്ലാതെ പണം നൽകാം', 'kn': 'ಅನುಮತಿ ಇಲ್ಲದಿದ್ದರೆ ಪಾವತಿಸಿ', 'ta': 'அனுமதி அல்லாமல் செலுத்தவும்'}.items():
            self.assertEqual(translation.problem(language, 'Do not pay without permission', text), translation.LOST_NOT, language)

    def test_the_word_for_non_profit_and_other_common_words_do_not_hide_a_lost_not(self):
        for language, words in {'ml': 'വില്ലേജ് കൊല്ലം ലാഭേച്ഛയില്ലാത്ത ലാഭേച്ഛയില്ലാതെ', 'kn': 'ಜಾಗದ ಗಿಡದ ಬಲ್ಲ ಲಾಭರಹಿತ', 'te': 'లాభాపేక్షలేని'}.items():
            for word in words.split():
                self.assertEqual(translation.negatives(language, word), 0, word)

    def test_a_term_may_have_the_endings_of_its_language(self):
        for language, endings in {
            'ne': 'हरु हरुको पछि अघि अनुसार सहित देखि', 'bn': 'গণ সমূহ সমূহের সহ', 'mr': 'न्वये विना करिता संबंधी', 'as': 'সমূহৰ বিলাক গণ সহ', 'gu': 'પછી મુજબ સહિત', 'kn': 'ಯಾನುಸಾರ ಸಹಿತ',
            'or': 'ଗଣ ସମୂହ ସହିତ', 'pa': 'ੋਂ ਯੋਗ', 'te': 'నుండి కోసం ప్రకారం',
        }.items():
            for ending in endings.split():
                with self.subTest(language, ending=ending):
                    term = translation.LANGUAGES[language]['terms']['registration'][0]
                    self.assertEqual(translation.problem(language, 'The registration', re.sub(f'[{translation.SILENT}]$', '', term) + ending), '')

    def test_another_word_that_begins_like_a_term_is_not_the_term(self):
        for language, trust in {'as': 'ন্যাসৰ', 'bn': 'ট্রাস্টের', 'gu': 'ટ્રસ્ટના', 'kn': 'ಟ್ರಸ್ಟ್‌ನ', 'ml': 'ട്രസ്റ്റിന്റെ', 'mr': 'ट्रस्टच्या', 'or': 'ଟ୍ରଷ୍ଟର', 'pa': 'ਟਰੱਸਟ', 'te': 'ట్రస్టుకు',
                                'ta': 'அறக்கட்டளையின்', 'ne': 'ट्रस्टको', 'sa': 'न्यासस्य', 'hi': 'न्यास'}.items():
            with self.subTest(language):
                self.assertIn('fixed terms missing', translation.problem(language, 'The trustee', trust))
        for language, source, good, bad in [
            ('bn', 'Form 5', 'ফর্মের 5', 'ফর্মুলা 5'), ('gu', 'Form 5', 'ફોર્મમાં 5', 'ફોર્મેટ 5'), ('te', 'Form 5', 'ఫారంలో 5', 'ఫార్మాట్ 5'), ('or', 'Section 5', 'ଧାରାର 5', 'ଧାରାବାହିକ 5'),
            ('pa', 'An exemption', 'ਛੋਟਾਂ', 'ਛੋਟੇ'), ('ne', 'An exemption', 'छुटको', 'छुट्टै'), ('bn', 'An exemption', 'ছাড়ের', 'ছাড়া'), ('ta', 'The audit', 'தணிக்கையின்', 'தணிக்கையாளரின்'),
            ('mr', 'A donation', 'देणग्यांचे', 'देणगीदाराचे'), ('ml', 'The deductor', 'ഡിഡക്റ്ററുടെ', 'ഡിഡക്റ്റീ'), ('sa', 'A donation', 'दानस्य', 'अनुदानस्य'), ('as', 'A resolution', 'প্ৰস্তাৱৰ', 'প্ৰস্তাৱিত'),
            ('kn', 'A resolution', 'ನಿರ್ಣಯವನ್ನು', 'ನಿರ್ಣಯಿಸಲು'),
        ]:
            with self.subTest(language, bad=bad):
                self.assertEqual(translation.problem(language, source, good), '')
                self.assertIn('fixed terms missing', translation.problem(language, source, bad))

    def test_a_word_is_not_replaced_within_another_word(self):
        # They were "એડવાન્સ ટેક્સવામાં" and "রেজিস্ট্রাররণ".
        for language, source, said, text in [
            ('gu', 'Pay advance tax', 'અગાઉથી કરવામાં', 'અગાઉથી કરવામાં'), ('gu', 'Pay advance tax', 'અગાઉથી કરની', 'એડવાન્સ ટેક્સની'),
            ('bn', 'The registrar', 'নিবন্ধকরণ', 'নিবন্ধকরণ'), ('bn', 'The registrar', 'নিবন্ধকের', 'রেজিস্ট্রারের'),
        ]:
            self.assertEqual(translation.with_terms(language, source, said), text)

    def test_a_do_not_that_is_lost_is_sent_as_you_must_not(self):
        self.hindi = lambda source: 'इसे न हटाएँ।' if source.startswith('You must') else 'इसे हटाएँ।'
        self.assertEqual(translation.translate('hi', ['Do not delete it.']), {'Do not delete it.': 'इसे न हटाएँ।'})
        self.assertEqual(self.sent, ['Do not delete it.', 'You must not delete it.'])

    def test_an_answer_is_put_right_in_the_way_of_its_language(self):
        for language, said, text in [
            ('bn', '১০ দিন', '10 দিন'), ('ne', '१० दिन', '10 दिन'), ('mni', '꯱꯰ ꯅꯨꯃꯤꯠ', '10 ꯅꯨꯃꯤꯠ'), ('or', 'ଦାନ |', 'ଦାନ।'), ('as', "হ 'ব", 'হ’ব'), ('sa', 'अनुभागस्य 8', 'धारायाः 8'),
            ('sa', 'अनुभागस्य ८', 'धारायाः 8'),
        ]:
            self.assertEqual(translation.tidy(language, '', said), text)
        self.assertEqual(translation.tidy('sa', 'In section {1}', 'खण्डे {1}'), 'धारायाम् {1}')
        self.assertEqual(translation.tidy('sa', 'In clause {1}', 'खण्डे {1}'), 'खण्डे {1}')
        self.assertEqual(translation.with_terms('te', 'The trustees', 'ధర్మకర్తలు'), 'ట్రస్టీలు')

    def test_yes_and_no_are_not_sent(self):
        for language, strings in translation.LANGUAGES.items():
            out = translation.Words(language)
            self.assertEqual([out.text('Yes.'), out.text('No.')], [*strings['answers'].values()])
            self.assertEqual(out.missing, set())

    def test_by_and_on_a_date_and_the_end_of_a_sentence(self):
        for language, said, text in [
            ('ne', '{1} द्वारा फाइल गर्नुहोस्.', '30 जुन सम्म फाइल गर्नुहोस्।'), ('ml', '{1} ഫയൽ ചെയ്യുക।', '30 ജൂൺ ഫയൽ ചെയ്യുക.'), ('mni', '{1} ꯅ ꯐꯥꯏꯜ ꯇꯧꯕ.', '30 ꯖꯨꯟ ꯐꯥꯎꯕ ꯐꯥꯏꯜ ꯇꯧꯕ꯫'),
        ]:
            words = translation.Words(language)
            words.known = {'File by {1}.': said}
            self.assertEqual(words.text('File by 30 June.'), text)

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
            self.assertNotContains(self.page(self.qa), ENTRY)
            self.translate()
        self.assertEqual(self.sent, ['Ask the trustee.'])

    def test_a_sentence_that_failed_is_sent_again_once_the_checks_change(self):
        self.qa.body = 'Do not keep the books.'
        self.qa.save()
        self.hindi = lambda source: 'शब्द' if 'keep' in source else f'हिन्दी {self.said(source)}'
        self.assertIn('1 are not', self.translate())
        self.sent.clear()
        out = self.translate()
        self.assertIn(' 0 to send', out)
        self.assertIn(translation.LOST_NOT, out)
        self.assertEqual(self.sent, [])
        self.hindi = lambda source: 'न शब्द' if 'keep' in source else f'हिन्दी {self.said(source)}'
        with patch.dict(translation.CHECKS, {'hi': 'changed'}):
            self.assertIn('0 are not', self.translate())
            self.assertEqual(self.sent, ['Do not keep the books.'])
            self.assertEqual(Translation.objects.filter(source='Do not keep the books.').count(), 1)
            self.assertContains(self.page(self.qa), ENTRY)

    def test_a_kept_translation_that_fails_a_new_check_is_sent_again(self):
        self.translate()
        source = 'Can a trust use {1} funds abroad?'
        self.assertEqual(Translation.objects.filter(source=source).update(text='bad'), 1)
        self.sent.clear()
        self.assertIn('0 are not', self.translate())
        self.assertEqual(self.sent, [source])

    def test_a_record_page_checks_the_translations_once(self):
        call_command('translate_records', 'all', '--slugs', 'answer', stdout=StringIO())
        first = self.page(self.qa)
        with patch('pattic.translation.problem') as problem, patch('pattic.pdf.card', wraps=pdf.card) as card, CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.page(self.qa).context['translated_pdfs'], first.context['translated_pdfs'])
        problem.assert_not_called()
        self.assertEqual(card.call_count, 1)  # The English one.
        self.assertEqual([query['sql'] for query in queries if '"source"' in query['sql'] and 'pattic_translation' in query['sql']], [])

    def test_a_pdf_that_the_service_refuses_is_no_longer_listed(self):
        self.translate()
        self.assertContains(self.page(self.qa), ENTRY)
        with patch('pattic.pdf.lay_out', side_effect=pdf.PdfError('422', refused=True)):
            self.assertEqual(self.client.get(self.url(self.qa)).status_code, 404)
        self.assertNotContains(self.page(self.qa), ENTRY)
        with patch('pattic.pdf.VERSION', 'another'):  # The refusal was for the card as it was.
            self.assertContains(self.page(self.qa), ENTRY)

    def test_it_stops_between_requests_when_its_time_is_over_and_reads_on_later(self):
        with patch('pattic.translation.BATCH', 1), patch('pattic.management.commands.translate_records.time') as clock:
            clock.monotonic.side_effect = [0, 1, 5, 10, *[11] * 50]  # When it starts, then before each request.
            out = self.translate('--seconds', '10')
        sent = Translation.objects.filter(language='hi').count()
        self.assertEqual((sent, len(self.sent)), (2, 2))
        left = int(re.search(r'Out of time\. Left for the next run: (\d+) sentences', out)[1])
        self.assertGreater(left, 0)
        self.assertNotIn('are offered', out)
        self.sent = []
        self.assertIn('are offered', self.translate('--seconds', '1000'))
        self.assertEqual(Translation.objects.filter(language='hi').count(), sent + left)

    def test_one_language_that_fails_does_not_stop_the_others(self):
        def translate(language, sources):
            if language == 'bn':
                raise translation.TranslationError('no answer')
            return {source: self.said(source, language) for source in sources}
        out = StringIO()
        with patch('pattic.translation.translate', side_effect=translate), self.assertRaisesMessage(CommandError, 'Bhashini: bn: no answer.'):
            call_command('translate_records', 'all', stdout=out)
        self.assertEqual(re.findall('== (.+)', out.getvalue()), translation.OFFERED)
        self.assertEqual({*Translation.objects.values_list('language', flat=True)}, {*translation.OFFERED} - {'bn'})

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
