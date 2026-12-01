"""Maintenance controls share the scraper's durable queue and permissions."""
from calendar import monthrange
from datetime import date

from django import forms
from django.middleware.csrf import get_token
from django.utils import timezone
from wagtail.admin.panels import HelpPanel
from wagtail.admin.widgets import AdminDateInput


class MaintenanceForm(forms.Form):
    adapters = forms.MultipleChoiceField(widget=forms.CheckboxSelectMultiple(
        attrs={'form': 'maintenance-jobs'}))
    mode = forms.ChoiceField(choices=[('full', 'Fetch and extract'), ('llm', 'LLM only')])

    def __init__(self, *args, enabled, **kwargs):
        from .models import adapter_choices

        super().__init__(*args, **kwargs)
        self.fields['adapters'].choices = [(key, name) for key, name in adapter_choices() if key in enabled]


def history_cutoff():
    today = timezone.localdate()
    year, month = divmod(today.year * 12 + today.month - 1 - 4, 12)
    return date(year, month + 1, min(today.day, monthrange(year, month + 1)[1]))


class HistoryCleanupForm(forms.Form):
    before = forms.DateField(label='Clear jobs, pipelines, and log older than', initial=history_cutoff,
                             widget=AdminDateInput(attrs={'form': 'maintenance-cleanup'}))

    def clean_before(self):
        value = self.cleaned_data['before']
        if value > timezone.localdate():
            raise forms.ValidationError('Choose today or an earlier date.')
        return value


class MaintenancePanel(HelpPanel):
    class BoundPanel(HelpPanel.BoundPanel):
        def is_shown(self):
            return any(self.request.user.has_perm(f'catalog.{permission}') for permission in ('retry_job', 'delete_job'))

        def get_context_data(self, parent_context=None):
            context = super().get_context_data(parent_context)
            context['csrf_token'] = get_token(self.request)
            context['can_retry_jobs'] = self.request.user.has_perm('catalog.retry_job')
            context['can_clear_history'] = self.request.user.has_perm('catalog.delete_job')
            context['cleanup_form'] = HistoryCleanupForm()
            context['maintenance_form'] = MaintenanceForm(enabled=self.instance.adapters)
            return context
