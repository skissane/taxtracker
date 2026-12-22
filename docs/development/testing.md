# Tests and type checking

This describes where tests go, how they run, and the mypy and warnings settings they must pass.
Read it before you add a test file, a script, or a type annotation that mypy rejects.

## Test layout

Tests live outside `src/`, in a top-level `tests/` tree mirroring the package layout (`tests/core/`, `tests/taxtracker/`, `tests/tasktracker/`, `tests/cli/`, with tests of `src/lifetracker/`'s own modules, such as `settings.py`, directly in `tests/`), each importing the code under test via absolute `lifetracker.*` imports.
Aim for one test file per source file, named `test_<module>.py` after the module it tests (e.g. `tests/core/test_backup.py` for `core/backup.py`), as a guideline rather than an absolute rule.
A management command's tests go in the file of the module it wraps (e.g. `cloud_backup`'s in `test_backup.py`), and a page in `core/admin_views.py` is tested with its feature (e.g. the Uptime pages in `test_uptime_log.py`), as that module is a collection of unrelated pages.
Other exceptions are fine where they read better: `tests/core/test_envoy.py` covers `envoy_config.py`, its command and `envoy/envoy.yaml` together, and `tests/test_docker_entrypoint.py` tests `docker-entrypoint.sh`.
`tests/scripts/test_main_guards.py` (ported from exolot) runs every script's `if __name__ == "__main__":` block with `runpy`, with arguments that need no network and change nothing, so coverage measures them and a guard that drops `main()`'s exit code fails; add a case there when you add a script.
A helper that tests in several files need lives in the file of the tests it belongs with, and the others import it (e.g. `tests/core/test_jwt_auth.py`'s `_decode_jwt`), or, if it belongs with none of them in particular, in a helper module not named like a test file (e.g. `tests/core/client_ip_helpers.py`); never import a `TestCase` that has tests from another file, as pytest would then run them twice.
`tests/scripts/` likewise has one `test_<script>.py` per script in `scripts/` (only `check_deploy.py`, now that repoutils has the rest; see [repoutils](repoutils.md#repoutils)), testing it via `scripts.*` imports, e.g. `from scripts.check_deploy import main`.
`scripts/` has no `__init__.py`; it resolves as an implicit namespace package from the repo root, which both pytest and `manage.py test` put on `sys.path`.
(Importing by bare module name with `scripts` on `pytest`'s `pythonpath` also works at runtime, but Pylance can't resolve it.)
Coverage measures `scripts` alongside `src/lifetracker`, with branch coverage on (`[tool.coverage.run]`'s `branch = true`), so an `if` whose other branch never runs counts as partly covered.
Run via `pytest` (using `pytest-django`, configured in `pyproject.toml`'s `[tool.pytest.ini_options]` with `testpaths = ["tests"]`), parallelised across CPU cores by `pytest-xdist` (`-n auto`, set as a default in `addopts`).
`manage.py test tests` still works as an unparallelised fallback, using the `tests` package as its label rather than the `lifetracker.*` app labels.

## Type checking

`just mypy` (`uv run --group dev --group screenshots mypy`; part of `just check`, `just ci` and the `build` job) type-checks `src/`, `scripts/`, `tests/` and `screenshot_tests/` (`[tool.mypy]`'s `files`) with mypy and the `django-stubs` plugin, configured in `pyproject.toml`'s `[tool.mypy]` with `strict = true`, so every function needs annotations (tests' included: `-> None` on each test and `setUp`, and types for fixtures, helpers and fakes), generic classes need their type arguments, and a `# type: ignore` that no longer hides an error fails (`warn_unused_ignores`).
Beyond `strict`, as in exolot, it sets `warn_unreachable`, `disallow_any_unimported` and the optional error codes in `enable_error_code` (`possibly-undefined`, `truthy-iterable` and others), so a `# type: ignore` needs an error code; it leaves off `mutable-override` (every Django `Meta` and `ModelAdmin` attribute against django-stubs' types) and `disallow_any_decorated` (Django's view decorators), which here are noise.
It also enables `explicit-override`, so every method that overrides a base class's (`__str__`, `clean`, a `ModelAdmin`'s or a `TestCase`'s `setUp` included) is marked `@override` (`from typing import override`), and one whose base method is renamed or removed fails instead of silently no longer being called.
The `screenshots` group is there so mypy can see Playwright's types; only its Python package is installed, not a browser.
`mypy_path = "src"` and `explicit_package_bases` give each file one module name (`lifetracker.*` from `src`, `scripts.*` and `tests.*` from the repo root); without them a script in `scripts/` would be found both by its bare name and as `scripts.<name>`.
Type a test client's response as `TestResponse`, imported under `if TYPE_CHECKING:` as `from django.test.client import _MonkeyPatchedWSGIResponse as TestResponse`, as that name exists only in django-stubs; pytest-django's fixtures are typed by `pytest_django.fixtures.Settings` and `pytest_django.live_server_helper.LiveServer`, and Playwright's page by `playwright.sync_api.Page`.
In tests, narrow an optional with a bare `assert x is not None` (or `isinstance`) rather than `self.assertIsNotNone(x)`, which mypy doesn't treat as narrowing; patch a module the code under test imports (`mock.patch.object(sqlite3, ...)`) rather than reaching it through that code's module (`client_ips.sqlite3`), which strict mode doesn't count as re-exported; and give a mixin that calls `TestCase` methods `SimpleTestCase` as its base.
Migrations are analysed but their errors ignored (`ignore_errors`), and `boto3`, `botocore`, `django_google_sso`, `gunicorn` and `pdfkit` (no stubs) have `ignore_missing_imports`.
Django's own classes that django-stubs makes generic (`ModelAdmin`, `TabularInline`, `ModelForm`, `BaseInlineFormSet`, `ContentFile`, etc.) aren't subscriptable at runtime, so `settings.py` calls `django_stubs_ext.monkeypatch()` first thing, before any app module is imported, to add `__class_getitem__` to them; `django-stubs-ext` is therefore a main dependency, not just a dev one.
So write them with their type arguments, in base classes (`admin.ModelAdmin[Item]`, `admin.TabularInline[Attachment, Item]`, `forms.ModelForm[Attachment]`) and annotations (`ContentFile[bytes]`) alike.
A module that subscripts one at import time (a base class) can't be imported before settings are loaded, which Django's models already require; one that only annotates with one is fine until something reads its annotations, as Python 3.14 evaluates them lazily.
Quoting such an annotation doesn't help, as ruff's `UP037` removes the quotes.
Mixins that rely on attributes of the model they're mixed into (`TreeNodeMixin`, `AttachmentAutofillMixin`) declare them under `if TYPE_CHECKING:`.

## Test warnings

`[tool.pytest.ini_options]` sets `filterwarnings = ["error"]`, so any warning raised during the test suite fails that test.
This is deliberate: it forces whoever's change introduces a new warning to deal with it immediately, rather than letting it sit as unread noise in pytest's warnings summary.
When a test hits a warning:

- If it's a real signal (e.g. a deprecation warning), fix the underlying cause so it stops firing.
- If it's expected and benign — e.g. Django's `UserWarning` ("Overriding setting DATABASES...") whenever a test uses `override_settings(DATABASES=...)` — assert it explicitly with `pytest.warns(WarningType, match=...)` around the minimal block that triggers it, rather than adding a `filterwarnings` ignore entry (globally in `pyproject.toml` or via `@pytest.mark.filterwarnings("ignore:...")`).
  `pytest.warns` is a two-sided check: it also fails if the warning *stops* occurring, so if the underlying code later changes and the warning goes away, the test fails and forces someone to remove the now-stale wrapper.
  A `filterwarnings` ignore rule has no such mechanism — it just keeps silently suppressing nothing, orphaned, indefinitely.
  Reserve global ignore entries for warnings that are pervasive and not tied to one specific assertable call site.

## Linting

Ruff: rules E, F, W, I, UP, TID252, PLC0415, RUF100, TC005; line length 120; migrations excluded. djlint: profile=django, indent=2.
