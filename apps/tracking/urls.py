from django.urls import path

from . import views

app_name = "tracking"

urlpatterns = [
    path("", views.watchlist, name="watchlist"),
    path("add/", views.watch_add, name="watch-add"),
    path("<int:pk>/remove/", views.watch_remove, name="watch-remove"),
    path("alerts/add/", views.alert_add, name="alert-add"),
    path("alerts/<int:pk>/delete/", views.alert_delete, name="alert-delete"),
    path("alerts/<int:pk>/rearm/", views.alert_rearm, name="alert-rearm"),
    path("sync/", views.sync, name="sync"),
]
