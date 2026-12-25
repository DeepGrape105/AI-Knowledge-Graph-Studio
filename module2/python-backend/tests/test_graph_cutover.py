import asyncio
import time
from uuid import uuid4

import jwt
import pytest

from studio.agent import Agent
from studio.db import one
from studio.worker import run_once
from test_studio import scenario


async def create_graph(f, title):
    request = {"title": title, "clientRequestId": str(uuid4())}
    response = await f.client.post("/api/graph/v1", json=request)
    assert response.status_code == 200, response.text
    snapshot = response.json()
    assert snapshot["view"]["id"] == snapshot["defaultViewId"]
    graph = snapshot["graph"]["id"]
    return graph, f"/api/graph/v1/{graph}", request


async def concept(f, path, label, revision, op_id=None):
    body = {"expectedKnowledgeRevision": revision, "label": label, "id": str(uuid4())}
    headers = {"X-Operation-Id": op_id} if op_id else {}
    result = await f.client.post(path + "/concepts", json=body, headers=headers)
    assert result.status_code == 200, result.text
    return result.json()["id"], body


@scenario
async def test_graph_cutover_manual_revisions_and_receipts(f):
    graph, path, creation = await create_graph(f, "Migrated graph")
    op_id = str(uuid4())
    concept_id, request = await concept(f, path, "Battery", 0, op_id)
    replay = await f.client.post(path + "/concepts", json=request, headers={"X-Operation-Id": op_id})
    assert replay.json() == {"id": concept_id}
    receipt = await f.client.get(f"{path}/operations/{op_id}")
    assert receipt.json() == {"operationId": op_id, "resultRevision": 1, "domain": "KNOWLEDGE"}
    mismatch = await f.client.post(path + "/concepts", json={**request, "label": "Different"},
                                  headers={"X-Operation-Id": op_id})
    assert mismatch.status_code == 409
    responses = await asyncio.gather(
        f.client.put(f"{path}/concepts/{concept_id}", json={"expectedKnowledgeRevision": 1, "label": "Cell"}),
        f.client.put(f"{path}/annotations/{concept_id}", json={"expectedAnnotationRevision": 0, "content": "<p>note</p>"}),
        f.client.put(f"{path}/positions/{concept_id}", json={"expectedViewRevision": 0, "x": 42, "y": -3}),
    )
    assert all(response.status_code == 204 for response in responses), [response.text for response in responses]
    view = (await f.client.get(path)).json()
    assert view["graph"]["knowledgeRevision"] == 2
    assert (view["graph"]["annotationRevision"], view["graph"]["viewRevision"]) == (1, 1)
    assert view["concepts"][0]["label"] == "Cell" and view["positions"][0]["x"] == 42
    old = (await f.client.get(path + "/history/knowledge/1/preview")).json()
    assert old["snapshot"]["concepts"][0]["label"] == "Battery"
    listing = await f.client.get(path + "/history/knowledge")
    assert [item["revision"] for item in listing.json()] == [2, 1, 0], listing.text
    diff = await f.client.get(f"{path}/history/knowledge/1/objects/CONCEPT/{concept_id}")
    assert "label" in diff.json()["changedFields"]
    between = await f.client.get(f"{path}/history/knowledge/1/objects/CONCEPT/{concept_id}?against=2")
    assert between.json()["historical"]["label"] == "Battery" and between.json()["current"]["label"] == "Cell"
    note = await f.client.post(f"{path}/history/annotation/0/restore/{concept_id}",
                               json={"expectedRevision": 1, "clientRequestId": str(uuid4())})
    assert note.status_code == 200 and note.json()["annotationRevision"] == 2, note.text
    assert (await f.client.get(f"{path}/annotations/{concept_id}")).status_code == 204
    layout = await f.client.post(f"{path}/history/view/0/restore",
                                 json={"expectedRevision": 1, "clientRequestId": str(uuid4())})
    assert layout.status_code == 200 and layout.json()["viewRevision"] == 2, layout.text
    assert (await f.client.get(path)).json()["positions"] == []

    renamed = await f.client.patch(path, headers={"X-Operation-Id": str(uuid4())},
                                   json={"title": "Renamed", "expectedTitle": "Migrated graph"})
    assert renamed.status_code == 200 and renamed.json()["title"] == "Renamed"
    again = await f.client.post("/api/graph/v1", json=creation)
    assert again.json()["graph"]["id"] == graph
    other = await f.client.get(path.replace(graph, str(uuid4())))
    assert other.status_code == 404
    foreign = jwt.encode({"sub": str(uuid4()), "exp": time.time() + 60},
                         "synthetic-studio-test-signing-key-32-bytes", algorithm="HS256")
    assert (await f.client.get(path, headers={"Authorization": f"Bearer {foreign}"})).status_code == 404
    delete_headers = {"X-Operation-Id": str(uuid4())}
    assert (await f.client.delete(path, headers=delete_headers)).status_code == 204
    assert (await f.client.delete(path, headers=delete_headers)).status_code == 204
    assert (await f.client.get(path)).status_code == 404
    assert all(row["id"] != graph for row in (await f.client.get("/api/graph/v1")).json())
    async with f.sessions() as db:
        journal = await one(db, """SELECT operation_id FROM v1_revision_journal
            WHERE graph_id=CAST(:id AS uuid) AND domain='KNOWLEDGE' AND revision=1""", id=graph)
        assert str(journal["operation_id"]) == op_id
        count = await one(db, "SELECT count(*) FROM studio_graph_lifecycle_event WHERE graph_id=CAST(:id AS uuid)", id=graph)
        assert count["count"] == 3


