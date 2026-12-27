"""The form on the Ask a question page, for the Wagtail form builder: placeholders, a longest length, and Cloudflare's check."""
from django.core.exceptions import ValidationError
from django.core.validators import MaxLengthValidator
from wagtail.contrib.forms.forms import BaseForm, FormBuilder

from . import newsletter

LONGEST = 10_000  # Characters in a field of several lines. The others have a limit already.
TOKEN = 'cf-turnstile-response'
WORDS = {'check': 'Security check failed. Try again.', 'failed': 'That did not go through. Trying again is safe.'}


class QuestionForm(BaseForm):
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
