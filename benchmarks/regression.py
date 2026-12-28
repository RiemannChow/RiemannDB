"""Compare three interleaved file_vectors runs from the same runner."""

import json
from pathlib import Path
from statistics import median

from .render_pages import metrics


def compare(root):
    failures = []
    for mode in ("id", "id128", "full", "exact", "filter"):

        def summary(name):
            rows = []
            for i in range(3):
                data = json.loads((root / f"{name}-{i}.json").read_text())
                if data["cold"] or data["seed"] != 42 or data["queries"] != 200:
                    raise ValueError("incompatible benchmark")
                rows.append(metrics(data[mode], 200))
            return tuple(map(median, zip(*rows)))

        base = summary("base")
        new = summary("candidate")
        print(mode, base, new)
        if new[0] < 0.75 * base[0] or new[1] > 1.5 * base[1] or new[2] < base[2] - 0.001:
            failures.append(mode)
        if mode == "id128" and new[2] < 0.999:
            failures.append("high recall")
    return failures


if __name__ == "__main__":
    import sys

    failed = compare(Path(sys.argv[1]))
    if failed:
        raise SystemExit("Regression in " + ", ".join(failed))
