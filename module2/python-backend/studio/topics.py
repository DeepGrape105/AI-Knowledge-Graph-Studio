"""Explicit shortcuts, conversation references and policy binding for the semantic planner."""
import re
from dataclasses import replace
from uuid import UUID

from . import network
from .topic_refs import scope, subject, mentions
from .db import Problem, one, rows
from .message_plan import compile_plan
from .planner_draft import PlannerDraft, SelectedTask
from .patches import edit_snapshot

CLARIFY = "INTENT_CLARIFICATION_REQUIRED"
COMMAND = re.compile(r"^(?:新话题|新任务|脑暴|探索)\s*[:：][^\n，；。！？?]+$")
COUNT = re.compile(r"^(?:当前|这版|本版)?(?:正式图谱|图谱|候选|草稿)(?:里|中|的)?(?:一共|总共)?有(?:多少|几)[个条]?(?:概念|关系|断言|节点|边)(?:和关系)?[?？。]?$")
NEGATIVE = re.compile(r"(?:不必|不用|无需|不要|别|禁止|停止|先不|不再)\s*(?:再|继续)?\s*(?:改|修|创建|加|扩|深|删|写|动|生成|更|编辑)|只(?:需|用)?解释")
EDIT = re.compile(r"完善|继续|深入|扩展|发散|细化|拓展|补充|丰富|加入|加进|添加|再加|改进|调整|重试|具体一点|详细一点|深挖|延伸|扩充|增加")
ASK = re.compile(r"[?？]|请问|哪些|为什么|是什么|什么是|解释|多少|关系如何|有几|原因|吗$|如何")
SUMMARY = re.compile(r"有哪些|列出|查看|多少|有几|缺少证据|没有证据|来源|出处|明细")
REFRESH = "话题或引用版本已经变化，请重新选择后再发送"


def clarify(message="想继续哪个话题？选择后会用原消息继续。"):
    raise Problem(422, message, code=CLARIFY)


async def snapshot(db, chat_id, task_id, version=None):
    return await one(db, """SELECT c.revision,c.operations,c.status,c.snapshot_hash FROM studio_agent_task t
        JOIN studio_change_set c ON c.task_id=t.id
        WHERE t.chat_id=:chat AND t.id=:task AND c.revision=coalesce(CAST(:version AS integer),t.revision)
        AND c.status IN ('PENDING','SUPERSEDED')""", chat=chat_id, task=task_id, version=version)