@scenario
async def test_graph_cutover_joint_restore_concept_relation_assertion(f):
    path = f"/api/graph/v1/{f.graph}"
    actor, _ = await concept(f, path, "Converter", 0)
    storage, _ = await concept(f, path, "Storage", 1)
    relation = await f.client.post(path + "/relations", json={
        "expectedKnowledgeRevision": 2, "sourceConceptId": actor, "targetConceptId": storage,
        "label": "supports", "category": "RELATED_TO"})
    assert relation.status_code == 200, relation.text
    relation_id = relation.json()["id"]
    result = await f.client.post(f.url + "/attachments",
        data={"request_id": str(uuid4()), "content": "抽取过程断言"},
        files={"attachment": ("facts.txt", b"Converter supports Storage", "text/plain")})
    assert result.status_code == 200
    assert await run_once(f.sessions, f.worker)
    candidate = (await f.state())["tasks"][0]
    root = next(item for item in candidate["operations"] if item["kind"] == "CREATE_ASSERTION")
    assertion_id = root["id"]
    url, payload = f.finalize(candidate)
    result = await f.client.post(url, json=payload)
    assert result.status_code == 200 and result.json()["knowledge_revision"] == 4, result.text
    historical = (await f.client.get(path + "/history/knowledge/4")).json()
    historical_preview = await f.client.get(path + "/history/knowledge/4/preview")
    assert historical_preview.status_code == 200, historical_preview.text
    assert {item["originalAvailability"] for item in historical_preview.json()["assertionEvidenceAvailability"]} == {"READABLE"}
    selected_binding = next(item for item in historical["assertionBindings"] if item["participantRelationId"])

    # A live Assertion protects its formal Concept from an isolated manual deletion.
    protected = await f.client.request("DELETE", f"{path}/concepts/{actor}", json={"expectedKnowledgeRevision": 4})
    assert protected.status_code == 409

    async def tombstone(self, context, research, chunk=None):
        return {"concepts": [], "relations": [], "assertions": [{"action": "DELETE", "target_id": assertion_id}]}
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Agent, "generate", tombstone)
        await f.submit(f"新任务：删除断言 {assertion_id}")
        assert await run_once(f.sessions, f.worker)
    candidate = (await f.state())["tasks"][0]
    url, payload = f.finalize(candidate)
    assert (await f.client.post(url, json=payload)).status_code == 200
    assert (await f.client.request("DELETE", f"{path}/relations/{relation_id}",
                                   json={"expectedKnowledgeRevision": 5})).status_code == 204
    assert (await f.client.request("DELETE", f"{path}/concepts/{actor}",
                                   json={"expectedKnowledgeRevision": 6})).status_code == 204
    objects = [{"entityKind": "RELATION", "entityId": relation_id},
               {"entityKind": "ASSERTION", "entityId": assertion_id, "bindingIds": [selected_binding["id"]]}]
    restore_path = path + "/history/knowledge/4/restore-candidate"
    async def propose(expected):
        response = await f.client.post(restore_path, json={"objects": objects, "expectedKnowledgeRevision": expected,
                                                            "clientRequestId": str(uuid4())})
        assert response.status_code == 200, response.text
        target = response.json()
        chat_url = f"/api/studio/graphs/{f.graph}/chats/{target['chat_id']}"
        state = await f.client.get(chat_url)
        batch = next(item for item in state.json()["tasks"] if item["id"] == target["task_id"])
        _, body = f.finalize(batch)
        return f"{chat_url}/changesets/{target['change_set_id']}/finalize", batch, body

    url, batch, body = await propose(7)
    assert {op["kind"] for op in batch["operations"]} == {"RESTORE_CONCEPT", "RESTORE_RELATION", "UPDATE_ASSERTION"}
    dep = next(op["id"] for op in batch["operations"] if op["kind"] == "RESTORE_CONCEPT")
    assert all(dep in op["depends_on"] for op in batch["operations"] if op["id"] != dep)
    blocked = await f.client.post(url, json={**body, "decisions": {**body["decisions"], dep: "REJECTED"}})
    assert blocked.status_code == 422, blocked.text
    assert (await f.client.put(f"{path}/concepts/{storage}", json={"label": "Storage",
                "definition": "Manual revision", "expectedKnowledgeRevision": 7})).status_code == 204
    stale = await f.client.post(url, json=body)
    assert stale.status_code == 409
    url, batch, body = await propose(8)
    response = await f.client.post(url, json=body)
    assert response.status_code == 200 and response.json()["knowledge_revision"] == 9, response.text
    assert response.json() == (await f.client.post(url, json=body)).json()
    now = (await f.client.get(path + "/history/knowledge/9")).json()
    assert {item["id"] for item in now["concepts"]} == {actor, storage}
    assert now["relations"][0]["id"] == relation_id
    assert now["assertions"][0]["entityVersion"] == 3 and not now["assertions"][0]["deleted"]
    assert len(now["assertionBindings"]) == 1
    assert now["assertionBindings"][0]["evidenceId"] == selected_binding["evidenceId"]
    assert (await f.client.get(path + "/history/knowledge/4")).json() == historical


@scenario
async def test_graph_cutover_manual_edit_invalidates_agent_candidate(f):
    path = f"/api/graph/v1/{f.graph}"
    await f.submit("脑暴：储能服务")
    assert await run_once(f.sessions, f.worker)
    candidate = (await f.state())["tasks"][0]
    assert candidate["base_knowledge_revision"] == 0
    await concept(f, path, "Manual commit", 0)
    url, body = f.finalize(candidate)
    result = await f.client.post(url, json=body)
    assert result.status_code == 409
    graph = (await f.client.get(path)).json()
    assert graph["graph"]["knowledgeRevision"] == 1
    assert [item["label"] for item in graph["concepts"]] == ["Manual commit"]
