"""User-selected references. No evidence creation or cached private text."""
from uuid import UUID

from . import hybrid
from .db import Problem, one, rows
from .step_executor import StepFailed


async def catalog(db, owner, graph, offset):
    return await rows(db, """SELECT a.message_id,a.filename,a.sha256,d.id document_id,
        c.title,c.id chat_id,m.created_at FROM studio_attachment a
        JOIN studio_chat_message m ON m.id=a.message_id JOIN studio_chat c ON c.id=m.chat_id
        JOIN v1_document_import d ON d.id=a.document_id AND d.content_sha256=a.sha256
        WHERE c.owner_user_id=:owner AND c.graph_id=:graph AND d.owner_user_id=:owner AND d.graph_id=:graph
          AND d.status='CANDIDATES_READY' AND d.payload_purged_at IS NULL AND a.purged_at IS NULL
        ORDER BY m.created_at DESC,m.id LIMIT 25 OFFSET :offset""", owner=owner,graph=graph,offset=offset)


def warnings(result, operations):
    # Merge/dedup can change indices. Only attach a check to a unique exact counterpart.
    hints = []
    concepts = result.get("concepts", [])
    labels = {op["id"]:op["label"] for op in operations if op["kind"] in ("CREATE_CONCEPT","BIND_CONCEPT")}

    def signature(group, obj, compiled):
        if group=="concepts":
            return obj["label"],obj.get("definition")
        if group=="relations":
            def label(key):
                return labels.get(obj[key]) if compiled else concepts[obj[key]]["label"]
            return obj["label"],obj["category"],label("source"),label("target")
        members = [(m["role"],m["mention"]) for m in obj.get("participants",[])]
        return obj["description"],members

    for check in result.get("_checks", []):
        path = check["field"]
        if check["status"] != "UNKNOWN" or len(path)<2:
            continue
        group,index = path[:2]
        kinds = {"concepts":("CREATE_CONCEPT","BIND_CONCEPT"),"relations":("CREATE_RELATION","BIND_RELATION"),
                 "assertions":("CREATE_ASSERTION","UPDATE_ASSERTION")}
        if group not in kinds:
            continue
        expected = signature(group,result[group][index],False)
        targets = [op for op in operations if op["kind"] in kinds[group] and signature(group,op,True)==expected]
        if len(targets)==1 and sum(signature(group,obj,False)==expected for obj in result[group])==1:
            hints.append(dict(operation=targets[0]["id"], label=targets[0]["label"],
                              field=".".join(map(str,path[2:])) or group, status="UNKNOWN", basis=check["basis"]))
    return hints


async def references(db, owner, graph, chat, candidate):
    run = await one(db, """SELECT t.id task_id,t.chat_id,t.revision,r.id run_id,r.generation,s.operations
        FROM studio_change_set s JOIN studio_agent_task t ON t.id=s.task_id AND t.revision=s.revision
        JOIN studio_agent_run r ON r.id=s.run_id AND r.task_id=t.id AND r.revision=t.revision
        WHERE s.id=:id AND t.chat_id=:chat AND t.status='REVIEW' AND s.status='PENDING'
        FOR SHARE OF t,s""", id=candidate,chat=chat)
    if not run:
        raise Problem(404,"候选已变化，请刷新会话")
    run.update(owner_user_id=owner, graph_id=graph)
    steps = await rows(db, """SELECT result FROM studio_agent_step
        WHERE task_id=:task AND revision=:rev AND status='SUCCEEDED'
        AND step_key IN ('generate/model','generate/repair') AND jsonb_exists(result,'_checks')""",
        task=run["task_id"],rev=run["revision"])
    hints = warnings(steps[0]["result"],run["operations"]) if len(steps)==1 else []
    observations = await rows(db, """SELECT output FROM studio_tool_observation
        WHERE run_id=:run AND generation=:gen AND revision=:rev AND tool IN ('search_graph','read_document')
        ORDER BY created_at,id""",run=run["run_id"],gen=run["generation"],rev=run["revision"])
    # Retention locks imports before deleting grants. Use the same order.
    await rows(db, """SELECT d.id FROM v1_document_import d JOIN studio_document_grant g ON g.document_id=d.id
        WHERE g.task_id=:task AND g.owner_user_id=:owner AND d.owner_user_id=:owner AND d.graph_id=:graph
        ORDER BY d.id FOR SHARE OF d""",task=run["task_id"],owner=owner,graph=graph)
    grants = await rows(db, """SELECT g.document_id,g.source_message_id,a.filename,c.title,c.id chat_id
        FROM studio_document_grant g LEFT JOIN studio_attachment a ON a.message_id=g.source_message_id
        LEFT JOIN studio_chat_message m ON m.id=a.message_id LEFT JOIN studio_chat c ON c.id=m.chat_id
        WHERE g.task_id=:task AND g.owner_user_id=:owner FOR SHARE OF g""",task=run["task_id"],owner=owner)
    allowed = await hybrid.documents(db,run)
    origins = {g["document_id"]:g for g in grants if allowed.get(g["document_id"])=="shared"}
    unavailable = len(origins)!=len(grants)
    windows = {}
    for row in observations:
        data = row["output"]
        for hit in data.get("chunks",[]) if isinstance(data,dict) else data:
            if hit["scope"]!="shared":
                continue
            doc = UUID(hit["document_id"])
            key = (hit["id"],hit.get("offset",0))
            if doc not in origins:
                unavailable = True
                continue
            if key in windows and windows[key]["content_sha256"]==hit["content_sha256"] and (
                    windows[key]["document_sha256"]==hit["document_sha256"]):
                continue
            try:
                await hybrid.verify(db,run,[hit])
            except StepFailed:
                unavailable = True
                continue
            if key not in windows:
                items = await hybrid.window(db,run,*key)
                if not items:
                    unavailable = True
                    continue
                source = origins[doc]
                windows[key] = dict(items[0],original_filename=source["filename"] or hit["original_filename"],
                                    title=source["title"],chat_id=source["chat_id"])
    seen = {item["document_id"] for item in windows.values()}
    return dict(windows=list(windows.values()),unavailable=unavailable,hints=hints,
                unread=[o["filename"] or "历史资料" for id_,o in origins.items() if id_ not in seen])
