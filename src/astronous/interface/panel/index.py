"""All requests in memory, so that a page of ten thousand is searched and ordered without asking again. Pure."""

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

Item = Mapping[str, Any]
MAX_PAGE = 200


@dataclass(frozen=True)
class Search:
    text: str = ""
    project: str = ""
    stage: str = ""


class RequestIndex:
    def __init__(self, items: Iterable[Item], final_stages: frozenset[str]) -> None:
        self._items = {str(item["id"]): dict(item) for item in items}
        self._final = final_stages
        self._ordered: list[Item] | None = None

    def __len__(self) -> int:
        return len(self._items)

    def replace(self, changed: Iterable[Item]) -> "RequestIndex":
        """Return an index with these requests added or replaced; readers of the old one are not disturbed."""
        new = RequestIndex((), self._final)
        new._items = {**self._items, **{str(item["id"]): dict(item) for item in changed}}
        return new

    def count_stages(self) -> dict[str, int]:
        return dict(Counter(str(item.get("stage")) for item in self._items.values()))

    def projects(self) -> list[str]:
        return sorted({str(item.get("project")) for item in self._items.values()})

    def open_items(self) -> list[Item]:
        """Return the open requests, longest in their stage first."""
        return [item for item in self._order() if item.get("stage") not in self._final]

    def find(self, search: Search, offset: int, limit: int) -> dict[str, Any]:
        found = [item for item in self._order() if _fits(item, search)]
        start = max(0, offset)
        return {"total": len(found), "offset": start, "items": found[start : start + min(limit, MAX_PAGE)]}

    def _order(self) -> list[Item]:
        """Open requests first, longest waiting first; then the ended ones, newest first."""
        if self._ordered is None:
            self._ordered = sorted(self._items.values(), key=self._position)
        return self._ordered

    def _position(self, item: Item) -> tuple[bool, float, str]:
        is_final, since = item.get("stage") in self._final, float(item.get("since") or 0)
        return is_final, -since if is_final else since, str(item["id"])


def _fits(item: Item, search: Search) -> bool:
    if search.project and item.get("project") != search.project:
        return False
    if search.stage and item.get("stage") != search.stage:
        return False
    text = search.text.casefold()
    return not text or text in f"{item['id']} {item.get('title')}".casefold()
