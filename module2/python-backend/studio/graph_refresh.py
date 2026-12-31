"""Restart only a live, fenced workflow on a newer revision of its own graph."""
from uuid import UUID

from . import network
from .db import execute, one, rows
from .repositories import event
from .step_executor import StepFailed

MAX_REFRESHES = 2


async def requeue(db, run, reference):
    # Caller holds the chat and run locks. A stale snapshot or inaccessible
    # graph alone is never permission to retry.
    graph = await one(db, """SELECT knowledge_revision FROM v1_graph
        WHERE id=:graph AND owner_user_id=:owner AND deleted_at IS NULL FOR SHARE""",
        graph=run["graph_id"], owner=run["owner_user_id"])
    old = run["base_knowledge_revision"]
    if not graph or graph["knowledge_revision"] <= old:
        return False
    new = graph["knowledge_revision"]
    count = run["graph_refresh_count"]
    if count >= MAX_REFRESHES:
        await event(db, run["chat_id"], "progress", **reference, stage="graph_busy")
        return False
    await execute(db, """UPDATE studio_agent_run SET status='QUEUED', lease_owner=NULL,
        lease_until=NULL, available_at=clock_timestamp(), attempts=0,
        refreshed_graph_revision=:rev, graph_refresh_count=graph_refresh_count+1 WHERE id=:run""",
        rev=new, run=run["id"])
    await event(db, run["chat_id"], "progress", **reference, stage="graph_refresh",
                previous_revision=old, knowledge_revision=new, refresh_count=count+1)
    return True


async def refresh_bindings(db, run, operations):
    """Update the working copy only. Never rematch a deleted concept by label."""
    bindings = [op for op in operations if op["kind"] == "BIND_CONCEPT"]
    if not bindings:
        return
    current = await rows(db, """SELECT id,label,definition,entity_version FROM v1_concept
        WHERE graph_id=:graph AND deleted_at IS NULL AND id=ANY(CAST(:ids AS uuid[]))""",
        graph=run["graph_id"], ids=[UUID(op["entity_id"]) for op in bindings])
    by_id = {str(row["id"]): row for row in current}
    for op in bindings:
        row = by_id.get(op["entity_id"])
        if not row or (row["entity_version"] != op["entity_version"] and row["label"] != op["label"]):
            raise StepFailed("GRAPH_REFERENCE_CHANGED")
        # A copied formal definition follows the entity. Preserve independent
        # document text, evidence and any distinct proposed definition.
        if not op.get("evidence") and op.get("definition") == op.get("existing_definition"):
            op["definition"] = row["definition"] or ""
        op.update(entity_version=row["entity_version"], existing_definition=row["definition"])


async def refresh_context(db, run):
    """Rebuild transient context on each claim, including worker recovery."""
    edit = run.get("edit")
    if not edit:
        return
    revision = run["base_knowledge_revision"]
    edit["graph_revision"] = revision
    edit.pop("network_neighbors", None)
    if edit.get("strategy") in ("add", "expand"):
        pending = await network.proposals(db, run["graph_id"], run["owner_user_id"], revision)
        edit["network_neighbors"] = network.nearby(pending, run["task_id"], run["original_request"] or "")
    for ref in edit.get("references", []):
        if ref["kind"] not in ("formal", "network"):
            continue  # Local candidate/history references remain pinned.
        entity = UUID(ref["id"])
        if ref["kind"] == "network":
            # Cross-chat proposals can become formal only through their own approval.
            source = await one(db, """SELECT op FROM studio_change_set c
                JOIN studio_agent_task t ON t.id=c.task_id JOIN studio_chat s ON s.id=t.chat_id
                JOIN studio_finalize_receipt r ON r.change_set_id=c.id
                CROSS JOIN LATERAL jsonb_array_elements(c.operations) op
                WHERE s.graph_id=:graph AND s.owner_user_id=:owner AND t.id=:task AND c.revision=:rev
                AND op->>'id'=:id AND r.decisions->>(op->>'id')='APPROVED'""",
                graph=run["graph_id"], owner=run["owner_user_id"], task=UUID(ref["task_id"]),
                rev=ref["version"], id=ref["id"])
            if not source:
                raise StepFailed("GRAPH_REFERENCE_CHANGED")
            entity = UUID(source["op"].get("entity_id") or ref["id"])
        row = await one(db, """SELECT label, definition, entity_version FROM v1_concept
            WHERE graph_id=:graph AND id=:id AND deleted_at IS NULL""", graph=run["graph_id"], id=entity)
        if not row or row["label"] != ref["label"]:
            raise StepFailed("GRAPH_REFERENCE_CHANGED")
        ref.update(kind="formal", id=str(entity), version=row["entity_version"], definition=row["definition"] or "")
