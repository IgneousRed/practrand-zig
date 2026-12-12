"""Compare captured numerical TSV rows without running a statistical battery.

The operands are captured TSV files. Tolerances accommodate C++ long-double
accumulation versus the native target's floating-point implementation; names,
checkpoints, order, and weights must agree as well.
"""
import argparse
from itertools import zip_longest
import math
from pathlib import Path

ABSOLUTE_TOLERANCES = (1e-6, 1e-6, 1e-15)
RELATIVE_TOLERANCE = 1e-10

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--nonfinite', action='store_true', help='also require matching NaNs and signed infinities')
parser.add_argument('--exclude-prefix', action='append', default=[],
                    help='exclude an intentionally changed test family from both captures')
parser.add_argument('reference', type=Path)
parser.add_argument('rewrite', type=Path)
args = parser.parse_args()
excluded = tuple(args.exclude_prefix)


def rows(path):
    with path.open() as capture:
        for number, line in enumerate(capture, 1):
            row = line.removesuffix('\n').split('\t')
            if len(row) != 5:
                parser.error(f'{path}:{number}: expected five tab-separated columns per row')
            if not row[1].startswith(excluded):
                yield number, row


def value(text, path, line, column):
    try:
        return float(text)
    except ValueError:
        parser.error(f'{path}:{line}: column {column}: expected a number, got {text!r}')


worst = [0.0, 0.0, 0.0]
count = 0
for left, right in zip_longest(rows(args.reference), rows(args.rewrite)):
    if left is None or right is None:
        extra = args.rewrite if left is None else args.reference
        parser.error(f'captures must have equal row counts: extra row in {extra} after {count} matches')
    reference_line, x = left
    rewrite_line, y = right
    if x[:2] != y[:2]:
        parser.error(f'checkpoint/name mismatch: {x[:2]} versus {y[:2]}')
    for i, tolerance in enumerate(ABSOLUTE_TOLERANCES):
        reference = value(x[i + 2], args.reference, reference_line, i + 3)
        rewrite = value(y[i + 2], args.rewrite, rewrite_line, i + 3)
        if not math.isfinite(reference) or not math.isfinite(rewrite):
            if not (args.nonfinite and ((math.isnan(reference) and math.isnan(rewrite))
                                        or reference == rewrite)):
                parser.error(f'nonfinite mismatch: {x} versus {y}, column {i + 3}')
            continue
        difference = abs(reference - rewrite)
        worst[i] = max(worst[i], difference)
        if not math.isclose(reference, rewrite, rel_tol=RELATIVE_TOLERANCE, abs_tol=tolerance):
            parser.error(f'numerical mismatch: {x} versus {y}, column {i + 3}, error {difference}')
    count += 1
if not count:
    parser.error('captures must be nonempty after exclusions')
print(f'{count} full-precision rows matched; max absolute errors raw/suspicion/weight: {worst}')
if args.exclude_prefix:
    print('Explicitly excluded test prefixes:', ', '.join(args.exclude_prefix))
