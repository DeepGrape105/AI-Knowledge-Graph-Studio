"""Bounded, extractive answers in the existing Chat transaction."""
import re
from uuid import uuid4

from .db import execute, one
from .repositories import event
from .retrieval import normalize, retrieve, subject

COUNT = re.compile(r"(?:多少(?:个|条)?|总数|数量|几[个条])\s*(?:正式)?(?:概念|关系|节点|边|断言)"
                   r"|(?:概念|关系|节点|边|断言)(?:的)?(?:总数|数量|有多少|有几)"
                   r"|how many (?:concepts|relations|nodes|edges|assertions)\b",re.I)


def quote(e):
    return f'「{e["excerpt"]}」〔来源 {e["source_id"]}，{e.get("locator") or e["id"]}〕'


def facts(graph,content):
    q=normalize(content)
    focus=subject(content)
    named=[c for c in graph["concepts"] if c["identity"]!="related"]
    exact=[c for c in named if c["matched"]==focus]
    named=exact or [c for c in named if c["matched"] in q]
    ambiguous=[c for c in named if c["identity"]=="ambiguous"]
    if ambiguous:
        options="、".join(f'{c["label"]}（{c["disambiguation"] or c["definition"] or c["id"]}）'
                         for c in ambiguous)
        return f"匹配到多个正式概念，请明确所指。{options}", "NEED_CLARIFICATION"
    ids={c["id"] for c in named}
    # A definition request should not be answered by a coincidentally related edge.
    definitions=[f'{c["label"]}：{c["definition"]}〔概念 {c["id"]} v{c["entity_version"]}〕' for c in named if c["definition"]]
    if exact and definitions and not re.search(r"原文|引文|证据|出处|来源",q):
        return "\n".join(definitions),None
    evidence=[e for e in graph["evidence"] if e["can_quote"] and focus and focus in normalize(e["excerpt"])]
    if evidence and re.search(r"原文|引文|证据|出处|来源",q):
        return "\n".join(dict.fromkeys(quote(e) for e in evidence[:4])),None

    quantity=re.search(r"多少|几升|how much|how many",q)
    edges=[e for e in graph["relations"] if
           (e["channel"]=="relation_label" and normalize(e["label"]) in q
            and (not ids or ids <= {e["source_concept_id"],e["target_concept_id"]}))
           or (re.search(r"关系|连接|路径|两跳|二跳|邻居",q) and ids and
               (ids <= {e["source_concept_id"],e["target_concept_id"]} or
                (re.search(r"路径|两跳|二跳",q) and e["channel"] in ("neighbor","second_hop"))))]
    if edges and not quantity:
        return "\n".join(f'{e["source_label"]} → {e["label"]} → {e["target_label"]}〔关系 {e["id"]} v{e["entity_version"]}〕' for e in edges[:8]),None
    if not quantity and definitions and re.search(r"^(解释|请解释|什么是|what is)",q):
        return "\n".join(definitions),None

    facts=[]
    for a in graph["assertions"]:
        description=a["description"] or ""
        participants={str(p["conceptId"]) for p in a["participants"]}
        if ids and not {str(i) for i in ids} <= participants:
            continue
        if not ids and not (a["channel"]=="id" or (focus and focus in normalize(description))
                            or a["score"]>=2):
            continue
        if quantity:
            # A participant match alone cannot establish a measurement or its conditions.
            unit=re.search(r"(?:多少|几)\s*(毫升|升|千克|公斤|分钟|小时|千瓦|°c|%)",q)
            if not re.search(r"\d+(?:\.\d+)?\s*"+(re.escape(unit[1]) if unit else ""),normalize(description)):
                continue
        if a["channel"]!="id":
            residual=re.sub(r"^(?:请问|问:)|多少|几|了|什么|的|how much|how many|[?，。,\s]", "", q)
            for c in named:
                residual=residual.replace(c["matched"],normalize(c["label"]))
            source=re.sub(r"[,，。\s]","",normalize(description))
            if quantity:
                source=re.sub(r"\d+(?:\.\d+)?(?=毫升|升|千克|公斤|分钟|小时|千瓦|°c|%)","",source)
            # When a question omits the actor, the stored actor may intervene after the condition.
            for p in a["participants"]:
                if p["role"]=="ACTOR" and p["mentionText"] and str(p["conceptId"]) not in {str(i) for i in ids}:
                    source=source.replace(normalize(p["mentionText"]), "")
            if not residual or residual not in source:
                continue
        suffix=f'〔正式断言 {a["id"]} v{a["entity_version"]}〕'
        for binding in a["evidence"]:
            if binding["can_quote"]:
                label={"DIRECT_SUPPORT":"直接支持","CONTRADICTION":"反证","QUALIFICATION":"限定",
                       "CONTEXTUAL_SUPPORT":"背景证据","MENTION":"提及","ATTRIBUTED_REPORT":"转述"}.get(
                    binding["relationType"],binding["relationType"])
                suffix+=f' {label} {quote(binding)}'
        facts.append(f"{description} {suffix}")
    if facts:
        return "\n".join(facts),None
    if evidence and not quantity:
        return quote(evidence[0]),None
    return None,"INSUFFICIENT_EVIDENCE"


