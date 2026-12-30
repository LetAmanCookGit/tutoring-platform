from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.auth.views import LoginView
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    # A browser has one login for all its tabs, so somebody who is logged in must log out before
    # another account can log in. Otherwise the other tabs would silently change account.
    path("accounts/login/", LoginView.as_view(redirect_authenticated_user=True), name="login"),
    path("accounts/", include("django.contrib.auth.urls")),  # login, logout, password reset
    path("i18n/", include("django.conf.urls.i18n")),          # Django's set_language view
    path("", include("core.urls")),
]

if settings.DEBUG:  # serve uploaded resources while developing
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)