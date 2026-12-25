from .assertions import KINDS
from .db import Problem


def check_approvals(approved, decisions):
    for operation in approved:
        if operation.get("blockers"):
            raise Problem(422, f"候选操作被阻塞：{operation['blockers'][0]}")
        if any(decisions.get(op_id) != "APPROVED" for op_id in operation.get("depends_on", [])):
            raise Problem(422, "批准恢复操作需要同时批准所列依赖")
        if operation["kind"] in {"CREATE_RELATION", "BIND_RELATION"} and any(
                decisions.get(operation[end]) != "APPROVED" for end in ("source", "target")):
            raise Problem(422, "批准关系需要同时批准两个端点")
        if operation["kind"] in KINDS and any(decisions.get(item["concept_operation"]) != "APPROVED"
                                             for item in operation["participants"] if item["concept_operation"]):
            raise Problem(422, "批准断言需要同时批准所引用的参与概念")
