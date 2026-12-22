from typing import override

from django.test import TestCase

from lifetracker.core.trees import prefetch_ancestors
from lifetracker.tasktracker.models import Task


class PrefetchAncestorsTests(TestCase):
    @override
    def setUp(self) -> None:
        self.root = Task.objects.create(title="Root")
        self.middle = Task.objects.create(title="Middle", parent=self.root)
        self.leaves = [Task.objects.create(title=f"Leaf {i}", parent=self.middle) for i in range(3)]

    def test_one_query_per_level_then_none_to_walk(self) -> None:
        leaves = list(Task.objects.filter(pk__in=[leaf.pk for leaf in self.leaves]))
        with self.assertNumQueries(2):
            prefetch_ancestors(leaves)
        with self.assertNumQueries(0):
            paths = [str(leaf) for leaf in leaves]
        self.assertEqual(paths, [f"Root > Middle > Leaf {i}" for i in range(3)])

    def test_shares_loaded_ancestors(self) -> None:
        leaves = list(Task.objects.filter(pk__in=[leaf.pk for leaf in self.leaves]))
        prefetch_ancestors(leaves)
        self.assertEqual(len({id(leaf.parent) for leaf in leaves}), 1)

    def test_continues_from_cached_parent(self) -> None:
        leaf = Task.objects.select_related("parent").get(pk=self.leaves[0].pk)
        with self.assertNumQueries(1):
            prefetch_ancestors([leaf])
        with self.assertNumQueries(0):
            self.assertEqual(str(leaf), "Root > Middle > Leaf 0")

    def test_reuses_nodes_that_are_ancestors_of_others(self) -> None:
        nodes = list(Task.objects.filter(pk__in=[self.root.pk, self.middle.pk, self.leaves[0].pk]))
        with self.assertNumQueries(0):
            prefetch_ancestors(nodes)
            paths = sorted(str(node) for node in nodes)
        self.assertEqual(paths, ["Root", "Root > Middle", "Root > Middle > Leaf 0"])

    def test_skips_none_and_empty(self) -> None:
        with self.assertNumQueries(0):
            prefetch_ancestors([])
            prefetch_ancestors([None, None])

    def test_stops_at_cycle(self) -> None:
        self.root.parent = self.leaves[0]
        self.root.save(update_fields=["parent"])
        leaf = Task.objects.get(pk=self.leaves[0].pk)
        with self.assertNumQueries(2):
            prefetch_ancestors([leaf])
        with self.assertNumQueries(0):
            self.assertEqual(str(leaf), "… > Root > Middle > Leaf 0")
