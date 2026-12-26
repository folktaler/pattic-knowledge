from wagtail.admin.ui.tables import Column, UpdatedAtColumn
from wagtail.snippets.models import register_snippet
from wagtail.snippets.views.snippets import SnippetViewSet, SnippetViewSetGroup

from .models import KnowledgeItem, LawArea


class KnowledgeItemViewSet(SnippetViewSet):
    model = KnowledgeItem
    icon = 'doc-full'
    # Law area is not sortable: search results cannot be ordered by a related record.
    list_display = ['title', 'kind', 'status', Column('law_area', label='Law area'), 'source', 'source_review_required',
                    UpdatedAtColumn()]
    list_filter = ['kind', 'status', 'law_area', 'source', 'source_review_required', 'live', 'has_unpublished_changes']
    list_select_related = ['law_area']


class LawAreaViewSet(SnippetViewSet):
    model = LawArea
    icon = 'folder-open-inverse'
    list_display = ['name', 'slug']


class KnowledgeViewSetGroup(SnippetViewSetGroup):
    menu_label = 'Knowledge'
    menu_icon = 'doc-full'
    menu_order = 90
    items = (KnowledgeItemViewSet, LawAreaViewSet)


register_snippet(KnowledgeViewSetGroup)
