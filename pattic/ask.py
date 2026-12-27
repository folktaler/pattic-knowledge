"""The form on the Ask a question page, for the Wagtail form builder: placeholders, a longest length, and Cloudflare's check."""
import re

from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from wagtail.contrib.forms.forms import BaseForm, FormBuilder

from . import newsletter

LONGEST = 10_000  # Characters in a field of several lines. The others have a limit already.
# Control characters and the few others that XML cannot hold. One of them would stop the XLSX export of all questions.
NOT_XML = re.compile(r'[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]')
TOKEN = 'cf-turnstile-response'
WORDS = {'check': 'Security check failed. Try again.', 'failed': 'That did not go through. Trying again is safe.'}


class QuestionForm(BaseForm):
    def __init__(self, data=None, *args, **kwargs):
        if data is not None:
            data = data.copy()
            for name, values in list(data.lists()):
                data.setlist(name, [NOT_XML.sub('', value) for value in values])
        super().__init__(data, *args, **kwargs)

    def clean(self):
        # A token works once, so it is not used up on a form that comes back anyway.
        if not self.errors and (wrong := newsletter.check(self.data.get(TOKEN, ''))):
            raise ValidationError(WORDS[wrong])
        return super().clean()


class QuestionFormBuilder(FormBuilder):
    def create_multiline_field(self, field, options):
        # Not max_length: the browser would then cut off a longer text without a word.
        return super().create_multiline_field(field, {**options, 'validators': [MaxLengthValidator(LONGEST)]})

    @property
    def formfields(self):
        found = super().formfields
        for field, shown in zip(self.fields, found.values()):
            shown.widget.attrs['placeholder'] = field.placeholder
        return found

    def get_form_class(self):
        return type('WagtailForm', (QuestionForm,), self.formfields)