async def enrich(db, graph_id, chat_id, body, ctx, knowledge):
    selected = next((t for t in ctx["tasks"] if t["id"] == body.task_id), None)
    if body.task_id and (not selected or selected["intent"] == "RESTORE"):
        clarify(REFRESH)
    if selected and ((body.expected_revision and body.expected_revision != selected["revision"])
                     or (body.expected_status and body.expected_status != selected["status"])):
        clarify(REFRESH)
    if selected and selected["status"] == "FAILED":
        failed = await one(db, """SELECT r.status, v.message_id=first.message_id AS initial
            FROM studio_agent_run r JOIN studio_task_revision v ON v.task_id=r.task_id AND v.number=r.revision
            JOIN studio_task_revision first ON first.task_id=v.task_id AND first.number=1
            WHERE r.task_id=:task AND r.revision=:revision ORDER BY r.created_at DESC,r.id DESC LIMIT 1""",
            task=selected["id"], revision=selected["revision"])
        selected["can_retry"] = bool(failed and failed["status"] == "FAILED")
        selected["initial_request"] = bool(failed and failed["initial"])
    history = await rows(db, """SELECT id,role,content,intent FROM studio_chat_message
        WHERE chat_id=:chat AND (id=ANY(CAST(:ids AS uuid[])) OR id IN
        (SELECT id FROM studio_chat_message WHERE chat_id=:chat ORDER BY created_at DESC,id DESC LIMIT 16))
        ORDER BY created_at,id""", chat=chat_id, ids=body.message_ids)
    if set(body.message_ids) - {m["id"] for m in history}:
        raise Problem(422, "引用消息不在当前会话")
    draft = await snapshot(db, chat_id, body.task_id, body.base_revision) if selected else None
    if body.base_revision and not draft:
        clarify(REFRESH)
    refs = []
    for ref in body.references:
        if ref.kind == "formal":
            if ref.task_id:
                raise Problem(422, "正式节点不应指定候选话题")
            obj = await one(db, """SELECT label,definition FROM v1_concept WHERE graph_id=:g AND id=:id
                 AND entity_version=:v AND deleted_at IS NULL""", g=graph_id, id=ref.id, v=ref.version)
        else:
            obj = None
            if (draft and ref.task_id == body.task_id and ref.version == draft["revision"]
                    and (ref.kind == "history") == bool(body.base_revision)):
                obj = next((o for o in draft["operations"] if o["id"] == str(ref.id)
                            and (o["kind"].endswith("CONCEPT") or body.operation=="delete")), None)
        if not obj:
            raise Problem(409, "引用的节点已变化或不属于当前范围，请移除后重新引用")
        refs.append({**ref.model_dump(mode="json"), "label": obj["label"], "definition": obj.get("definition")})
    ops = draft["operations"] if draft else []
    ctx.update(history=history, draft=draft, refs=refs, graph_revision=knowledge["knowledge_revision"],
               dialogue={"history": [{"index": i, "role": m["role"], "text": m["content"][:450],
                                      "quoted": m["id"] in body.message_ids} for i,m in enumerate(history, 1)],
                         "references": [{"kind": r["kind"], "label": r["label"]} for r in refs],
                         "selection": body.routing, "version": draft["revision"] if draft else None,
                         "candidate_count": len(ops), "candidate_labels": [o["label"][:60] for o in ops[:48]]})


def single(kind, text, strategy, target=None, **options):
    action = dict(kind=kind, content=text, semantics={"strategy": strategy, **options})
    if target:
        action["target"] = target
    return compile_plan(PlannerDraft.model_validate({"actions": [action]}))


async def node_choice(db, graph_id, chat_id, body, ctx, label=None):
    text = body.content.strip()
    if (body.operation or body.references or body.message_ids or body.base_revision
            or body.shared_attachment_ids or body.mode != "AUTO" or len(text)>160
            or COUNT.fullmatch(text) or COMMAND.fullmatch(text)
            or NEGATIVE.search(text) or (not label and ASK.search(text)) or retry_selected(body,ctx)):
        return body
    node = await network.match(db,graph_id,chat_id,body,ctx,label)
    if not node:
        return body
    owner = None
    if node["kind"]=="candidate":
        owner = UUID(node["task_id"])
    elif node["kind"]=="formal":
        owner = next((b["task_id"] for b,n in network.concepts(ctx["network"])
                      if b["chat_id"]==chat_id and n.get("entity_id")==node["id"]), None)
    # A different conversation may supply background, never a writable task target.
    current = next((t for t in ctx["tasks"] if t["id"]==owner),None)
    if not current or current["intent"]!="BRAINSTORM" or current["status"]!="REVIEW":
        owner = None
    if not owner and node["kind"]=="candidate":
        node["kind"]="network"
    ctx["focus"] = node
    ctx["refs"] = [node]
    return body.model_copy(update={"task_id":owner, "routing":"reference" if owner else "auto"})


def plain_subject(text):
    return (bool(re.fullmatch(r"[\w+#.()（） /&-]{1,160}", text))
            and not any(p.search(text) for p in (ASK, NEGATIVE, SUMMARY, EDIT))
            and not re.search(r"\b(?:what|how|why|explain|describe|don't|never|not)\b",text,re.I))


