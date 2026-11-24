from django import forms
from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.forms import SimpleArrayField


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
