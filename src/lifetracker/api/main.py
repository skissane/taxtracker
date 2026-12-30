"""The Ninja API, with each module's router, served at ``/api/v1/``.

Its OpenAPI schema is at ``/api/v1/openapi.json`` and Swagger UI at
``/api/v1/docs`` (Ninja's bundled copy, from static files), both for logged-in
superusers only, like the API itself.
"""

from django.contrib.auth.decorators import user_passes_test
from django.urls import reverse_lazy
from ninja import NinjaAPI

from lifetracker.core.api import router as core_router
from lifetracker.core.api_tokens import API_AUTH
from lifetracker.mailtracker.api import router as mailtracker_router
from lifetracker.tasktracker.api import router as tasktracker_router
from lifetracker.taxtracker.api import router as taxtracker_router

api = NinjaAPI(
    title="Life Tracker API",
    version="1",
    description="Read-only for now (issue #46). Authenticate with an API token as `Authorization: Bearer <token>`.",
    auth=API_AUTH,
    urls_namespace="api",
    docs_decorator=user_passes_test(
        lambda user: user.is_active and user.is_superuser, login_url=reverse_lazy("admin:login")
    ),
)
# Core is the shared infrastructure, not a module, so its paths have no prefix.
api.add_router("/", core_router)
api.add_router("/taxtracker/", taxtracker_router)
api.add_router("/tasktracker/", tasktracker_router)
api.add_router("/mailtracker/", mailtracker_router)