def retry_selected(body, ctx):
    explicit = body.operation == "retry"
    if body.operation and not explicit:
        return False
    task = next((t for t in ctx["tasks"] if t["id"] == body.task_id), None)
    valid = (task and task["intent"] == "BRAINSTORM" and task["status"] == "FAILED"
             and task.get("can_retry") and not task.get("active_run_status") and not task.get("deferred_revision")
             and body.routing in ("auto", "reference") and body.mode == "AUTO"
             and not (body.references or body.message_ids or body.shared_attachment_ids or body.base_revision))
    if explicit:
        if not valid or body.expected_status != "FAILED" or body.expected_revision != task["revision"]:
            raise Problem(409, "只能重试当前失败的版本，请刷新话题后重试")
        return True
    # Never replay a later edit on the strength of a title match alone.
    if valid and plain_subject(body.content.strip()) and body.content.strip() == task["topic"].strip():
        if not task.get("initial_request"):
            raise Problem(422, "上次失败的是后续编辑。请点击重试上次请求，或明确选择新话题。", code="RETRY_ACTION_REQUIRED")
        return True
    return False


def shortcut(body, ctx):
    text = body.content
    if ctx.get("focus"):
        return single("IMPROVE" if body.task_id else "CREATE_TASK", text, "expand",
                      {"kind":"selected_task"} if body.task_id else None)
    if retry_selected(body, ctx):
        return single("IMPROVE", text, "add", {"kind":"selected_task"})
    if body.operation in ("brainstorm","answer"):
        if body.task_id or body.references or body.base_revision or body.shared_attachment_ids or body.routing!="new":
            raise Problem(422,"请取消话题和节点引用后重试")
        if body.operation=="answer":
            return single("QUESTION",text,"general")
        return single("CREATE_TASK",text,"add")
    if body.operation:
        if body.operation in ("define","delete") and (len(body.references)!=1 or body.references[0].kind=="formal"):
            raise Problem(422,"请先选择一个候选节点")
        if not body.references:
            raise Problem(422, "请先引用节点")
        if body.operation == "explain":
            return single("QUESTION", text, "explain")
        return single("IMPROVE" if body.task_id else "CREATE_TASK", text, body.operation,
                      {"kind":"selected_task"} if body.task_id else None,
                      definition=text if body.operation == "define" else None)
    if COUNT.fullmatch(text):
        return single("QUESTION", text, "lookup")
    if (COMMAND.fullmatch(text) and not body.references) or body.shared_attachment_ids:
        return single("CREATE_TASK", text, "add")
    return None


def offline(body, ctx):
    """Conservative fallback for an explicitly unconfigured provider, never on provider failure."""
    from .intent import offline_plan, route
    text = body.content
    if route(text, bool(ctx["tasks"])) == "DOCUMENT":
        return offline_plan(body, ctx, None)
    clauses = [part.strip() for part in re.split("[，,。；;]", text) if part.strip()]
    command = clauses[-1] if clauses else text
    if (NEGATIVE.search(text) or SUMMARY.search(command) or (ASK.search(command) and not EDIT.search(command))):
        return single("QUESTION", text, "lookup" if SUMMARY.search(command) else "explain")
    if body.routing == "new" or re.search(r"研究|新话题|另起|换个话题|新建|创建", command):
        return single("CREATE_TASK", command, "add")
    if EDIT.search(text) or body.routing == "reference" or body.references:
        catalog = scope(ctx)
        named = mentions(catalog.values(), text)
        if len(named)>1 and body.routing!="reference":
            clarify()
        if not named and len(catalog)>1 and body.routing!="reference" and not body.references:
            # An unrecognized direct object of a continuation must not fall through to the selection.
            tail = EDIT.sub("", clauses[0]).strip(" 。！？?") if clauses else ""
            if clauses and clauses[0].startswith("继续") and tail and tail not in ("这版","当前话题","当前任务","这个话题","一下"):
                clarify("无法离线确认话题，请选择要继续的任务")
        target = {"kind":"selected_task"}
        if named and body.routing!="reference":
            target = {"kind":"task_ref", "ref":next(k for k,t in catalog.items() if t["id"] in named)}
        use_answers = re.search(r"刚才|回答|前面|上面|讲的", text)
        messages = [i for i,m in enumerate(ctx["history"],1) if m["role"]=="assistant"] if use_answers else []
        messages = messages[-2:] if "两个" in text else messages[-1:]
        return single("IMPROVE" if ctx["tasks"] else "CREATE_TASK", text, "expand",
                      target if ctx["tasks"] else None, messages=messages, previous_version="上一版" in text)
    return single("CREATE_TASK", text, "add")


