"""Review original model edges separately from risk annotations and published candidates."""
import json
from collections import Counter


def semantic_review(out, records):
    path=out/"verdicts.json"
    verdicts=json.loads(path.read_text(encoding="utf8")) if path.exists() else {}
    items=[]
    count=Counter()

    def matches(edge,others):
        return [item for item in others if all(item.get(k)==edge.get(k) for k in ("source","label","target"))]

    for row in records:
        for n,raw in enumerate(row.get("raw_relations",[]),1):
            if not isinstance(raw,dict):
                continue
            key=f"{row['turn']}.{n}"
            marks=matches(raw,row.get("marked_relations",[]))
            candidates=matches(raw,row.get("candidate_relations",[]))
            verdict=verdicts.get(key,"未审")
            if verdict not in ("通过","错误","待核实","未审"):
                raise ValueError("无效的原始关系审阅结果")
            count[verdict]+=1
            aligned=(len(marks)==1 and (marks[0].get("review") or {}).get("proposed",marks[0].get("category"))==raw.get("category"))
            flagged=bool(marks[0].get("review")) if aligned else None
            if not aligned:
                count["标记阶段无法唯一对齐"]+=1
            if verdict in ("错误","待核实"):
                count["风险"]+=1
                if flagged:
                    count["命中"]+=1
                else:
                    count["未标记"+verdict]+=1
            if flagged and verdict=="通过":
                count["误报"]+=1
            items.append(dict(key=key,raw=raw,verdict=verdict,flagged=flagged,marked=marks,candidate=candidates))
    result=dict(counts=dict(count),risk_recall=[count["命中"],count["风险"]],
                false_positive_rate=[count["误报"],count["通过"]],items=items)
    (out/"relation-review.json").write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf8")
    return result
