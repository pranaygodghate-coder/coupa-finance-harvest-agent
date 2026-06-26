"""Section registry.

Maps a section name to its handler. Each handler is `fetch(customer_name) -> dict | None`:
  - returns a dict  -> 200 with that payload
  - returns None    -> 404 (customer not found)

Adding a new section = add a module with `fetch()` and register it here.
section_api.py only consults this registry; it contains no SQL.
"""

from . import (
    hero,
    value_snapshot,
    usage,
    whitespace,
    executive_summary,
    value_decomposition,
    ubp_section,
)

REGISTRY = {
    "hero": hero.fetch,
    "value_snapshot": value_snapshot.fetch,
    "usage": usage.fetch,
    "whitespace": whitespace.fetch,
    "executive_summary": executive_summary.fetch,
    "value_decomposition": value_decomposition.fetch,
    "ubp": ubp_section.fetch,
}

__all__ = ["REGISTRY"]
