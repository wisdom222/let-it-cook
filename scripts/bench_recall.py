"""Deterministic bilingual recall samples. No providers, personal data or models."""

import argparse
import json
import statistics
import time
import tracemalloc
from pathlib import Path

from letitcook.server.recall import Recall


def main():
    fixtures = json.loads(
        (Path(__file__).resolve().parents[1] / "tests/fixtures/recall.json").read_text(encoding="utf8")
    )
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sample", choices=[key for row in fixtures for key in row["queries"]], default="base")
    name = parser.parse_args().sample
    data = next(row for row in fixtures if name in row["queries"])
    queries = list(data.pop("queries")[name].items())
    history = [(q, a, True) for q, a in data.pop("history", [])]
    if history:
        data["tasks"] = [q for q, _, _ in reversed(history)]
    data["expires"] = [4102444800] * (len(data["preferences"]) + len(data["tasks"]))
    full = "Stated preferences: " + " | ".join(data["preferences"])
    full += "\nRecent tasks (newest first): " + " | ".join(data["tasks"])
    full += "".join(q + a for q, a, _ in history)
    builds = []
    for _ in range(500):
        start = time.perf_counter_ns()
        memory = Recall(data)
        builds.append((time.perf_counter_ns() - start) / 1000)
    tracemalloc.start()
    memory = Recall(data)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    hits = extra = missed = exact = 0
    sizes = []
    for query, expected in queries:
        context, turns = memory.select(query, history)
        sizes.append(len((context + "".join(q + a for q, a, _ in turns)).encode()))
        found = [s.split(": ", 1)[1] for s in context.splitlines()] + [q for q, _, _ in turns]
        wanted = set(expected) if isinstance(expected, list) else {expected} if expected else set()
        assert wanted <= set(data["preferences"] + data["tasks"])
        matched = len(wanted.intersection(found))
        hits += matched
        extra += len(found) - matched  # including duplicate disclosures
        missed += len(wanted) - matched
        if matched == len(found) == len(wanted):
            exact += 1
        else:
            print(f"Mismatch for {query!r}: {found} vs {wanted}")
    samples = []
    for i in range(10_000):
        query = queries[i % len(queries)][0]
        start = time.perf_counter_ns()
        memory.select(query, history)
        samples.append((time.perf_counter_ns() - start) / 1000)
    print(
        f"{name}, {len(queries)} synthetic queries, {exact} exact, {hits} hits, {missed} missing, {extra} unrelated rows"
    )
    print(f"Mean context bytes (unfenced) {len(full.encode())} -> {statistics.mean(sizes):.1f}")
    print(f"Snapshot JSON {len(json.dumps(data, ensure_ascii=False).encode())} bytes, Python index peak {peak} bytes")
    print(f"Index refresh, 500 runs, p50 {statistics.median(builds):.1f} µs, p95 {sorted(builds)[474]:.1f} µs")
    print(
        f"In-memory selection, 10000 runs, p50 {statistics.median(samples):.1f} µs, p95 {sorted(samples)[9499]:.1f} µs"
    )
    return int(bool(extra or missed))


if __name__ == "__main__":
    raise SystemExit(main())
