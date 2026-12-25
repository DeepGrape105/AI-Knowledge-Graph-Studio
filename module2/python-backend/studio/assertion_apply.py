from uuid import UUID, uuid4

from .assertion_history import BINDING_KEYS, verify_restore
from .assertions import KINDS, members_for, verify_target, write
from .db import execute, fingerprint, one
from .evidence import record_binding, verify


def review_digest(snapshot):
    semantic = {key: value for key, value in snapshot.items() if key != "candidateRevision"}
    semantic["operations"] = [{key: value for key, value in op.items() if key != "candidateRevision"}
                              for op in snapshot["operations"]]
    return fingerprint(semantic)


async def draft(db, candidate, graph_id, owner, operation, entities):
    before = operation.get("base_assertion", {})
    deleted = operation["kind"] == "DELETE_ASSERTION"
    restored = operation.get("restore")
    if restored is not None:
        await verify_restore(db, graph_id, operation)
        members, relations = restored["participants"], restored["relations"]
    else:
        members, relations = members_for(operation, entities, before)
    assertion_id = operation["target_id"] or operation["id"]
    bindings = []
    seen = set()

    def add(item):
        key = (item["evidenceId"], item["participantRelationId"], item["relationType"])
        if key not in seen:
            seen.add(key)
            bindings.append(item)

    if restored is not None:
        for item in restored["evidenceBindings"]:
            add({key: item[key] for key in BINDING_KEYS})
    elif not deleted:
        relation_ids = {item["id"] for item in relations}
        for item in before.get("evidenceBindings", []):
            if item["participantRelationId"] is None or item["participantRelationId"] in relation_ids:
                add({key: item[key] for key in BINDING_KEYS})
        sources = [(None, operation["evidence"]), *[
            (resolved["id"], proposed["evidence"]) for resolved, proposed in zip(relations, operation["relations"])
        ]]
        for relation, citations in sources:
            for citation in citations:
                await verify(db, candidate, graph_id, owner, citation)
                evidence = await record_binding(db, candidate["id"], graph_id, operation["id"], citation)
                add({"evidenceId": evidence, "evidenceScope": "GRAPH_SHARED", "participantRelationId": relation,
                     "relationType": "CONTEXTUAL_SUPPORT"})
    state = {"id": assertion_id, "graphId": str(graph_id), "factType": operation["fact_type"],
             "description": restored["description"] if restored is not None else
                            (before["description"] if deleted else operation["description"]),
             "entityVersion": before.get("entityVersion", 0) + 1, "deleted": deleted,
             "participants": members, "relations": relations, "evidenceBindings": bindings}
    payload = {"payloadVersion": 1, "deleted": deleted}
    if before:
        payload.update(targetAssertionId=assertion_id, expectedEntityVersion=before["entityVersion"])
    else:
        payload["tempAssertionId"] = assertion_id
    if not deleted:
        payload.update(factType=state["factType"], description=state["description"],
                       participants=[{
                           "id": member["id"], "role": member["role"], "displayOrder": member["displayOrder"],
                           "mentionText": member["mentionText"], "conceptRef": (
                               {"kind": "EXISTING_CONCEPT", "conceptId": member["conceptId"]} if member["conceptId"]
                               else {"kind": "UNRESOLVED"}
                           ),
                       } for member in members],
                       relations=[{key: value for key, value in relation.items() if key != "removed"}
                                  for relation in relations], evidenceBindings=bindings)
    return state, payload


