"""List the combinations for pairwise testing.

usage: python pairwise.py "Name=value,value,..." "Name=value,value,..." ...

Give one argument per parameter, with at least two parameters and at least
two values each. The script prints a short list of combinations in which
every value of each parameter appears together with every value of each
other parameter at least once. Write one test case for each row.

Example:
  python pairwise.py "Size=Small,Medium,Large" "Delivery=Now,Scheduled,Pick-up" "City=A,B,C"
"""
import itertools
import sys

LIMIT = 50000  # all combinations are compared, so keep the total small

if len(sys.argv) < 3:
    sys.exit(__doc__)
params = []
for arg in sys.argv[1:]:
    name, sep, values = arg.partition("=")
    values = [v.strip() for v in values.split(",") if v.strip()]
    if not sep or not name.strip() or len(values) < 2:
        sys.exit(f"cannot read {arg!r}: write it as Name=value,value with at least two values")
    if len(set(values)) != len(values):
        sys.exit(f"{name.strip()}: a value is listed twice")
    params.append((name.strip(), values))

total = 1
for _, values in params:
    total *= len(values)
if total > LIMIT:
    sys.exit(f"{total} combinations is too many to compare. Group the values of a parameter first, "
             "or split the parameters into two sets.")

n = len(params)
uncovered = {(i, a, j, b)
             for i, j in itertools.combinations(range(n), 2)
             for a in params[i][1] for b in params[j][1]}
all_pairs = len(uncovered)


def pairs(row):
    return {(i, row[i], j, row[j]) for i, j in itertools.combinations(range(n), 2)}


candidates = [(row, pairs(row)) for row in itertools.product(*(values for _, values in params))]
rows = []
while uncovered:
    # the combination that covers the most pairs not yet covered. The first one wins a tie.
    row, covered = max(candidates, key=lambda c: len(c[1] & uncovered))
    rows.append(row)
    uncovered -= covered

print("| No. | " + " | ".join(name for name, _ in params) + " |")
print("|---|" + "---|" * n)
for k, row in enumerate(rows, 1):
    print(f"| {k} | " + " | ".join(row) + " |")
print()
print(f"{len(rows)} combinations cover all {all_pairs} pairs of values. Testing every combination would take {total}.")
