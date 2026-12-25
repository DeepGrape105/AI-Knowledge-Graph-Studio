from .db import fingerprint


def review_snapshot_v2(graph_id, task_id, revision, base, operations):
    return fingerprint({"schema_version": 2, "graph_id": str(graph_id), "task_id": str(task_id),
                        "revision": revision, "base_knowledge_revision": base, "operations": operations})
