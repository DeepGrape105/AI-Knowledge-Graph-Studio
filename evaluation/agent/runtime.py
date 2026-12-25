"""Isolated execution of studio planner or post-planning Worker, one new graph per trial."""
import asyncio
import json
import os
import secrets
import socket
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx

from studio import intent, workflow
from studio.context_budget import estimate
from studio.db import execute, one, rows, Problem
from studio.documents import attach, inspect
from studio.intent_policy import resolve_target
from studio.provider import Provider
from studio.repositories import queue
from studio.runtime_diagnostics import run_diagnostics
from studio.schemas import Message
from studio.worker import run_once

ENDPOINT = "https://api.siliconflow.cn/v1/chat/completions"


@contextmanager
def isolated_database():
    # Never run a worker against an existing queue, even when STUDIO_DATABASE_URL is set.
    with tempfile.TemporaryDirectory(prefix="studio-eval-") as tmp:
        directory = str(Path(tmp)/"db")
        password = secrets.token_hex(20)
        pw = Path(tmp)/"pass"
        pw.write_text(password, encoding="ascii")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        subprocess.run(["initdb", "-D", directory, "-U", "fixture", "-A", "scram-sha-256",
                        "--pwfile="+str(pw), "-E", "UTF8", "--locale=C"], check=True, stdout=subprocess.DEVNULL)
        command = ["pg_ctl", "-D", directory, "-w"]
        subprocess.run(command+["start", "-l", str(Path(tmp)/"log"), "-o", f"-h 127.0.0.1 -p {port}"], check=True)
        try:
            yield f"postgresql+asyncpg://fixture:{password}@127.0.0.1:{port}/postgres"
        finally:
            subprocess.run(command+["stop", "-m", "fast"], check=True)


async def seed(db, c, t):
    owner, graph, chat = uuid4(), uuid4(), uuid4()
    await execute(db, """INSERT INTO v1_graph(id,owner_user_id,creation_request_id,title,box_state)
        VALUES (:id,:owner,:id,'Eval','DRAFT')""", id=graph, owner=owner)
    await execute(db, """INSERT INTO studio_chat(id,graph_id,owner_user_id,title)
        VALUES (:id,:graph,:owner,'Eval')""", id=chat, graph=graph, owner=owner)

    async def task(items, *, final=False, parent=None, active=False):
        tid = uuid4()
        kind = "DOCUMENT" if c.source and active else "BRAINSTORM"
        await execute(db, """INSERT INTO studio_agent_task(id,chat_id,intent,status,revision,parent_task_id)
            VALUES (:id,:chat,:kind,:status,:n,:parent)""", id=tid, chat=chat, kind=kind,
            status="FINALIZED" if final else "WORKING" if active else "FAILED", n=len(items), parent=parent)
        for i, content in enumerate(items, 1):
            mid = uuid4()
            await execute(db, """INSERT INTO studio_chat_message(id,chat_id,role,content,intent)
                VALUES (:id,:chat,'user',:text,:kind)""", id=mid, chat=chat, text=content, kind=kind)
            if kind == "DOCUMENT":
                await attach(db, mid, inspect("fixture.txt", "text/plain", c.source.encode()))
            await execute(db, """INSERT INTO studio_task_revision(task_id,number,message_id,instructions,
                base_knowledge_revision,mode,attachment_message_id)
                VALUES (:id,:n,:mid,:items,0,:mode,:attachment)""", id=tid, n=i, mid=mid, items=items[:i],
                mode="START" if i == 1 else "RESTART", attachment=mid if kind == "DOCUMENT" else None,
                json_fields=("items",))
        return tid

    if c.intent:
        first = await task(["合成巡检甲"], final=c.final)
        await task(["合成巡检乙"])
        return chat, first
    if c.decoy:
        await task([c.instructions[0], c.decoy])
    if c.existing:
        entity = uuid4()
        t["entity_ids"].append(str(entity))
        await execute(db, """INSERT INTO v1_concept(id,graph_id,label,definition)
            VALUES (:id,:graph,:label,'沿海气流')""", id=entity, graph=graph, label=c.existing)
    parent = None
    if c.parent:
        parent = await task([c.parent], final=True)
        cid = uuid4()
        labels = ["永久供电"] if c.id == "rejected" else ["光能","水","永久供电"]
        ops = [dict(id=str(uuid4()), kind="CREATE_CONCEPT", label=s) for s in labels]
        await execute(db, """INSERT INTO studio_change_set(id,task_id,revision,base_knowledge_revision,
            operations,snapshot_hash,status) VALUES (:id,:task,1,0,:ops,:hash,'FINALIZED')""",
            id=cid, task=parent, ops=ops, hash="0"*64, json_fields=("ops",))
        await execute(db, """INSERT INTO studio_finalize_receipt(change_set_id,chat_id,request_id,
            fingerprint,snapshot_hash,decisions,result_knowledge_revision) VALUES (:id,:chat,:req,:hash,:hash,:d,0)""",
            id=cid, chat=chat, req=uuid4(), hash="0"*64,
            d={op["id"]: "REJECTED" if op == ops[-1] else "APPROVED" for op in ops}, json_fields=("d",))
    tid = await task(c.instructions, parent=parent, active=True)
    rid = uuid4()
    await queue(db, tid, rid, len(c.instructions))
    return chat, rid


