"""Lending's URLs."""

from django.urls import path

from lending import views

urlpatterns = [
    path("titles/<str:isbn>", views.title),
    path("holds/<str:isbn>", views.hold),
]
