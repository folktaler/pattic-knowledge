from django.urls import path

from . import views

urlpatterns = [
    path('', views.home, name='home'),
    path('grants/', views.grants, name='grants'),
    path('grants/<slug:slug>/', views.grant, name='grant'),
    path('funders/', views.funders, name='funders'),
    path('funders/<slug:slug>/', views.funder, name='funder'),
    path('subjects/', views.subjects, name='subjects'),
]