def mock_reply(c, stage, body):
    if stage == "research":
        if c.tools and not any(m["role"] == "tool" for m in body["messages"]):
            return {"tool_calls":[dict(id=f"t{i}", type="function", function=dict(name=n,arguments=json.dumps(a)))
                                  for i,(n,a) in enumerate(c.tools)]}
        return {"content":"done"}
    quotes = [c.quote or c.source] if c.source else []
    graph = dict(concepts=[dict(label=s, quotes=quotes) for s in c.mock_labels], relations=[])
    if c.edge:
        a, label, b = c.edge
        graph["relations"].append(dict(source=a, target=b, label=label, category="RELATED_TO", quotes=quotes))
    if c.description:
        graph["assertions"] = [dict(description=c.description, quotes=quotes, participants=[
            dict(role=r, mention=c.mock_labels[i], concept=i) for i,r in enumerate(("ACTOR","TARGET"))])]
    if "CandidateDraft" in body["messages"][0]["content"]:
        graph["outcome"] = "CANDIDATES"
        for edge in graph["relations"]:
            for side in ("source", "target"):
                edge[side] = c.mock_labels[edge[side]]
        for assertion in graph.get("assertions", []):
            for member in assertion["participants"]:
                member["concept"] = c.mock_labels[member["concept"]]
    return {"content":json.dumps(graph, ensure_ascii=False)}


async def planner(db, chat, first, c, t):
    from studio.conversation import planner_context
    body = Message(request_id=uuid4(), content=c.instructions[0], task_id=first if c.selected else None)
    ctx = await planner_context(db, chat, body.task_id, {"title":"Eval"}, {"title":"Eval"})
    t["planner_input"] = ctx
    try:
        plan = await intent.plan_message(body, ctx)
        if len(plan.actions) != 1:
            t.update(intent="COMPOSITE", completed=True)
            return
        action = plan.actions[0]
        t.update(intent=action.kind, action=action.content)
        if action.target:
            target = await resolve_target(db, chat, body, action, {})
            t["correct_target"] = target == first
        t["completed"] = True
    except Problem as exc:
        t["error"] = exc.code
        if exc.code == "INTENT_CLARIFICATION_REQUIRED":
            t.update(intent="CLARIFY", completed=True)


async def trial(sessions, c, number, live, remaining):
    t = dict(case=c.id, trial=number, id=str(uuid4()), split=c.split, completed=False, intent=None,
             calls=[], observations=[], operations=[], entity_ids=[], query="")
    async with sessions.begin() as db:
        chat, ref = await seed(db, c, t)
    original_post, prepare = Provider.post, workflow.build_context

    def capture_prepare(*args):
        state = prepare(*args)
        t["query"] = state["query"]
        return state

    async def post(provider, endpoint, body, *args):
        stage = "planner" if c.intent else "research" if body.get("tools") else "generate"
        cost = estimate(body)
        entry = dict(stage=stage, body=body, estimated_input=cost-body["max_tokens"])
        if live:
            if endpoint != ENDPOINT or remaining["calls"] < 1 or cost > remaining["tokens"]:
                t["cap_reached"] = True
                raise RuntimeError("Live cap reached")
            remaining["calls"] -= 1
            remaining["tokens"] -= cost
        t["calls"].append(entry)
        start = time.perf_counter()
        try:
            if live:
                response = await original_post(provider, endpoint, body, *args)
                data = response.json()
                entry["reply"] = {k:v for k,v in data["choices"][0]["message"].items()
                                  if k in ("content","tool_calls")}
                entry["usage"] = data.get("usage")
                return response
            entry["reply"] = mock_reply(c, stage, body)
            return httpx.Response(200, json={"choices":[{"message":entry["reply"]}]})
        finally:
            entry["ms"] = round((time.perf_counter()-start)*1000, 2)

    start = time.perf_counter()
    # This legacy runner and its frozen grader speak the complete V38 CandidateDraft.
    # Generate-stage A/B/C/D comparisons use ablation.py instead.
    with (patch.dict(os.environ, {"STUDIO_GENERATION_VARIANT":"A"}),
          patch.object(Provider,"post",post), patch.object(workflow,"build_context",capture_prepare)):
        if c.intent:
            with patch.dict(os.environ, {"STUDIO_MODEL_URL": ENDPOINT if live else ""}):
                async with sessions() as db:
                    await planner(db, chat, ref, c, t)
        else:
            t["run_id"] = str(ref)
            for _ in range(12):
                await run_once(sessions, uuid4())
                async with sessions() as db:
                    row = await one(db, """SELECT status,extract(epoch FROM available_at-clock_timestamp()) AS delay
                        FROM studio_agent_run WHERE id=:id""", id=ref)
                if row["status"] != "QUEUED":
                    break
                await asyncio.sleep(max(0,float(row["delay"])))
            if row["status"] == "QUEUED":
                raise RuntimeError("Trial still queued, stopping to prevent cross-trial work")
            async with sessions() as db:
                diag = await run_diagnostics(db, chat, ref, 0, 100)
                t["diagnostics"] = {k:diag[k] for k in ("terminal","budget","revision_steps","attempt_totals")}
                t["ledger"] = await rows(db, """SELECT step_key,input_hash,status,attempt_count,error_code
                    FROM studio_agent_step WHERE task_id=:id ORDER BY step_key""", id=diag["run"]["task_id"])
                t["observations"] = await rows(db, """SELECT tool,input,output FROM studio_tool_observation
                    WHERE run_id=:id ORDER BY created_at,id""", id=ref)
                result = await one(db,"SELECT operations FROM studio_change_set WHERE run_id=:id", id=ref)
                t["outcome"] = diag["run"].get("outcome")
                t["outcome_message"] = (await one(db,"SELECT outcome_message FROM studio_agent_run WHERE id=:r",
                                                  r=ref))["outcome_message"]
                t["completed"] = diag["run"]["status"] == "DONE" and bool(t["outcome"])
                if result:
                    t["operations"] = result["operations"]
    t["ms"] = round((time.perf_counter()-start)*1000, 2)
    return t
