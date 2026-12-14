from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from lifetracker.api.main import api
from lifetracker.core.app_icon import app_icon
from lifetracker.core.health import healthz
from lifetracker.core.web_manifest import web_manifest

urlpatterns = [
    # There's no non-admin site yet, so send the root URL to the admin. Temporary
    # (302) rather than permanent, so browsers don't cache it once there is one.
    path("", RedirectView.as_view(pattern_name="admin:index"), name="root"),
    path(
        "google_sso/",
        include("lifetracker.google_sso_urls"),
    ),
    path("admin/", admin.site.urls),
    # The REST API (see api/main.py); core/api_tokens.py's API_PATH_PREFIX
    # must match.
    path("api/v1/", api.urls),
    # Unauthenticated, for CI's post-deploy check (see core/health.py).
    path("healthz/", healthz, name="healthz"),
    # Unauthenticated, as browsers fetch it without cookies (see
    # core/web_manifest.py).
    path("manifest.webmanifest", web_manifest, name="web_manifest"),
    # Unauthenticated likewise: the uploaded app icon (see core/app_icon.py).
    path("app-icon.png", app_icon, name="app_icon"),
]
