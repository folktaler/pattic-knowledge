from django.contrib.auth.decorators import permission_required
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST
from wagtail.admin import messages

from .models import Suggestion


@require_POST
@permission_required('catalog.delete_suggestion', raise_exception=True)
def clear(request, pk):
    get_object_or_404(Suggestion, pk=pk).delete()
    messages.success(request, 'Suggestion cleared.')
    return redirect('wagtailsnippets_catalog_suggestion:list')
