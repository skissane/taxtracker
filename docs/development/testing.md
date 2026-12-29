# Tests and type checking

This describes where tests go, how they run, and the mypy and warnings settings they must pass.
Read it before you add a test file, a script, or a type annotation that mypy rejects.

## Test layout

Tests live outside `src/`, in a top-level `tests/` tree that mirrors the package layout.
It has `tests/core/`, `tests/taxtracker/`, `tests/tasktracker/`, `tests/mailtracker/`, `tests/api/` and `tests/cli/`.
Tests of `src/lifetracker/`'s own modules, such as `settings.py`, go directly in `tests/`.
Each test file imports the code under test with absolute `lifetracker.*` imports.
Aim for one test file per source file, named `test_<module>.py` after the module it tests.
For example, `tests/core/test_backup.py` tests `core/backup.py`.
That's a guideline rather than an absolute rule.
A management command's tests go in the file of the module it wraps, e.g. `cloud_backup`'s in `test_backup.py`.
A page in `core/admin_views.py` is tested with its feature, as that module is a collection of unrelated pages.
For example, the Uptime pages are tested in `test_uptime_log.py`.
Other exceptions are fine where they read better.
`tests/core/test_envoy.py` covers `envoy_config.py`, its command and `envoy/envoy.yaml` together, and `tests/test_docker_entrypoint.py` tests `docker-entrypoint.sh`.

`tests/scripts/test_main_guards.py` (ported from exolot) runs every script's `if __name__ == "__main__":` block with `runpy`.
It uses arguments that need no network and change nothing.
That way coverage measures the guards, and a guard that drops `main()`'s exit code fails.
Add a case there when you add a script.

A helper that tests in several files need lives in the file of the tests it belongs with, and the others import it.
An example is `tests/core/test_jwt_auth.py`'s `_decode_jwt`.
If it belongs with none of them in particular, put it in a helper module not named like a test file, such as `tests/core/client_ip_helpers.py`.
Never import a `TestCase` that has tests from another file, as pytest would then run them twice.
Tests that several classes share go in a mixin that's a `TestCase` only under `TYPE_CHECKING`, such as `tests/admin_helpers.py`'s `SuperuserPageTestsMixin`.

