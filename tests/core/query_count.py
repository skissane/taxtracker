"""Counting the queries a page costs, for tests that its query count doesn't grow with its rows."""

from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext


def get_query_count(client: Client, url: str) -> int:
    """GET *url*, check it's a 200, and return how many queries it ran.

    GETs it once first, uncounted, so one-off work such as saving the session isn't counted.
    """
    client.get(url)
    with CaptureQueriesContext(connection) as queries:
        response = client.get(url)
    if response.status_code != 200:
        raise AssertionError(f"GET {url} returned {response.status_code}")
    return len(queries.captured_queries)
