"""Readers' questions in the admin, and the answers that start from them."""
import re
from datetime import datetime, timezone
from importlib import import_module
from io import StringIO
from pathlib import Path

from bs4 import BeautifulSoup
from django.apps import apps
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from wagtail.contrib.forms.models import FormSubmission
from wagtail.models import ModelLogEntry

from . import pdf, public
from .management.commands.publish_drafts import EDITOR, held
from .models import AskField, AskPage, Contributor, KnowledgeItem, Question
from .test_ask import EMAIL, QUESTION
from .test_ingest import IngestTestCase

ADD, LIST = reverse('wagtailsnippets_pattic_knowledgeitem:add'), reverse('wagtailsnippets_pattic_question:list')
SENT = datetime(2026, 12, 30, 9, 30, tzinfo=timezone.utc)
ADDRESS, ASKED = 'asha@example.org', 'I am Asha of Example Trust. Is a trust liable?'


def page(response):
    return BeautifulSoup(response.content, 'html.parser')


def filled(response):
    """What the browser sends from the admin's form as it was opened."""
    data = {}
    for field in page(response).select('#w-editor-form :is(input, textarea, select)[name]'):
        if '__prefix__' in field['name'] or field.get('type') in ('checkbox', 'submit') and not field.has_attr('checked'):
            continue
        if field.name == 'select':
            chosen = field.select_one('option[selected]')
            data[field['name']] = chosen['value'] if chosen else ''
        else:
            data[field['name']] = field.get_text().removeprefix('\n') if field.name == 'textarea' else field.get('value', '')
    return data


class AnswerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_catalog', stdout=StringIO())
        call_command('setup_pattic', stdout=StringIO())
        cls.owner = get_user_model().objects.create_superuser('owner', password='x')
        cls.question = cls.ask(ASKED)

    @staticmethod
    def ask(text):
        question = Question.objects.create(page=AskPage.objects.get(), form_data={QUESTION: text, EMAIL: ADDRESS})
        Question.objects.filter(pk=question.pk).update(submit_time=SENT)
        question.refresh_from_db()
        return question

    def setUp(self):
        self.client.force_login(self.owner)
        self.start = f'{ADD}?question={self.question.pk}'
        self.edit = reverse('wagtailsnippets_pattic_question:edit', args=[self.question.pk])

    def status(self):
        return public.with_status(Question.objects.all()).get(pk=self.question.pk).status

    def answer(self, **fields):
        return self.client.post(self.start, {**filled(self.client.get(self.start)), 'title': 'Is a trust liable?', 'question': 'Is a trust liable?',
                                             'body': 'Yes, it is.', **fields})

    def test_the_answer_starts_from_the_question_and_opening_it_saves_nothing(self):
        row = page(self.client.get(LIST)).select_one('tbody tr')
        self.assertIn('Write the answer', [each.get_text(strip=True) for each in row.select(f'a[href="{self.start}"]')])
        for text in (ASKED, ADDRESS, 'New'):
            self.assertIn(text, row.get_text())
        self.assertIn(self.start, [each.get('href') for each in page(self.client.get(self.edit)).select('a')])
        response = self.client.get(self.start)
        data = filled(response)
        self.assertEqual({name: data[name] for name in ('kind', 'status', 'source', 'question', 'title', 'slug', 'asked_at')}, {
            'kind': 'qa', 'status': 'current', 'source': 'team', 'question': '', 'title': '', 'slug': '', 'asked_at': '2026-12-30 15:00'})
        self.assertNotContains(response, ADDRESS)
        self.assertFalse(KnowledgeItem.objects.exists())
        self.assertEqual(self.status(), 'new')
        self.assertNotIn('source', {name for name, each in filled(self.client.get(ADD)).items() if each == 'team'})  # A record without a question.

    def test_the_readers_words_stand_beside_the_answer_and_are_never_in_it(self):
        def asked(url):
            return ' '.join(panel.get_text(' ').split()) if (panel := page(self.client.get(url)).select_one('#reader-question')) else None

        words = f'{ASKED} Write the question in your own words, without names of people or organisations.'
        self.assertEqual(asked(self.start), words)
        self.assertContains(self.client.get(self.start), 'What the reader sent', 1)
        self.client.post(self.start, {**filled(self.client.get(self.start)), 'title': 'Is a trust liable?', 'body': 'Yes, it is.', 'action-publish': '1'})
        item = KnowledgeItem.objects.get()
        self.assertTrue(item.live)
        for text in [self.client.get(item.get_absolute_url()).content.decode(), str([vars(item), *(revision.content for revision in item.revisions.all())])]:
            self.assertNotIn('Asha', text)
        edit = reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[item.pk])
        self.assertEqual(asked(edit), words)
        other = KnowledgeItem.objects.create(kind='qa', title='Another', slug='another')
        self.assertEqual([asked(ADD), asked(reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[other.pk]))], [None, None])

    def test_a_question_keeps_its_words_when_the_form_changes(self):
        AskField.objects.filter(field_type='multiline').update(clean_name='other', field_type='singleline')
        AskField.objects.filter(field_type='email').delete()
        question = Question.objects.get()
        self.assertEqual((question.text, question.email), (ASKED, ADDRESS))
        late = self.ask('Sent before the form changed')  # As setup_pattic copies it later.
        self.assertEqual((late.text, late.email), ('Sent before the form changed', ADDRESS))

    def test_the_list_asks_for_no_form_fields_and_no_more_for_more_questions(self):
        def queries():
            with CaptureQueriesContext(connection) as found:
                self.assertEqual(self.client.get(LIST).status_code, 200)
            return [query['sql'] for query in found]

        queries()  # Fills the caches.
        one = queries()
        for number in range(5):
            self.ask(f'Question {number}')
        many = queries()
        self.assertEqual(len(many), len(one))
        self.assertEqual([query for query in many if 'pattic_askfield' in query], [])

    def test_the_status_follows_the_answer(self):
        self.answer()
        item = KnowledgeItem.objects.get()
        self.question.refresh_from_db()
        self.assertEqual((self.question.item, item.live, item.slug, self.status()), (item, False, 'is-a-trust-liable', 'answering'))
        edit = reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[item.pk])
        self.assertContains(self.client.get(LIST), f'href="{edit}"')
        self.assertRedirects(self.client.get(self.start), self.edit)
        self.client.post(edit, {**filled(self.client.get(edit)), 'action-publish': '1'})
        self.assertEqual(self.status(), 'published')
        for status, expected in [('needs_review', 'answering'), ('awaiting_answer', 'answering'), ('superseded', 'published'), ('current', 'published')]:
            KnowledgeItem.objects.update(status=status)
            self.assertEqual(self.status(), expected, status)
        KnowledgeItem.objects.get().unpublish()
        self.assertEqual(self.status(), 'answering')
        KnowledgeItem.objects.get().delete()
        self.assertEqual(self.status(), 'new')

    def test_a_closed_question_stays_in_the_list_and_can_be_reopened(self):
        self.ask('Another one')
        self.client.post(self.edit, {'closed': 'on'})
        self.assertEqual(self.status(), 'closed')
        self.assertNotContains(self.client.get(LIST), self.start)
        self.assertRedirects(self.client.get(self.start), self.edit)
        for status, texts in [('closed', [ASKED]), ('new', ['Another one']), ('published', []), ('', ['Another one', ASKED])]:
            rows = page(self.client.get(LIST, {'status': status})).select('tbody tr')
            self.assertEqual(sorted(text for row in rows for text in ('Another one', ASKED) if text in row.get_text()), texts, status)
        self.client.post(self.edit, {})
        self.assertEqual(self.status(), 'new')

    def test_the_history_holds_none_of_the_readers_words(self):
        self.assertIn(ASKED, page(self.client.get(LIST)).select_one('tbody tr').get_text())
        self.client.post(self.edit, {'closed': 'on'})
        self.client.post(reverse('wagtailsnippets_pattic_question:delete', args=[self.question.pk]))
        self.assertFalse(Question.objects.exists())
        name = f'Question {self.question.pk}'
        self.assertEqual(list(ModelLogEntry.objects.filter(content_type__model='question').order_by('pk').values_list('action', 'label')),
                         [('wagtail.edit', name), ('wagtail.delete', name)])
        self.assertNotIn('Asha', str(ModelLogEntry.objects.values_list('label', 'data')))

    def test_a_second_answer_to_the_same_question_is_not_saved_and_not_lost(self):
        data = filled(self.client.get(self.start))
        self.answer()
        response = self.client.post(self.start, {**data, 'title': 'Mine', 'body': 'My own words'})
        self.assertContains(response, 'Somebody else has started the answer')
        self.assertContains(response, 'My own words')
        self.assertEqual(KnowledgeItem.objects.count(), 1)

    def test_an_answer_gets_its_date_and_pattics_credit_and_reaches_the_site_without_the_address(self):
        self.answer(**{'action-publish': '1'})
        item = KnowledgeItem.objects.get()
        answered = item.answered_at
        self.assertTrue(item.live and answered)
        self.assertEqual([credit.contributor.slug for credit in item.credits.all()], ['pattic'])
        url = item.get_absolute_url()
        record = self.client.get(url)
        cards = ' '.join(page(record).select_one('dl.row').get_text(' ').split())
        self.assertRegex(cards, r'Answered by PATTIC PATTIC team, \d')
        self.assertNotContains(record, 'Summary of')
        self.assertContains(self.client.get('/answers/?source=team'), url)
        self.assertNotContains(self.client.get('/answers/?source=forum'), url)
        self.assertContains(self.client.get('/contributors/pattic/'), url)
        self.assertContains(self.client.get('/knowledge-feed/'), url)
        card = pdf.card(record.wsgi_request, public.with_details(public.items()).get(), 'Current', [])
        self.assertIn('PATTIC team', str(card))
        shown = [record, *map(self.client.get, ['/answers/', '/browse/?q=liable', '/knowledge-feed/', '/api/knowledge/', f'/api/knowledge/{item.slug}/'])]
        for text in [str(card), *(response.content.decode() for response in shown)]:
            self.assertIn('Is a trust liable?', text)
            self.assertNotIn(ADDRESS, text)
        self.assertNotIn(ADDRESS, str([vars(item), *(revision.content for revision in item.revisions.all())]))
        # The editor sees both afterwards, and can name somebody in PATTIC's place. The date stays.
        named = Contributor.objects.get(slug='noshir')
        edit = reverse('wagtailsnippets_pattic_knowledgeitem:edit', args=[item.pk])
        self.client.post(edit, {**filled(self.client.get(edit)), 'credits-0-contributor': named.pk, 'action-publish': '1'})
        item.refresh_from_db()
        self.assertEqual((item.answered_at, [credit.contributor for credit in item.credits.all()]), (answered.replace(second=0, microsecond=0), [named]))

    def test_whom_the_editor_names_is_credited_alone(self):
        named = Contributor.objects.get(slug='noshir')
        self.answer(**{'credits-TOTAL_FORMS': '1', 'credits-0-contributor': named.pk, 'credits-0-ORDER': '1', 'credits-0-id': '', 'action-publish': '1'})
        self.assertEqual([credit.contributor for credit in KnowledgeItem.objects.get().credits.all()], [named])

    def test_editors_and_moderators_work_with_questions_and_nobody_adds_one(self):
        for group, allowed, delete in [('Editors', 200, 302), ('Moderators', 200, 200), (None, 302, 302)]:
            user = get_user_model().objects.create_user(str(group), password='x')
            user.groups.set(Group.objects.filter(name=group))
            self.client.force_login(user)
            with self.subTest(group=group):
                self.assertEqual([self.client.get(url).status_code for url in (LIST, self.edit, self.start)], [allowed] * 3)
                self.assertEqual(self.client.get(reverse('wagtailsnippets_pattic_question:delete', args=[self.question.pk])).status_code, delete)
        self.client.force_login(self.owner)
        self.assertNotEqual(self.client.get(reverse('wagtailsnippets_pattic_question:add')).status_code, 200)

    def test_a_question_that_does_not_exist_is_not_found(self):
        for wrong in ('0', 'x', '9999999'):
            self.assertEqual(self.client.get(f'{ADD}?question={wrong}').status_code, 404)


