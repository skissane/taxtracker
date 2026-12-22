"""Admin support for models whose changelist shows tree nodes (see `core.trees`)."""

from typing import Any, override

from django.contrib import admin
from django.contrib.admin.views.main import ChangeList
from django.db import models
from django.db.models.fields.related import RelatedField
from django.http import HttpRequest
from django_stubs_ext import StrPromise

from lifetracker.core.trees import prefetch_ancestors


class TreeAncestorsAdmin[M: models.Model](admin.ModelAdmin[M]):
    """A ModelAdmin whose changelist loads its rows' tree nodes' ancestors in one query per tree level.

    A tree node's `__str__` walks its ancestors, so without this each changelist
    row showing one costs a query per level.
    """

    # The attribute of each row that holds its tree node, or "" for the row itself.
    tree_node_attr = ""

    @override
    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        changelist = super().get_changelist_instance(request)
        # Iterating the page's queryset caches its rows, so the template reuses these instances.
        prefetch_ancestors(self._tree_node(row) for row in changelist.result_list)
        return changelist

    def _tree_node(self, row: M) -> Any:
        return getattr(row, self.tree_node_attr) if self.tree_node_attr else row


class TreeParentListFilter(admin.RelatedFieldListFilter):
    """A list filter on a tree node, such as `parent`, offering only the nodes that some row refers to.

    Listing every node, as the default filter does, makes the sidebar unwieldy as the tree grows,
    when only the nodes with children can match anything.
    The choices' ancestors load in one query per tree level, where the default filter's choices
    each walk their ancestors, a query per level.
    """

    @override
    def field_choices(
        self, field: RelatedField[Any, Any], request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> list[tuple[str, str | StrPromise]]:
        node_model: Any = field.related_model
        referenced_pks = model_admin.get_queryset(request).values(f"{self.field_path}__pk")
        nodes = node_model._default_manager.filter(pk__in=referenced_pks)
        if node_model.str_select_related:
            nodes = nodes.select_related(*node_model.str_select_related)
        if ordering := self.field_admin_ordering(field, request, model_admin):
            nodes = nodes.order_by(*ordering)
        node_list = list(nodes)
        prefetch_ancestors(node_list)
        return [(str(node.pk), str(node)) for node in node_list]