def normalize_start(body,ctx,plan):
    """Resolve a redundant strategy only for an explicitly identified new subject."""
    if len(plan.actions)!=1 or body.operation:
        return plan, None
    action=plan.actions[0]
    options=action.semantics or {}
    strategy=options.get("strategy")
    if action.kind=="QUESTION" and strategy=="add":
        # A missing strategy defaults to add in PlannerDraft. A question stays read-only.
        fixed=replace(action,semantics={**options,"strategy":"lookup"})
        return replace(plan,actions=(fixed,)), "question_default"
    if (action.kind!="CREATE_TASK" or strategy not in ("lookup","general","explain","expand","add")
            or body.task_id or body.references or body.message_ids or body.base_revision
            or body.shared_attachment_ids or body.routing=="reference"
            or (ctx["tasks"] and body.routing!="new") or options.get("messages")
            or options.get("previous_version") or options.get("definition") or options.get("persistent")):
        return plan,None
    text=body.content.strip()
    if options.get("nodes") != [text] or not plain_subject(text):
        return plan,None
    fixed=replace(action,content=text,semantics={**options,"strategy":"add","nodes":[]})
    return replace(plan,actions=(fixed,)), "new_subject"


def bind(body, ctx, plan, source):
    plan,normalization=normalize_start(body,ctx,plan) if source=="planner" else (plan,None)
    writes = [a for a in plan.actions if a.kind != "QUESTION"]
    edits = [a for a in writes if a.kind in ("IMPROVE","FOLLOW_UP") and not a.task_from]
    retry = source in ("explicit", "ui") and retry_selected(body, ctx)
    if source == "ui" and body.operation == "brainstorm" and plain_subject(body.content.strip()) and not body.message_ids:
        normalization = "new_subject"
    if writes and NEGATIVE.search(body.content) and not body.operation:
        clarify("消息同时包含否定和修改意图，请分开发送")
    if len(edits)>1 or (edits and len(writes)>1):
        clarify("请一次编辑一个话题")
    action = edits[0] if edits else (writes or plan.actions)[0]
    options = action.semantics or {}
    strategy = options.get("strategy", "add" if writes else "lookup")
    if bool(writes) == (strategy in ("general","lookup","explain")):
        raise Problem(422,"还不能确定你想生成候选还是只想了解这个主题。请明确选择，或重新描述需求。",
                      code="INTENT_ACTION_REQUIRED")
    selected = body.task_id
    tasks = [t for t in ctx["tasks"] if t["intent"] != "RESTORE"]
    if edits:
        if body.routing == "new":
            clarify("新话题不能修改其他话题")
        pinned = body.routing == "reference" or bool(body.references or body.base_revision)
        catalog = scope(ctx)
        mentioned = mentions(tasks, body.content) if not body.operation and not retry and not ctx.get("focus") else set()
        if action.target.kind == "task_ref":
            match = catalog.get(action.target.ref)
            if not match:
                clarify(REFRESH)
            selected = match["id"]
        elif action.target.kind == "named_task":
            matches = [t["id"] for t in tasks if subject(t["topic"]) == subject(action.target.name)]
            if pinned and selected in matches:
                matches = [selected]
            if len(matches) != 1:
                clarify()
            selected = matches[0]
        elif action.target.kind == "none" or (action.target.kind != "selected_task" and not pinned):
            clarify()
        if not selected and len(tasks)==1:
            selected = tasks[0]["id"]
        if not selected or selected not in {t["id"] for t in tasks}:
            clarify(REFRESH)
        if pinned and selected != body.task_id:
            clarify("明确引用与计划目标冲突，请核对话题")
        if mentioned and (selected not in mentioned or (len(mentioned)>1 and not pinned)):
            clarify()
        if selected != body.task_id and body.task_id and not mentioned and not EDIT.sub("", body.content).strip(" 请吗？?。"):
            clarify("未指明切换话题，请核对修改目标")
        if not pinned and action.target.kind in ("task_ref", "named_task"):
            key = subject(next(t["topic"] for t in tasks if t["id"] == selected))
            if sum(subject(t["topic"]) == key for t in tasks) != 1:
                clarify("多个同名话题，请明确选择其中一个")
    elif writes:
        if body.base_revision or any(r.kind != "formal" for r in body.references):
            clarify("请取消候选引用后再创建独立话题")
        selected = None
    task = next((t for t in tasks if t["id"]==selected),None)
    if edits:
        if task["status"]=="FINALIZED" and body.base_revision:
            clarify("历史候选所属话题已经审核，请通过新话题继续")
        kind = "FOLLOW_UP" if task["status"]=="FINALIZED" else "IMPROVE"
        plan = replace(plan, actions=tuple(replace(a, kind=kind,target=SelectedTask(kind="selected_task"),
                       content=body.content if len(plan.actions)==1 else a.content) if a.id==action.id else a for a in plan.actions))
    history = ctx["history"]
    indexes = list(dict.fromkeys(i for a in plan.actions for i in (a.semantics or {}).get("messages", [])))
    if any(i<1 or i>len(history) for i in indexes):
        clarify("引用的消息已不在上下文，请直接引用原消息")
    quoted = [m for i,m in enumerate(history,1) if i in indexes or m["id"] in body.message_ids]
    persisted = options.get("persistent", [])
    if any(t not in body.content for t in persisted):
        clarify("长期约束需要来自原消息")
    decision = dict(requested_target=action.target.model_dump() if action.target else None, source=source, planner=source=="planner", strategy=strategy, research=options.get("research","auto"),
                    topic_id=str(selected) if selected else None, references=ctx["refs"],
                    messages=[str(m["id"]) for m in quoted], persistent=persisted,
                    graph_revision=ctx["graph_revision"], previous=options.get("previous_version",False),
                    labels=options.get("nodes", []))
    if writes and strategy in ("add","expand") and ctx.get("network"):
        neighbors = network.nearby(ctx["network"],selected,body.content)
        if neighbors:
            decision["network_neighbors"] = neighbors
    if ctx.get("focus"):
        decision["network_focus"] = True
    if retry:
        decision["retry_revision"] = task["revision"]
    if normalization:
        decision["normalization"]=normalization
    if task:
        decision.update(revision=task["revision"],status=task["status"],deferred=task["deferred_revision"])
    return body.model_copy(update={"task_id":selected,"mode":body.mode if selected==body.task_id else "AUTO"}), replace(plan,decision=decision)


