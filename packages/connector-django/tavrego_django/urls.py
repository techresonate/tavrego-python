"""Include under your API prefix: path("api/tavrego/", include("tavrego_django.urls")).
Set the Tavrego Application address to https://YOUR-APP/api/tavrego."""
from django.urls import path

from . import views

urlpatterns = [path("connector/<str:endpoint>", views.connector, name="tavrego_connector")]
