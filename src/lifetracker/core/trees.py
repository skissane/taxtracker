"""Shared fields and behaviour for self-referential tree models (e.g. Item, Task).

`TreeNode` is an abstract model with a `title`, a pending/done `status`,
`notes` and an `order` among siblings. The model that subclasses it adds a
nullable self-referential `parent` ForeignKey, as django-stubs would type one
declared here as a `TreeNode` rather than the subclass.
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError
from django.db import models

CYCLE_MARKER = "…"


class TreeNode(models.Model):
    if TYPE_CHECKING:
        # Provided by the subclass.
        parent_id: Any
        parent: Any

    # Foreign keys that __str__ follows besides `parent`, for querysets to select_related.
    str_select_related: tuple[str, ...] = ()

    STATUS_PENDING = "pending"
    STATUS_DONE = "done"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_DONE, "Done"),
    ]

    title = models.CharField(max_length=255)
    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default=STATUS_PENDING,
    )
    notes = models.TextField(blank=True)
    order = models.PositiveIntegerField(
        default=0,
        help_text="Order among siblings (lower numbers appear first).",
    )

    class Meta:
        abstract = True

    @property
    def is_done(self) -> bool:
        return self.status == self.STATUS_DONE

    def ancestor_titles(self, cycle_marker: str | None = None) -> list[str]:
        """Return the titles from the root down to this node.

        Stops at a parent cycle (which `check_parent_cycle` prevents, but may
        already exist in the DB), starting the list with `cycle_marker` if given.
        """
        titles = [self.title]
        visited = {self.pk}
        current: Any = self
        while current.parent_id is not None:
            if current.parent_id in visited:
                if cycle_marker is not None:
                    titles.insert(0, cycle_marker)
                break
            visited.add(current.parent_id)
            current = current.parent
            titles.insert(0, current.title)
        return titles

    def tree_path_str(self) -> str:
        """Return the path as "A > B > C", with "…" at the start on a cycle."""
        return " > ".join(self.ancestor_titles(cycle_marker=CYCLE_MARKER))

    def get_folder_path(self) -> list[str]:
        """Return a list of titles representing the path from root to this node."""
        return self.ancestor_titles()

    def check_parent_cycle(self) -> None:
        """Raise ValidationError (on `parent`) if `parent` would create a cycle."""
        if self.parent_id is None or self.pk is None:
            return
        manager: Any = type(self)._default_manager
        # If the parent_id is unchanged from the persisted value, a cycle
        # already exists in the DB and we are not making it worse — skip
        # detection so that existing cycles don't block every subsequent save
        # (e.g. inline formsets re-validate unchanged rows, which would
        # otherwise surface an invisible "Please correct the error below"
        # message when the parent field is hidden).
        original_parent_id = manager.filter(pk=self.pk).values_list("parent_id", flat=True).first()
        if original_parent_id == self.parent_id:
            return
        # Walk the ancestor chain; if we encounter self, there is a cycle.
        visited = {self.pk}
        current_id = self.parent_id
        while current_id is not None:
            if current_id in visited:
                raise ValidationError({"parent": "Setting this parent would create a circular reference."})
            visited.add(current_id)
            current_id = manager.filter(pk=current_id).values_list("parent_id", flat=True).first()


def prefetch_ancestors(nodes: Iterable[TreeNode | None]) -> None:
    """Load the ancestors of *nodes* with one query per tree level, however many nodes there are.

    Caches each node's `parent` (and each ancestor's), so `ancestor_titles()`
    and `__str__` then walk the chain without queries.
    `None`s in *nodes* are skipped, so callers can pass a nullable foreign key.
    Stops at a parent cycle.
    """
    pending: list[Any] = [node for node in nodes if node is not None]
    if not pending:
        return
    model = type(pending[0])
    parent_field = model._meta.get_field("parent")
    # pk -> instance, so a parent shared by several nodes is loaded only once.
    loaded: dict[Any, Any] = {node.pk: node for node in pending}
    visited: set[int] = set()
    while pending:
        missing = {
            node.parent_id
            for node in pending
            if node.parent_id is not None and node.parent_id not in loaded and not parent_field.is_cached(node)
        }
        if missing:
            loaded.update(model._default_manager.in_bulk(missing))
        next_level = []
        for node in pending:
            if id(node) in visited or node.parent_id is None:
                continue
            visited.add(id(node))
            if parent_field.is_cached(node):
                parent = parent_field.get_cached_value(node)
            else:
                parent = loaded[node.parent_id]
                parent_field.set_cached_value(node, parent)
            loaded.setdefault(parent.pk, parent)
            next_level.append(parent)
        pending = next_level
