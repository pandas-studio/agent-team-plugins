# Dependency order

Implement `topo.py` with one function.

## `topo_sort(dependencies: dict[str, list[str]]) -> list[str]`

`dependencies` maps the name of a task to the names of the tasks it depends
on. Every name that appears, as a key or in a list, is a task. A name that
appears only in a list is a task with no dependencies.

- Return every task exactly once, each one after all the tasks it depends on.
- The order is fixed: build the list one task at a time, and each time take
  the smallest name (in Python's string order) among the tasks that are not
  yet in the list and whose dependencies are all in the list.
- A name may be repeated in a list. It counts once.
- Raise `ValueError` when the dependencies hold a cycle. A task that depends
  on itself is a cycle.
- An empty dict gives an empty list.
- `dependencies` is not changed.

Example: `{"build": ["compile", "assets"], "compile": ["fetch"],
"assets": ["fetch"], "test": ["build"]}` gives
`["fetch", "assets", "compile", "build", "test"]`.