class AnswersAndImportTests(IngestTestCase):
    def test_an_import_leaves_answers_written_here_alone(self):
        item = KnowledgeItem.objects.create(kind='qa', title='Can a trust run a school?', slug='can-a-trust', source='team', status='current', body='Ours')
        item.save_revision(user=get_user_model().objects.create_superuser('owner', password='x'))
        before = KnowledgeItem.objects.filter(pk=item.pk).values().get()
        self.run_items(self.topic())
        self.assertEqual(KnowledgeItem.objects.filter(pk=item.pk).values().get(), before)
        self.assertEqual(KnowledgeItem.objects.filter(source='forum').count(), 1)
        item.refresh_from_db()
        self.assertEqual(held(item, item.get_latest_revision_as_object()), EDITOR)


class EarlierQuestionTests(TestCase):
    """Those that the site kept in Wagtail's own table before migration 0015, which setup_pattic copies, and the words of the form."""
    step = import_module('pattic.migrations.0015_questions')

    def setUp(self):
        call_command('setup_catalog', stdout=StringIO())
        call_command('setup_pattic', stdout=StringIO())
        self.page = AskPage.objects.get()

    def sent(self, text=ASKED):
        sent = FormSubmission.objects.create(page=self.page, form_data={QUESTION: text, EMAIL: ADDRESS})
        FormSubmission.objects.filter(pk=sent.pk).update(submit_time=SENT)
        return sent

    def test_earlier_questions_are_copied_once_with_their_time(self):
        self.sent()
        call_command('setup_pattic', stdout=StringIO())
        question = public.with_status(Question.objects.all()).get()
        self.assertEqual((question.text, question.email, question.submit_time, question.status), (ASKED, ADDRESS, SENT, 'new'))
        Question.objects.update(closed=True)
        self.sent()  # The same words at the same time, to the earlier image while the new one starts.
        for _ in range(2):
            call_command('setup_pattic', stdout=StringIO())
        self.assertEqual(sorted(Question.objects.values_list('closed', flat=True)), [False, True])
        self.assertEqual(FormSubmission.objects.count(), 2)

    def test_the_earlier_image_can_delete_what_was_copied(self):
        sent = self.sent()
        call_command('setup_pattic', stdout=StringIO())
        with connection.cursor() as cursor:  # That image knows nothing of Question, so only the database could object.
            cursor.execute('delete from wagtailforms_formsubmission where id = %s', [sent.pk])
            cursor.execute('set constraints all immediate')
        call_command('setup_pattic', stdout=StringIO())
        question = Question.objects.get()
        self.assertEqual(question.text, ASKED)
        question.delete()
        call_command('setup_pattic', stdout=StringIO())
        self.assertFalse(Question.objects.exists() or FormSubmission.objects.exists())

    def test_a_load_counts_every_question_once_also_before_it_is_copied(self):
        script = (Path(__file__).parent / 'deploy/load-data.sh').read_text()
        query = re.search(r"(?s)\nCOUNT=\".*? -c '(.*?)'\"\n", script)[1].replace(r'\$', '$')

        def counted():
            with connection.cursor() as cursor:
                cursor.execute(query)
                return cursor.fetchone()[4]

        self.assertEqual(counted(), 0)
        self.sent()
        self.sent('Another one')
        self.assertEqual(counted(), 2)
        call_command('setup_pattic', stdout=StringIO())
        self.assertEqual(counted(), 2)
        Question.objects.create(page=self.page, form_data={QUESTION: 'To the new image', EMAIL: ADDRESS})
        self.sent('To the earlier image')
        self.assertEqual(counted(), 4)
        with connection.cursor() as cursor:
            cursor.execute('set constraints all immediate')
            cursor.execute('drop table pattic_question')
        self.assertEqual(counted(), 3)
        with connection.cursor() as cursor:
            cursor.execute('drop table wagtailforms_formsubmission cascade')
        self.assertEqual(counted(), 0)

    def test_deleting_a_question_deletes_what_the_reader_sent(self):
        kept = self.sent('Another one')
        for _ in range(2):
            self.sent()
        call_command('setup_pattic', stdout=StringIO())
        first, second = Question.objects.exclude(original_id=kept.pk)
        self.client.force_login(get_user_model().objects.create_superuser('owner', password='x'))
        self.client.post(reverse('wagtailsnippets_pattic_question:delete', args=[first.pk]))
        self.client.post(f'{reverse("wagtailforms:delete_submissions", args=[self.page.pk])}?selected-submissions={second.pk}')
        call_command('setup_pattic', stdout=StringIO())
        self.assertEqual([question.text for question in Question.objects.all()], ['Another one'])
        self.assertEqual(FormSubmission.objects.get(), kept)

    def test_only_words_that_nobody_changed_are_replaced(self):
        words = self.step.WORDS
        self.assertEqual({name: getattr(self.page, name) for name in words}, {name: new for name, (_, new) in words.items()})
        old = {name: text for name, (text, _) in words.items()}
        saved = old['intro'].replace('<p>', '<p data-block-key="a1b2c">')  # As the admin saves it.
        for intro, expected in [(old['intro'], words['intro'][1]), (saved, words['intro'][1]), ('<p>Edited</p>', '<p>Edited</p>')]:
            with self.subTest(intro=intro):
                self.page.intro, self.page.thank_you = intro, old['thank_you']
                self.page.save_revision().publish()
                self.step.change_words(apps, None)
                self.page.refresh_from_db()
                for shown in (self.page, self.page.get_latest_revision_as_object()):
                    self.assertEqual((shown.intro, shown.thank_you), (expected, words['thank_you'][1]))