`tests/scripts/` likewise has one `test_<script>.py` per script in `scripts/`.
That's only `check_deploy.py`, now that repoutils has the rest (see [repoutils](repoutils.md#repoutils)).
They test scripts with `scripts.*` imports, e.g. `from scripts.check_deploy import main`.
`scripts/` has no `__init__.py`, as it resolves as an implicit namespace package from the repo root, which both pytest and `manage.py test` put on `sys.path`.
(Importing by bare module name with `scripts` on `pytest`'s `pythonpath` also works at runtime, but Pylance can't resolve it.)
Coverage measures `scripts` alongside `src/lifetracker`, with branch coverage on (`[tool.coverage.run]`'s `branch = true`).
So an `if` whose other branch never runs counts as partly covered.

Tests run with `pytest` and `pytest-django`, which `pyproject.toml`'s `[tool.pytest.ini_options]` configures with `testpaths = ["tests"]`.

`pytest-xdist` runs them in parallel across CPU cores, as `addopts` sets `-n auto` by default.
`manage.py test tests` still works as an unparallelised fallback.
It uses the `tests` package as its label, rather than the `lifetracker.*` app labels.

## Type checking

`just mypy` runs `uv run --group dev --group screenshots mypy`, and is part of `just check`, `just ci` and the `build` job.
It type-checks `src/`, `scripts/`, `tests/` and `screenshot_tests/` (`[tool.mypy]`'s `files`) with mypy and the `django-stubs` plugin.
`pyproject.toml`'s `[tool.mypy]` configures it with `strict = true`.
So every function needs annotations, tests' included.
That means `-> None` on each test and `setUp`, and types for fixtures, helpers and fakes.
Generic classes need their type arguments.
And a `# type: ignore` that no longer hides an error fails (`warn_unused_ignores`).

Beyond `strict`, as in repoutils and exolot, it sets `warn_unreachable`, `disallow_any_unimported` and `disallow_any_decorated`.
It also turns on the optional error codes in `enable_error_code`, such as `possibly-undefined` and `truthy-iterable`.
So a `# type: ignore` needs an error code.
`mutable-override` is on too, but off for the `admin`, `apps` and `models` modules and `admin_site`.
There it would flag every Django `Meta`, `AppConfig` and `ModelAdmin` attribute against django-stubs' types.
`disallow_any_decorated` is off for `tests/core/test_backup.py`, whose `@mock.patch` decorators make each test's type `Callable[..., None]`.
It also enables `explicit-override`, so every method that overrides a base class's is marked `@override` (`from typing import override`).
That includes `__str__`, `clean`, and a `ModelAdmin`'s or a `TestCase`'s `setUp`.
Then a method whose base method is renamed or removed fails, instead of silently no longer being called.
The `screenshots` group is there so mypy can see Playwright's types.
Only its Python package is installed, not a browser.

`mypy_path = "src"` and `explicit_package_bases` give each file one module name.
That's `lifetracker.*` from `src`, and `scripts.*` and `tests.*` from the repo root.
Without them, mypy would find a script in `scripts/` both by its bare name and as `scripts.<name>`.

Type a test client's response as `TestResponse`, as that name exists only in django-stubs.
Import it under `if TYPE_CHECKING:` as `from django.test.client import _MonkeyPatchedWSGIResponse as TestResponse`.
pytest-django's fixtures are typed by `pytest_django.fixtures.Settings` and `pytest_django.live_server_helper.LiveServer`.
Playwright's page is typed by `playwright.sync_api.Page`.
In tests, narrow an optional with a bare `assert x is not None` (or `isinstance`).
Don't use `self.assertIsNotNone(x)`, which mypy doesn't treat as narrowing.
Patch a module that the code under test imports, with `mock.patch.object(sqlite3, ...)`.
Don't reach it through that code's module (`client_ips.sqlite3`), which strict mode doesn't count as re-exported.
Give a mixin that calls `TestCase` methods `SimpleTestCase` as its base.
Migrations are analysed, but their errors are ignored (`ignore_errors`).
`boto3`, `botocore`, `django_google_sso`, `gunicorn` and `pdfkit` have no stubs, so they get `ignore_missing_imports`.

Some of Django's own classes are generic in django-stubs, such as `ModelAdmin`, `TabularInline`, `ModelForm`, `BaseInlineFormSet` and `ContentFile`.
They aren't subscriptable at runtime.
So `settings.py` calls `django_stubs_ext.monkeypatch()` first thing, before any app module is imported, to add `__class_getitem__` to them.
That makes `django-stubs-ext` a main dependency, not just a dev one.
So write them with their type arguments, in base classes and annotations alike.
Examples are `admin.ModelAdmin[Item]`, `admin.TabularInline[Attachment, Item]`, `forms.ModelForm[Attachment]` and `ContentFile[bytes]`.
A module that subscripts one at import time, as a base class, can't be imported before settings are loaded.
Django's models already require that anyway.
A module that only annotates with one is fine until something reads its annotations, as Python 3.14 evaluates them lazily.
Quoting such an annotation doesn't help, as ruff's `UP037` removes the quotes.
Abstract models that rely on attributes of their subclasses declare them under `if TYPE_CHECKING:`.
`TreeNode` and `AttachmentBase` do that.

## Test warnings

`[tool.pytest.ini_options]` sets `filterwarnings = ["error"]`, so any warning raised during the test suite fails that test.
This is deliberate, as it forces whoever's change brings in a new warning to deal with it at once, rather than leave it as unread noise in pytest's summary.
When a test hits a warning:

- If it's a real signal (e.g. a deprecation warning), fix the underlying cause so it stops firing.
- If it's expected and benign, assert it with `pytest.warns(WarningType, match=...)` around the smallest block that triggers it.
  An example is Django's `UserWarning` ("Overriding setting DATABASES...") whenever a test uses `override_settings(DATABASES=...)`.
  Don't add a `filterwarnings` ignore entry instead, either in `pyproject.toml` or with `@pytest.mark.filterwarnings("ignore:...")`.
  `pytest.warns` is a two-sided check, as it also fails if the warning *stops* occurring.
  So if the code later changes and the warning goes away, the test fails and forces someone to remove the stale wrapper.
  A `filterwarnings` ignore rule has no such mechanism.
  It just keeps silently suppressing nothing, orphaned, for good.
  Keep global ignore entries for warnings that are pervasive and not tied to one call site you can assert on.

## Linting

Ruff checks the rules E, F, W, I, UP, TID252, PLC0415, PGH004, RUF100, RUF102 and TC005, with a line length of 120.
It leaves out migrations.
djlint uses `profile=django` and `indent=2`.
