from django.urls import path

from . import views

app_name = "analytics"

urlpatterns = [
    path("", views.reports, name="reports"),
    path("annual/", views.annual, name="annual"),
]
