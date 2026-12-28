"""Render both Pages editions from reviewed file_vectors captures."""

import json
import math
import re
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "benchmarks"
URL = "https://github.com/RiemannChow/RiemannDB"
START = "<!-- benchmark:start -->"
END = "<!-- benchmark:end -->"


def metrics(sample, n):
    times, hits = sample["ms"], sample["hits"]
    if (
        len(times) != n
        or len(hits) != n
        or any(not math.isfinite(t) or t <= 0 for t in times)
        or any(type(h) is not int or not 0 <= h <= 10 for h in hits)
    ):
        raise ValueError("Invalid timings or top-10 hits")
    times = sorted(times)
    i, remainder = divmod(95 * (n - 1), 100)
    p95 = times[i] + remainder / 100 * (times[i + 1] - times[i])
    values = (1000 * n / sum(times), p95, sum(hits) / (10 * n))
    if not all(
        math.isclose(x, y)
        for x, y in zip(values, (sample["qps"], sample["p"][1], sample["recall"]))
    ):
        raise ValueError("Summary disagrees with raw samples")
    return values


def read(folder, name, seed=42, n=200):
    if not re.fullmatch(r"[\w-]+", name):
        raise ValueError("Invalid run name")
    data = json.loads((folder / f"{name}.json").read_text())
    if data["cold"] or data.get("seed", 42) != seed or data.get("queries", 200) != n:
        raise ValueError("Unexpected workload")
    return {mode: metrics(data[mode], n) for mode in ("id", "id128", "full")}


def render(zh):
    rows = []
    reports = json.loads((BENCH / "pages.json").read_text())
    for report in reports:
        rev, directory, runs = (report[k] for k in ("revision", "directory", "runs"))
        if not re.fullmatch("[a-f0-9]{7,40}", rev) or not re.fullmatch(r"[\w-]+", directory):
            raise ValueError("Invalid report reference")
        if len(runs) != 3 or len(set(runs)) != 3:
            raise ValueError("Expected three distinct runs")
        folder = BENCH / "results" / directory
        samples = [read(folder, name) for name in runs]
        url = f"{URL}/tree/main/benchmarks/results/{directory}/"
        for mode, ef in (("id", 32), ("id128", 128)):
            q, p, r = map(median, zip(*(s[mode] for s in samples)))
            rows.append(
                f'<tr><td><a href="{url}">{rev}</a></td><td>{ef}</td><td>{q:,.0f}</td><td>{p:.3f}</td><td>{r:.2%}</td></tr>'
            )
    full = median(s["full"][0] for s in samples)
    label = "性能报告" if zh else "Benchmarks"
    version = "提交" if zh else "Commit"
    summary = (
        f'最近一次记录 <a href="{URL}/commit/{rev}">{rev}</a> 在 ef=128 时达到 <strong>{q:,.0f} QPS</strong>，Recall@10 为 <strong>{r:.2%}</strong>。返回完整记忆对象时，ef=32 的吞吐量为 {full:,.0f} QPS。点击表中的提交号查看原始数据。'
        if zh
        else f'The latest measurement for <a href="{URL}/commit/{rev}">{rev}</a> reached <strong>{q:,.0f} QPS</strong> with <strong>{r:.2%} Recall@10</strong> at ef=128. Full objects at ef=32 reached {full:,.0f} QPS. Select a commit in the table for raw data.'
    )
    lines = [
        START,
        f"<p>{summary}</p>",
        f'<div class="bench-scroll" tabindex="0" role="region" aria-label="{label}">',
        f"<table><thead><tr><th>{version}</th><th>ef</th><th>QPS</th><th>P95 (ms)</th><th>Recall@10</th></tr></thead>",
        "<tbody>",
        *rows,
        "</tbody></table>",
        "</div>",
    ]
    seeds = report.get("validation", [])
    if seeds:
        extra = [read(folder, f"seed{seed}", seed, 1000)["id128"] for seed in seeds]
        rates = [v[0] for v in extra]
        low = min(v[2] for v in extra)
        span = f"{min(rates):,.0f}–{max(rates):,.0f} QPS"
        lines.append(
            f"<p>另用 {len(extra)} 个种子各测 1,000 次，ef=128 时为 {span}，最低 Recall@10 为 {low:.2%}。</p>"
            if zh
            else f"<p>Across {len(extra)} additional seeds with 1,000 queries each, ef=128 delivered {span} with a minimum Recall@10 of {low:.2%}.</p>"
        )
    return "\n".join([*lines, END])


def update(page, zh):
    if page.count(START) != 1 or page.count(END) != 1:
        raise ValueError("Missing or duplicate benchmark markers")
    before, rest = page.split(START)
    _, after = rest.split(END)
    return before + render(zh) + after


if __name__ == "__main__":
    for language, path in [(False, "docs/index.html"), (True, "docs/zh/index.html")]:
        target = ROOT / path
        target.write_text(update(target.read_text(), language))
