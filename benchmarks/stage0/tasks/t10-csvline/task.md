# One line of CSV

Implement `csvline.py` with one function.

## `split_csv_line(line: str) -> list[str]`

Splits one line of comma-separated values into its fields. `line` holds no
line break.

- Fields are separated by commas. A line with `n` separating commas has
  `n + 1` fields, so an empty line is one empty field, `a,` is two fields
  (`"a"` and `""`) and `,` is two empty fields.
- A field is plain or quoted.
  - A plain field holds any characters except the comma and the double quote.
    It is returned as it is, spaces included.
  - A quoted field starts with a double quote and ends with a double quote.
    Between them a comma is an ordinary character and two double quotes in a
    row stand for one double quote. The value is the text between the outer
    quotes with each doubled quote made single.
- Raise `ValueError` when a double quote appears in a plain field (also when
  the field has only spaces before the quote), when a quoted field is followed
  by anything other than a comma or the end of the line, and when a quoted
  field is not closed.

Examples:

- `a,b,c` gives `["a", "b", "c"]`.
- `a,"b,c",d` gives `["a", "b,c", "d"]`.
- `"say ""hi"""` gives `['say "hi"']`.
