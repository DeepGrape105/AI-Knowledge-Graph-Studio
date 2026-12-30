"""Graph-wide pending views. A proposal is context, never proof or write authority."""
from .candidates import identity
from .db import rows


async def proposals(db, graph_id, owner, revision, *, display=False):
    batches = await rows(db, """SELECT t.id AS task_id,t.chat_id,c.revision,c.operations,t.intent,c.base_knowledge_revision
        FROM studio_change_set c JOIN studio_agent_task t ON t.id=c.task_id
        JOIN studio_chat s ON s.id=t.chat_id
        WHERE s.graph_id=:g AND s.owner_user_id=:owner AND t.intent!='RESTORE'
        AND ((t.status='REVIEW' AND c.status='PENDING' AND c.revision=t.revision)
          OR (:display AND t.status='WORKING' AND c.status='SUPERSEDED'
              AND c.revision=(SELECT max(prev.revision) FROM studio_change_set prev
                               WHERE prev.task_id=t.id AND prev.revision<t.revision)))
        AND (c.base_knowledge_revision=:rev OR (:display AND c.base_knowledge_revision<:rev))
        ORDER BY t.created_at DESC,c.id""",
        g=graph_id,owner=owner,rev=revision,display=display)
    return batches


def preview(batches):
    keys = ("kind","id","label","source","target","entity_id","category","participants")
    return [dict(task_id=b["task_id"],revision=b["revision"],base_knowledge_revision=b["base_knowledge_revision"],operations=[
        {k:o[k] for k in keys if k in o} for o in b["operations"]
        if o["kind"] in ("CREATE_CONCEPT","BIND_CONCEPT","CREATE_RELATION","CREATE_ASSERTION")])
        for b in batches]


def concepts(batches):
    for batch in batches:
        for op in batch["operations"]:
            if op["kind"] in ("CREATE_CONCEPT","BIND_CONCEPT"):
                yield batch, op


def nearby(batches, task_id, text, limit=36):
    # Round-robin across proposals so one long draft cannot crowd out every other topic.
    groups = []
    query = identity(text)
    for batch in batches:
        if batch["task_id"] == task_id:
            continue
        group = [op for op in batch["operations"] if op["kind"]=="CREATE_CONCEPT"]
        if group:
            groups.append(sorted(group, key=lambda o: identity(o["label"]) not in query))
    groups.sort(key=lambda g: identity(g[0]["label"]) not in query)
    result = {}
    for i in range(max(map(len, groups), default=0)):
        for group in groups:
            if i < len(group):
                op = group[i]
                result.setdefault(identity(op["label"]),dict(label=op["label"],
                                  definition=(op.get("definition") or "")[:140],truncated=len(op.get("definition") or "")>140))
                if len(result) == limit:
                    return list(result.values())
    return list(result.values())


async def match(db, graph_id, chat_id, body, ctx, label=None):
    """Prefer an exact approved identity, then the selected draft, then recent drafts."""
    text = label or body.content.strip()
    pending = [(b,n) for b,n in concepts(ctx["network"]) if identity(n["label"]) == identity(text)]
    pending.sort(key=lambda pair: (pair[0]["chat_id"] != chat_id, pair[0]["task_id"] != body.task_id))
    formal = await rows(db, """SELECT id,entity_version,label,definition FROM v1_concept
        WHERE graph_id=:g AND deleted_at IS NULL AND
        lower(regexp_replace(btrim(normalize(label,NFKC)), '\\s+', ' ', 'g'))=:label
        ORDER BY id""",g=graph_id,label=identity(text))
    if formal:
        bound = [n.get("entity_id") for _,n in pending if n.get("entity_id")]
        # Prefer a visible binding and then the identity with most current graph neighbors.
        if len(formal)>1:
            links = await rows(db, """SELECT source_concept_id AS a,target_concept_id AS b
                FROM v1_relation WHERE graph_id=:g AND deleted_at IS NULL
                AND (source_concept_id=ANY(CAST(:ids AS uuid[])) OR target_concept_id=ANY(CAST(:ids AS uuid[])))""",
                g=graph_id,ids=[n["id"] for n in formal])
            from collections import Counter
            counts=Counter(v for edge in links for v in (edge["a"],edge["b"]))
            formal.sort(key=lambda n: (bound.index(str(n["id"])) if str(n["id"]) in bound else len(bound),
                                       -counts[n["id"]]))
        node = formal[0]
        return dict(kind="formal",id=str(node["id"]),version=node["entity_version"],
                    label=node["label"],definition=node.get("definition") or "")
    if not pending:
        return None
    batch, node = pending[0]
    return dict(kind="candidate" if batch["chat_id"] == chat_id else "network",
                id=node["id"],task_id=str(batch["task_id"]),version=batch["revision"],
                label=node["label"],definition=node.get("definition") or "")


def attach_endpoints(data, context):
    """An explicit model edge may reference a displayed neighbor by its exact name."""
    if not context.get("network_neighbors") or data.get("stop") or not isinstance(data.get("relations"), list):
        return
    nodes = data.setdefault("concepts", [])
    if not isinstance(nodes,list) or not all(isinstance(n,dict) for n in nodes):
        return
    names = {e.get(k) for e in data["relations"] if isinstance(e,dict)
             for k in ("source","target") if isinstance(e.get(k),str)}
    for neighbor in context["network_neighbors"]:
        label = neighbor["label"]
        if label in names and not any(n.get("label")==label for n in nodes):
            nodes.append({"label":label})
        if label in names:
            for node in nodes:
                if node.get("label")==label and not node.get("existing_id"):
                    if neighbor.get("definition") and not neighbor.get("truncated"):
                        node["definition"] = neighbor["definition"]
