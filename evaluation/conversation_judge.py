"""Score intended scope independently of scheduler agreement."""


def judge(row):
    expected = row["expected_target"]
    planned = row.get("planned_target")
    scheduled = row.get("scheduled_target")
    actual = set(row["actually_modified"])
    created = set(row.get("created_tasks", []))
    kind = row["expected_intent"]
    readonly = kind in ("QUESTION", "CLARIFY", "REJECT")
    new = kind in ("FOLLOW_UP", "CREATE_TASK", "DOCUMENT")
    allowed = set() if readonly else created if new else {expected}
    planned_set = set() if not scheduled else {scheduled}
    return dict(plan_matches=planned == expected,
                schedule_matches=(not scheduled if readonly else scheduled in allowed),
                wrong_target_writes=sorted(actual-allowed),
                outside_schedule=sorted(actual-planned_set),
                outside_plan=sorted(actual-(created if planned=="new" or
                    (kind=="FOLLOW_UP" and planned==expected) else {planned})),
                effect_matches=(not actual if readonly else len(actual)==1 and actual==allowed))
