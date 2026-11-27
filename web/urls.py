from django.urls import path

from . import corrections, search, views

urlpatterns = [
    path('', views.home, name='home'),
    path('grants/', views.grants, name='grants'),
    path('grants/<slug:slug>/', views.grant, name='grant'),
    path('grants/<slug:slug>/corrections/', corrections.submit, {'page': 'grant'}, name='grant-correction'),
    path('institutions/', views.institutions, name='institutions'),
    path('institutions/<slug:slug>/', views.institution, name='institution'),
    path('institutions/<slug:slug>/corrections/', corrections.submit, {'page': 'institution'},
         name='institution-correction'),
    path('fields/', views.fields, name='fields'),
    path('suggest/', search.suggest, name='suggest'),
]