async def resolve_objects(db, chat_id, body, plan, ctx):
    d = plan.decision
    if not d or d.get("retry_revision"):
        return body
    if d.get("previous") and not body.base_revision:
        prev = await one(db, """SELECT max(revision) AS n FROM studio_change_set
            WHERE task_id=:task AND revision<:n AND status='SUPERSEDED'""",task=body.task_id,n=d.get("revision",1))
        if not prev["n"] or body.references:
            clarify("找不到可引用的上一版，请选择历史候选")
        body = body.model_copy(update={"base_revision":prev["n"]})
    draft = await snapshot(db,chat_id,body.task_id,body.base_revision) if body.task_id else None
    ctx["draft"] = draft
    d["base_revision"] = body.base_revision
    if draft:
        d["snapshot_hash"] = draft["snapshot_hash"]
    strategy = d["strategy"]
    labels = [r["label"] for r in d["references"]] or d["labels"]
    if strategy=="expand" and not labels and draft:
        from .expansion import target
        matched = target(body.content, [o["label"] for o in draft["operations"] if o["kind"].endswith("CONCEPT")])
        if matched:
            labels=[matched]
    if any(l not in body.content for l in labels) and not d["references"] and not d["messages"]:
        clarify("请明确指定操作对象")
    if body.task_id and d["status"]!="FINALIZED":
        prior = await one(db, """SELECT m.response->'context'->'persistent' AS rules
             FROM studio_task_revision v JOIN studio_chat_message m ON m.id=v.message_id
             WHERE v.task_id=:task AND v.number=:version""",task=body.task_id,
             version=body.base_revision or d.get("deferred") or d["revision"])
        d["persistent"] = list(dict.fromkeys([*((prior or {}).get("rules") or []), *d["persistent"]]))[-24:]
    if draft and strategy in ("add","expand") and len(draft["operations"])>=600 and any(
            a.kind=="IMPROVE" for a in plan.actions):
        raise Problem(422,"候选已达到 600 项上限，请先审核或建立新话题")
    if strategy in ("define","delete"):
        if not draft or len(labels)!=1 or not body.task_id or d.get("status")=="FINALIZED":
            clarify("请选择一个待编辑的候选")
        matches = [o for o in draft["operations"] if o["label"]==labels[0]]
        if d["references"]:
            matches = [o for o in matches if o["id"]==d["references"][0]["id"]]
        if len(matches)!=1:
            clarify("存在同名候选，请明确选择一个对象")
        d["operation"]=matches[0]["id"]
        if not body.operation:
            # Never let model-generated text authorize a destructive change.
            raise Problem(422,"请在候选节点上选择修改定义或移除，并确认后提交",code="CONFIRM_PATCH")
        if strategy=="define":
            if len(body.content)>1000:
                raise Problem(422,"定义最多 1000 字")
            d["definition"]=body.content
        edit_snapshot(draft["operations"],d)
    if len(set(labels))!=len(labels):
        clarify("同名节点请分别引用")
    if strategy=="expand" and labels and not d.get("network_focus"):
        for label in labels:
            candidates=[o for o in (draft or {}).get("operations",[]) if o["kind"].endswith("CONCEPT") and o["label"]==label]
            formal=await rows(db,"""SELECT n.id FROM v1_concept n JOIN studio_chat c ON n.graph_id=c.graph_id
                  WHERE c.id=:chat AND n.label=:label AND n.deleted_at IS NULL LIMIT 2""",chat=chat_id,label=label)
            if not candidates and not formal:
                clarify("扩展目标在当前候选或正式图谱中不存在")
            if len(candidates)>1 or len(formal)>1 or (candidates and formal and candidates[0].get("entity_id")!=str(formal[0]["id"])):
                clarify("同名节点存在身份冲突，请先完成审核或消歧")
    d["labels"]=labels
    return body


