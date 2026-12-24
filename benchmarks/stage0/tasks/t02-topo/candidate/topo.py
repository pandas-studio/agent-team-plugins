"""Order tasks so that each comes after the tasks it depends on."""

import heapq


def topo_sort(dependencies):
    waiting = {name: set(needs) for name, needs in dependencies.items()}

    dependents = {}
    for name, needs in waiting.items():
        for need in needs:
            dependents.setdefault(need, []).append(name)

    ready = [name for name, needs in waiting.items() if not needs]
    heapq.heapify(ready)
    order = []
    while ready:
        name = heapq.heappop(ready)
        order.append(name)
        for dependent in dependents.get(name, ()):
            waiting[dependent].discard(name)
            if not waiting[dependent]:
                heapq.heappush(ready, dependent)

    if len(order) != len(waiting):
        raise ValueError("the dependencies hold a cycle")
    return order
