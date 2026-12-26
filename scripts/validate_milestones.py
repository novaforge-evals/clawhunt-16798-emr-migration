"""Validate milestone documentation, DAG acyclicity (Kahn topological sort), checkpoints, and run_metrics.jsonl."""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict, deque
from pathlib import Path


def parse_mermaid_edges(text: str) -> tuple[set[str], list[tuple[str, str]]]:
    nodes: set[str] = set()
    edges: list[tuple[str, str]] = []
    for line in text.splitlines():
        m = re.search(r"([A-Za-z0-9_]+)(?:\[[^\]]*\])?\s*-->\s*([A-Za-z0-9_]+)", line)
        if m:
            u, v = m.group(1), m.group(2)
            nodes.update([u, v])
            edges.append((u, v))
    return nodes, edges


def validate(mdir: Path) -> dict:
    assert (mdir / "milestones.md").exists(), "Missing milestones.md"
    dag_file = mdir / "dependency_graph.mmd"
    assert dag_file.exists(), "Missing dependency_graph.mmd"
    nodes, edges = parse_mermaid_edges(dag_file.read_text(encoding="utf-8"))
    assert len(nodes) >= 5, f"Expected >=5 DAG nodes, got {nodes}"

    # Kahn topological sort to assert acyclic DAG
    indeg = {n: 0 for n in nodes}
    adj: dict[str, list[str]] = defaultdict(list)
    for u, v in edges:
        adj[u].append(v)
        indeg[v] += 1
    q = deque([n for n, d in indeg.items() if d == 0])
    order = []
    while q:
        u = q.popleft()
        order.append(u)
        for v in adj[u]:
            indeg[v] -= 1
            if indeg[v] == 0:
                q.append(v)
    assert len(order) == len(nodes), f"Cycle detected in DAG! order={order}, nodes={nodes}"

    cp_dir = mdir / "checkpoints"
    cps = sorted(cp_dir.glob("check_m*.py"))
    assert len(cps) >= 5, f"Expected >=5 checkpoint scripts, got {len(cps)}"

    metrics_file = mdir / "run_metrics.jsonl"
    assert metrics_file.exists(), "Missing run_metrics.jsonl"
    records = [json.loads(ln) for ln in metrics_file.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(records) >= 5, f"Expected >=5 milestone metric records, got {len(records)}"
    required_keys = {"milestone", "started_at_utc", "finished_at_utc", "duration_sec", "wait_sec", "status"}
    for rec in records:
        missing = required_keys - set(rec.keys())
        assert not missing, f"Metric record missing keys {missing}: {rec}"
        assert ("observed_billing_tokens" in rec) or ("estimated_tokens" in rec), (
            f"Metric record missing token telemetry field: {rec}"
        )
        assert rec["status"] == "PASSED", f"Milestone did not pass: {rec}"

    return {
        "valid": True,
        "dag_nodes": sorted(nodes),
        "topological_order": order,
        "edges": edges,
        "checkpoints": [p.name for p in cps],
        "metric_records": len(records),
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--dir", required=True)
    p.add_argument("--out", default="")
    a = p.parse_args()
    res = validate(Path(a.dir))
    txt = json.dumps(res, ensure_ascii=False, indent=2)
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(txt + "\n", encoding="utf-8")
    print(txt)


if __name__ == "__main__":
    main()