async def answer_question(db, graph_id, chat_id, title, content, message_id, action_id, prior_answers,
                          task_id=None, base_revision=None, prepared=None):
    # commit_plan already owns the Chat and graph locks. Recover scope without taking another connection.
    scope=await one(db,"""SELECT c.graph_id,c.owner_user_id,g.knowledge_revision AS base_knowledge_revision
        FROM studio_chat c JOIN v1_graph g ON g.id=c.graph_id AND g.owner_user_id=c.owner_user_id
        WHERE c.id=:chat AND c.graph_id=:graph AND g.deleted_at IS NULL""",chat=chat_id,graph=graph_id)
    if not scope:
        raise ValueError("Invalid Chat graph scope")
    outcome=None
    from .topics import snapshot
    from .answers import describe
    draft = await snapshot(db, chat_id, task_id, base_revision) if task_id else None
    candidate = prepared or (describe(draft, content) if draft else None)
    if candidate:
        answer = candidate
    elif COUNT.search(content) and re.match(
            r"^(?:请问|请统计|统计|问[：:])?\s*(?:当前|这个|本|该)?(?:正式)?(?:知识)?(?:图谱|图中|图里)?"
            r"(?:中|内|里|的)?(?:一共|总共|共有|有|共)?\s*(?:多少|几|概念|关系|节点|边|断言|how many)", content.strip(),re.I):
        totals=await one(db, """SELECT
            (SELECT count(*) FROM v1_concept WHERE graph_id=:id AND deleted_at IS NULL) AS concepts,
            (SELECT count(*) FROM v1_relation WHERE graph_id=:id AND deleted_at IS NULL) AS relations,
            (SELECT count(*) FROM v1_canonical_assertion WHERE graph_id=:id AND deleted_at IS NULL) AS assertions""",
                         id=graph_id)
        answer=f"当前正式图谱「{title}」有 {totals['concepts']} 个概念、{totals['relations']} 条关系和 {totals['assertions']} 条断言。"
    else:
        query="\n".join([content,*prior_answers])
        graph=await retrieve(db,scope,query)
        answer,outcome=facts(graph,content)
        if not answer:
            answer=f"图谱「{title}」中没有找到足以回答该问题的正式知识或证据。"
    await execute(db, """INSERT INTO studio_chat_message(id,chat_id,role,content,intent,created_at)
        VALUES (:id,:chat,'assistant',:content,'QUESTION',clock_timestamp())""",
                  id=uuid4(), chat=chat_id, content=answer)
    await event(db, chat_id, "message", intent="QUESTION", message_id=str(message_id),
                action_id=action_id, answer=answer, outcome=outcome)
    return {"answer": answer, **({"outcome": outcome} if outcome else {})}
