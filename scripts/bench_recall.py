"""Deterministic bilingual recall sample. No files, providers, user data or models."""

import json
import statistics
import time
import tracemalloc

from letitcook.server.recall import Recall

PREFERENCES = [
    "Call me Alex",
    "I use Safari",
    "我喜欢深色模式",
    "我常用苹果日历",
    "I prefer Markdown",
    "我偏好竖排字幕",
]
TASKS = [
    "整理发票",
    "Open weekly report",
    "查看上月合同",
    "Find flights to Tokyo",
    "Read Swift release notes",
    "搜索天气",
]
QUERIES = [
    ("What is my name?", PREFERENCES[0]),
    ("Open Safari settings", PREFERENCES[1]),
    ("切换到深色模式", PREFERENCES[2]),
    ("帮我检查明天的日历", PREFERENCES[3]),
    ("Export as Markdown", PREFERENCES[4]),
    ("怎么改字幕样式", PREFERENCES[5]),
    ("再来一次", TASKS[0]),
    ("Display the weekly report", TASKS[1]),
    ("查找合同", TASKS[2]),
    ("Check my Tokyo flights", TASKS[3]),
    ("Swift updates", TASKS[4]),
    ("天气预报", TASKS[5]),
    ("Go to the inbox", ""),
    ("Add an event to my planner", ""),
    ("请问今天有什么新消息", ""),
    ("Remember that I work in Hanoi", ""),
    ("请帮我调整音量", ""),
    ("Show the next meeting", ""),
    ("打开备忘录", ""),
    ("What is Let it Cook?", ""),
    ("Read a document", ""),
    ("搜索午饭", ""),
    ("查看本周计划", ""),
    ("What is that status label?", ""),
    ("Call me Jules", ""),
    ("Forget my name", ""),
    ("我喜欢浅色模式", ""),
    ("Reply in Italian", ""),
    ("Please check the time", ""),
    ("整理桌面", ""),
    ("检查日曆", PREFERENCES[3]),
    ("Open my calendar", PREFERENCES[3]),
    ("Subtitle settings", PREFERENCES[5]),
    ("Do it again", TASKS[0]),
    ("Search for weather", TASKS[5]),
    ("天气怎么样", TASKS[5]),
    ("看一下行事曆", PREFERENCES[3]),
    ("請幫忙查天氣", TASKS[5]),
    ("切换 caption 字体", PREFERENCES[5]),
    ("Change the brightness", ""),
    ("Is it safe to close the window?", ""),
]


def main():
    data = {"preferences": PREFERENCES, "tasks": TASKS, "expires": [4102444800] * (len(PREFERENCES) + len(TASKS))}
    full = "Stated preferences: " + " | ".join(PREFERENCES) + "\nRecent tasks (newest first): " + " | ".join(TASKS)
    builds = []
    for _ in range(500):
        start = time.perf_counter_ns()
        memory = Recall(data)
        builds.append((time.perf_counter_ns() - start) / 1000)
    tracemalloc.start()
    memory = Recall(data)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    hits, extra, missed, sizes = 0, 0, 0, []
    for query, expected in QUERIES:
        context, _ = memory.select(query, [])
        sizes.append(len(context.encode()))
        rows = {s.split(": ", 1)[1] for s in context.splitlines()}
        wanted = {expected} if expected else set()
        hits += len(rows & wanted)
        extra += len(rows - wanted)
        missed += len(wanted - rows)
        if rows != wanted:
            print(f"Mismatch for {query!r}: {rows} vs {wanted}")
    samples = []
    for i in range(10_000):
        query = QUERIES[i % len(QUERIES)][0]
        start = time.perf_counter_ns()
        memory.select(query, [])
        samples.append((time.perf_counter_ns() - start) / 1000)
    print(f"{len(QUERIES)} synthetic queries, {hits} hits, {missed} missing, {extra} unrelated rows")
    print(f"Mean context bytes (unfenced) {len(full.encode())} -> {statistics.mean(sizes):.1f}")
    print(f"Snapshot JSON {len(json.dumps(data, ensure_ascii=False).encode())} bytes, Python index peak {peak} bytes")
    print(f"Index refresh, 500 runs, p50 {statistics.median(builds):.1f} µs, p95 {sorted(builds)[474]:.1f} µs")
    print(
        f"In-memory selection, 10000 runs, p50 {statistics.median(samples):.1f} µs, p95 {sorted(samples)[9499]:.1f} µs"
    )
    return int(bool(extra or missed))


if __name__ == "__main__":
    raise SystemExit(main())
