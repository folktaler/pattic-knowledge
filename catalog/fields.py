import logging
from functools import cache

from cryptography.fernet import Fernet, InvalidToken
from django import forms
from django.conf import settings
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.forms import SimpleArrayField
from django.db import models
from wagtail.admin.forms.models import register_form_field_override


@cache
def fernet():
    return Fernet(settings.SECRETS_KEY)


class EncryptedField(models.TextField):
    """Plain text in Python, Fernet ciphertext (SECRETS_KEY) in the database. A value that does not decrypt
    with the current key (eg: after the key changes) reads as empty and has to be entered again."""

    def from_db_value(self, value, expression, connection):
        try:
            return fernet().decrypt(value).decode() if value else value
        except InvalidToken:
            logging.getLogger(__name__).warning('%s does not decrypt with SECRETS_KEY; re-enter it.', self.name)
            return ''

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        return fernet().encrypt(value.encode()).decode() if value else value


# Admin forms never send a saved value back to the browser.
register_form_field_override(EncryptedField, override={
    'widget': forms.PasswordInput(render_value=False, attrs={'autocomplete': 'new-password'})})


class ChoiceArrayField(ArrayField):
    """Array of choices from the base field, edited as checkboxes (or another multi-select widget)."""

    def __init__(self, base_field, widget=forms.CheckboxSelectMultiple, **kwargs):
        self.widget = widget
        super().__init__(base_field, **kwargs)

    def formfield(self, **kwargs):
        # Skip ArrayField.formfield (comma-separated text) for a plain multiple-choice field.
        return super(ArrayField, self).formfield(**{
            'form_class': forms.TypedMultipleChoiceField, 'choices': self.base_field.choices,
            'coerce': self.base_field.to_python, 'widget': self.widget, **kwargs})


class LinesFormField(SimpleArrayField):
    """One value per line; blank lines are ignored."""

    def __init__(self, base_field, **kwargs):
        super().__init__(base_field, delimiter='\n', widget=forms.Textarea(attrs={'rows': 3}), **kwargs)

    def to_python(self, value):
        if isinstance(value, str):
            value = '\n'.join(line.strip() for line in value.splitlines() if line.strip())
        return super().to_python(value)


class LinesArrayField(ArrayField):
    """Array of strings edited as one value per line, so values may contain commas."""

    def formfield(self, **kwargs):
        return super().formfield(**{'form_class': LinesFormField, **kwargs})
