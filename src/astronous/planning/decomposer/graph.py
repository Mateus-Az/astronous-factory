"""Dependency graph helpers: cycle search and a stable order. Pure; knows nothing about slices."""

import heapq
from collections.abc import Iterator, Mapping, Sequence

_OPEN, _DONE = 1, 2


def find_cycle(graph: Mapping[str, Sequence[str]]) -> list[str] | None:
    """Return the first cycle as `[a, b, a]` (each node depends on the next), or None.

    Every dependency listed must also be a key of `graph`.
    """
    state: dict[str, int] = {}
    for start in graph:
        if start in state:
            continue
        state[start] = _OPEN
        path = [start]
        stack = [iter(graph[start])]
        while stack:
            cycle = _advance(graph, state, path, stack)
            if cycle:
                return cycle
    return None


def _advance(
    graph: Mapping[str, Sequence[str]], state: dict[str, int], path: list[str], stack: list[Iterator[str]]
) -> list[str] | None:
    for dependency in stack[-1]:
        if state.get(dependency) == _OPEN:
            return [*path[path.index(dependency) :], dependency]
        if dependency not in state:
            state[dependency] = _OPEN
            path.append(dependency)
            stack.append(iter(graph[dependency]))
            return None
    state[path.pop()] = _DONE
    stack.pop()
    return None


def stable_order(graph: Mapping[str, Sequence[str]]) -> list[str]:
    """Order nodes so every node follows its dependencies; ties keep the order of `graph`.

    The graph must have no cycle (check with `find_cycle` first).
    """
    position = {node: index for index, node in enumerate(graph)}
    waiting = {node: len(dependencies) for node, dependencies in graph.items()}
    dependents: dict[str, list[str]] = {node: [] for node in graph}
    for node, dependencies in graph.items():
        for dependency in dependencies:
            dependents[dependency].append(node)
    ready = [position[node] for node, count in waiting.items() if count == 0]
    heapq.heapify(ready)
    names = list(graph)
    order: list[str] = []
    while ready:
        node = names[heapq.heappop(ready)]
        order.append(node)
        for dependent in dependents[node]:
            waiting[dependent] -= 1
            if waiting[dependent] == 0:
                heapq.heappush(ready, position[dependent])
    return order
