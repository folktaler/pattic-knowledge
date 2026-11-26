from django.urls import path

from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path('grants/', views.grants, name='grants'),
    path('grants/<slug:slug>/', views.grant, name='grant'),
    path('institutions/', views.institutions, name='institutions'),
    path('institutions/<slug:slug>/', views.institution, name='institution'),
    path('fields/', views.fields, name='fields'),
]
