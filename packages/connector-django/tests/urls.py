from django.urls import include, path

from tavrego_django.delegation import issue

urlpatterns = [path("api/tavrego/", include("tavrego_django.urls")), path("tavrego/delegation", issue)]
