"""Tests that every model has a deliberate REST API decision (api/registry.py)."""

from django.apps import apps
from django.db import models
from django.test import SimpleTestCase

from lifetracker.api.registry import MODELS, SENSITIVE_FIELDS, Excluded, Exposed


def _model_fields(model: type[models.Model]) -> dict[str, str]:
    """Each concrete and many-to-many field's names (``name`` and, for a
    foreign key, ``attname``) mapped to its ``name``."""
    names = {}
    for field in [*model._meta.concrete_fields, *model._meta.many_to_many]:
        names[field.name] = field.name
        names[field.attname] = field.name
    return names


class RegistryTests(SimpleTestCase):
    def test_every_model_is_exposed_or_excluded(self) -> None:
        labels = {model._meta.label for model in apps.get_models()}
        self.assertEqual(sorted(labels - set(MODELS)), [], "Add these models to api/registry.py's MODELS")
        self.assertEqual(sorted(set(MODELS) - labels), [], "These models in api/registry.py's MODELS don't exist")

    def test_exclusions_have_reasons(self) -> None:
        for label, entry in MODELS.items():
            reasons = [entry.reason] if isinstance(entry, Excluded) else list(entry.excluded_fields.values())
            with self.subTest(label):
                self.assertTrue(all(reason.strip() for reason in reasons))

    def test_every_field_of_an_exposed_model_is_exposed_or_excluded(self) -> None:
        exposed = {label: entry for label, entry in MODELS.items() if isinstance(entry, Exposed)}
        self.assertTrue(exposed)
        for label, entry in exposed.items():
            with self.subTest(label):
                fields = _model_fields(apps.get_model(label))
                schema_fields = {fields.get(name, name) for name in entry.schema.model_fields}
                unknown = schema_fields - set(fields.values())
                self.assertEqual(unknown, set(), "Schema fields that aren't the model's")
                self.assertEqual(set(entry.excluded_fields) - set(fields.values()), set(), "Unknown exclusions")
                self.assertEqual(schema_fields & set(entry.excluded_fields), set(), "Both exposed and excluded")
                undecided = set(fields.values()) - schema_fields - set(entry.excluded_fields)
                self.assertEqual(undecided, set(), "Expose these fields or add them to excluded_fields")

    def test_sensitive_fields_exist_and_arent_exposed(self) -> None:
        for label, sensitive in SENSITIVE_FIELDS.items():
            with self.subTest(label):
                fields = _model_fields(apps.get_model(label))
                self.assertEqual(sensitive - set(fields.values()), set(), "Unknown sensitive fields")
                entry = MODELS[label]
                if isinstance(entry, Exposed):
                    schema_fields = {fields.get(name, name) for name in entry.schema.model_fields}
                    self.assertEqual(schema_fields & sensitive, set(), "Sensitive fields exposed")
