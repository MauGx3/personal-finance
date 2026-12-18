"""Root URL configuration."""

from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("login/", auth_views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("api/", include("apps.api.urls")),
    path("import/", include("apps.importers.urls")),
    path("assets/", include("apps.assets.urls")),
    path("reports/", include("apps.analytics.urls")),
    path("watchlist/", include("apps.tracking.urls")),
    path("", include("apps.portfolios.urls")),
    path("", include("apps.core.urls")),
]