async def apply_assertions(db, candidate, graph_id, owner, operations, revision):
    assertions = [op for op in operations if op["kind"] in KINDS]
    if not assertions:
        return
    # The Python candidate is the user-visible review. Mirror its approved Assertion
    # operations into the native V2 proof/audit tables inside the same Finalize transaction.
    change = candidate["id"]
    request, batch = uuid4(), uuid4()
    params = {"change": change, "graph": graph_id, "owner": owner, "request": request, "batch": batch,
              "before": revision - 1, "revision": revision}
    context = {"pythonSnapshotHash": candidate["snapshot_hash"]}
    if candidate["intent"] == "RESTORE":
        context["restoredVersions"] = [{
            "assertionId": op["target_id"], "entityVersion": op.get("restore", {}).get("entityVersion"),
            "knowledgeRevision": op.get("history_revision", op.get("restore", {}).get("knowledgeRevision")),
            "bindingIds": [binding["bindingId"] for binding in op.get("restore", {}).get("evidenceBindings", [])],
        } for op in assertions]
    await execute(db, """INSERT INTO v1_graph_change_set(id,graph_id,owner_user_id,source_type,source_ref,
        source_context,base_knowledge_revision) VALUES (:change,:graph,:owner,:type,:ref,:context,:before)""",
        **params, type={"DOCUMENT": "TEXT_AGENT", "RESTORE": "HISTORY_RESTORE"}.get(candidate["intent"], "KEYWORD_AGENT"),
        ref=str(change), context=context, json_fields=("context",))
    receipt = {"changeSetId": str(change), "knowledgeRevision": revision}
    await execute(db, """INSERT INTO v1_change_apply_request(owner_user_id,request_id,change_set_id,graph_id,
        request_fingerprint,status,result_revision,result_payload)
        VALUES (:owner,:request,:change,:graph,:digest,'APPLIED',:revision,:receipt)""",
        **params, digest=fingerprint(context), receipt=receipt, json_fields=("receipt",))
    await execute(db, """INSERT INTO v1_change_audit_batch(id,change_set_id,graph_id,owner_user_id,
        apply_request_id,knowledge_revision_before,knowledge_revision_after)
        VALUES (:batch,:change,:graph,:owner,:request,:before,:revision)""", **params)
    # Validate the native approval before establishing any Binding for that operation.
    await execute(db, "SET CONSTRAINTS trg_v15_review_commit_guard IMMEDIATE")
    entities = {op["id"]: op.get("entity_id") or op["id"] for op in operations if op["kind"].endswith("CONCEPT")}
    for ordinal, op in enumerate(assertions):
        await verify_target(db, graph_id, op)
        state, payload = await draft(db, candidate, graph_id, owner, op, entities)
        operation, assertion = UUID(op["id"]), UUID(state["id"])
        is_update = op["kind"] != "CREATE_ASSERTION"
        operation_params = {**params, "operation": operation, "kind": op["kind"], "assertion": assertion,
                            "ordinal": ordinal, "review": uuid4(), "audit": uuid4()}
        await execute(db, """INSERT INTO v1_change_operation(id,change_set_id,graph_id,ordinal,operation_type,
            review_decision,status,target_entity_id,temp_entity_id,base_entity_version,proposed_fields)
            VALUES (:operation,:change,:graph,:ordinal,:kind,'APPROVED','APPROVED',:target,:temp,:version,:payload)""",
            **operation_params, target=assertion if is_update else None, temp=None if is_update else assertion,
            version=state["entityVersion"] - 1 if is_update else None, payload=payload, json_fields=("payload",))
        projection = await one(db, """SELECT v1_candidate_projection_for_review_v22(:change,:operation) AS snapshot,
            candidate_revision FROM v1_change_operation WHERE id=:operation""", **operation_params)
        snapshot = projection["snapshot"]
        await execute(db, """INSERT INTO v1_change_review_log(id,change_set_id,operation_id,actor_user_id,decision,
            decision_source,candidate_revision,candidate_hash,candidate_hash_version,candidate_snapshot,
            hash_algorithm,canonicalization_version)
            VALUES (:review,:change,:operation,:owner,'APPROVED','USER',:candidate_revision,:digest,2,
                :snapshot,'SHA-256',2)""", **operation_params, **projection, digest=review_digest(snapshot),
            json_fields=("snapshot",))
        await execute(db, """INSERT INTO v1_assertion_apply_proof(graph_id,change_set_id,operation_id,owner_user_id,
            request_id,review_log_id,candidate_revision,candidate_snapshot)
            VALUES (:graph,:change,:operation,:owner,:request,:review,:candidate_revision,:snapshot)""",
            **operation_params, **projection, json_fields=("snapshot",))
        await write(db, owner, graph_id, assertion, revision, state)
        await execute(db, """UPDATE v1_change_operation SET status='APPLIED',applied_entity_id=:assertion,
            updated_at=now() WHERE id=:operation""", **operation_params)
        await execute(db, """INSERT INTO v1_change_audit_item(id,audit_batch_id,operation_id,operation_type,
            entity_id,before_state,after_state) VALUES (:audit,:batch,:operation,:kind,:assertion,:old,:state)""",
            **operation_params, old=op.get("base_assertion", {}), state=state, json_fields=("old", "state"))
        for item in state["evidenceBindings"]:
            await execute(db, """INSERT INTO v1_assertion_evidence_binding
                (id,graph_id,assertion_id,entity_version,evidence_id,evidence_scope,participant_relation_id,
                relation_type,change_set_id,operation_id,review_log_id,audit_batch_id,audit_item_id)
                VALUES (:id,:graph,:assertion,:version,:evidence,:scope,:relation,:type,:change,:operation,
                    :review,:batch,:audit)""",
                **operation_params, id=uuid4(), version=state["entityVersion"], evidence=UUID(item["evidenceId"]),
                scope=item["evidenceScope"], type=item["relationType"],
                relation=UUID(item["participantRelationId"]) if item["participantRelationId"] else None)
    await execute(db, "UPDATE v1_graph_change_set SET status='APPLIED',updated_at=now() WHERE id=:change", **params)
