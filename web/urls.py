from django.urls import path

from . import api, corrections, exports, mcp, search, views

urlpatterns = [
    path('data.zip', exports.download, name='data-export'),
    path('api/', api.index, name='api-index'),
    path('api/grants/', api.grants, name='api-grants'),
    path('api/grants/<slug:slug>/', api.grant, name='api-grant'),
    path('api/institutions/', api.institutions, name='api-institutions'),
    path('api/institutions/<slug:slug>/', api.institution, name='api-institution'),
    path('api/filters/', api.filters, name='api-filters'),
    path('mcp/', mcp.mcp, name='mcp'),
    path('', views.home, name='home'),
    path('grants/', views.grants, name='grants'),
    path('grants/<slug:org_slug>/<int:pk>/<slug:slug>/', views.grant, name='grant'),
    path('grants/<slug:slug>/corrections/', corrections.submit, {'page': 'grant'}, name='grant-correction'),
    path('institutions/', views.institutions, name='institutions'),
    path('institutions/<slug:slug>/', views.institution, name='institution'),
    path('institutions/<slug:slug>/corrections/', corrections.submit, {'page': 'institution'},
         name='institution-correction'),
    path('calendar/', views.calendar, name='calendar'),
    path('fields/', views.fields, name='fields'),
    path('suggest/', search.suggest, name='suggest'),
]
