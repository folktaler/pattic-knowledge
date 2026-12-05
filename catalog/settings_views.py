"""Separate adapter controls backed by the existing pipeline settings record."""
from django.urls import reverse
from wagtail.admin.panels import FieldPanel, MultiFieldPanel, ObjectList, TabbedInterface
from wagtail.contrib.settings.views import EditView

from .maintenance import MaintenancePanel
from .models import PipelineSettings, PipelineSettingsForm, adapter_choices


adapter_panels = TabbedInterface([
    ObjectList([
        MultiFieldPanel([FieldPanel(f'{key}_enabled'), FieldPanel(f'{key}_prompt'),
                         FieldPanel(f'{key}_override')], heading=name)
        for key, name in adapter_choices()
    ], heading='Adapters'),
    ObjectList([MaintenancePanel(template='catalog/maintenance.html')], heading='Maintenance'),
], base_form_class=PipelineSettingsForm).bind_to_model(PipelineSettings)


class AdapterSettingsView(EditView):
    def setup(self, request, *args, **kwargs):
        super().setup(request, 'catalog', 'pipelinesettings',
                      pk=PipelineSettings.load(request_or_site=request).pk)

    def get_panel(self):
        return adapter_panels

    def get_edit_url(self):
        return reverse('catalog_adapter_settings')

    def get_page_subtitle(self):
        return 'Adapters'

    def get_success_message(self):
        return 'Adapters updated.'
