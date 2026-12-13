from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("accounts/", include("django.contrib.auth.urls")),  # login, logout, password reset
    path("i18n/", include("django.conf.urls.i18n")),          # Django's set_language view
    path("", include("core.urls")),
]

if settings.DEBUG:  # serve uploaded resources while developing
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)