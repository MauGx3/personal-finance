"""URLConf used only by the dividends tests."""

from django.contrib import admin
from django.urls import include
from django.urls import path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", include("personal_finance.dividends.urls")),
]
