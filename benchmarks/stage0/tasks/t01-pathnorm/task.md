# Path normalisation

Implement `pathnorm.py` with one function.

## `normalize(path: str) -> str`

Simplifies a path whose components are separated by `/`. Nothing is looked up
on disk.

- A path that starts with `/` is absolute. Any other path is relative.
- Empty components, which come from repeated slashes and from a slash at the
  end, are dropped. So is the component `.`.
- The component `..` removes the component before it when that is a name. In
  an absolute path, a `..` with nothing before it is dropped: `/..` is `/`. In
  a relative path, a `..` with nothing before it, or with only `..` before it,
  is kept: `../a/../..` is `../..`.
- Every other component is a name and is kept as it is, `...` and `.a`
  included.
- The result of an absolute path starts with exactly one `/`, also when the
  path started with several. The root is `/`.
- The result of a relative path that has no component left is `.`.
- The result has no slash at the end, except the root.
- Raise `ValueError` for an empty string and `TypeError` when `path` is not a
  `str`.

Examples: `/a/b/../c` gives `/a/c`, `a//b/` gives `a/b`, `a/..` gives `.` and
`//x` gives `/x`.