async def recheck(db, chat_id, body, plan, knowledge):
    d=plan.decision
    if not d:
        return
    if d["graph_revision"]!=knowledge["knowledge_revision"]:
        raise Problem(409,REFRESH)
    if all(a.kind=="QUESTION" for a in plan.actions) and not d.get("snapshot_hash"):
        return  # A running task may complete while an independent question is being answered.
    if d.get("network_focus") and d["references"][0]["kind"] in ("candidate","network"):
        ref=d["references"][0]
        valid=await one(db, """SELECT t.id FROM studio_agent_task t JOIN studio_chat other ON other.id=t.chat_id
            JOIN studio_chat local ON local.graph_id=other.graph_id AND local.owner_user_id=other.owner_user_id
            WHERE local.id=:chat AND t.id=:task AND t.revision=:v AND t.status='REVIEW' FOR SHARE OF t""",
            chat=chat_id,task=UUID(ref["task_id"]),v=ref["version"])
        if not valid:
            raise Problem(409,"节点已变化，请刷新图谱后重试")
    if body.task_id:
        current=await one(db,"""SELECT status,revision,deferred_revision FROM studio_agent_task
                 WHERE id=:id AND chat_id=:chat FOR UPDATE""",id=body.task_id,chat=chat_id)
        if not current or (current["status"],current["revision"],current["deferred_revision"]) != (
                d["status"],d["revision"],d["deferred"]):
            clarify(REFRESH)
        if d.get("snapshot_hash"):
            snap=await snapshot(db,chat_id,body.task_id,body.base_revision)
            if not snap or snap["snapshot_hash"]!=d["snapshot_hash"]:
                clarify(REFRESH)
