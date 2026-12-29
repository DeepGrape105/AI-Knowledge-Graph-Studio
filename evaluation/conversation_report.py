"""Local, self-contained report. Never loads the model or a remote resource."""
from hashlib import sha256
from html import escape
import json
from pathlib import Path

PRIVATE = Path(__file__).resolve().parent / "private"
OUT = PRIVATE / "task11-02"


def audit():
    raw = json.loads((PRIVATE / "topic-live-20261229-170940/conversation.json").read_text(encoding="utf8"))
    ops = raw["turns"][6]["task"]["operations"]
    names = {o["id"]: o["label"] for o in ops}
    edges = [[names[e["source"]], e["label"], names[e["target"]], e["category"]]
             for e in ops if e["kind"] == "CREATE_RELATION"]
    if sha256(json.dumps(edges).encode()).hexdigest() != "3ea2c58ac8785598c8a82577942c60d0ce9bb8207371dcf839a65eb5d80c357d":
        raise ValueError("原始关系或顺序已变，需要重新审阅")
    # One-based indices apply only to this frozen historical sample.
    invalid = {6: "残缺谓语不能表示子类", 10: "属性不能表示子类", 23: "组成不能表示子类"}
    uncertain = {1: "补输入与输出角色", 2: "明确输送方及目的地", 3: "核对储存主体和对象",
                 4: "缺少释放对象，负载可能是接收方", 5: "供电过程需区分于因果",
                 7: "缺少作用结果", 9: "因果成立条件待核实", 11: "影响方向及对象不清",
                 12: "明确原因与结果方向", 17: "依赖对象需明确", 26: "区分产出与因果",
                 28: "缺少转换前后的形态"}
    return [dict(edge=e, verdict="错误" if i in invalid else "待核实" if i in uncertain else "通过",
                 note=invalid.get(i, uncertain.get(i, "方向可读，谓词与类别相容")))
            for i,e in enumerate(edges,1)]


def compare(rows, trace):
    """Join by directed triple, never by the adjusted category."""
    def key(e):
        return (e["source"],e["label"],e["target"])

    def indexed(edges):
        result={}
        for e in edges:
            if key(e) in result:
                raise ValueError("重复关系需要人工对齐")
            result[key(e)]=e
        return result

    raw=indexed(e for t in trace for e in t["raw_relations"])
    marked=indexed(e for t in trace for e in t["marked_relations"])
    final=indexed(trace[-1]["candidate_relations"])
    for row in rows:
        k=tuple(row["edge"][:3])
        if raw[k]["category"]!=row["edge"][3]:
            raise ValueError("历史审阅类别和模型原文不一致")
        row.update(raw=raw[k],marked=marked[k],candidate=final[k],
                   flagged=bool(marked[k]["review"]),
                   adjusted=raw[k]["category"]!=marked[k]["category"])
    if len(raw)!=len(rows) or set(raw)!=set(marked) or set(raw)!=set(final):
        raise ValueError("本样本包含未对齐关系")
    def count(group,flag):
        return sum(r["verdict"]==group and r["flagged"]==flag for r in rows)
    hit=count("错误",True)+count("待核实",True)
    flagged=count("通过",True)
    return dict(raw_count=len(raw),marked_count=len(marked),candidate_count=len(final),
                risk_recall=[hit,hit+count("错误",False)+count("待核实",False)],
                error_hits=count("错误",True),unmarked_errors=count("错误",False),
                unmarked_uncertain=count("待核实",False),false_positives=flagged,
                false_positive_rate=[flagged,flagged+count("通过",False)],
                adjusted=sum(r["adjusted"] for r in rows))


def main():
    data = json.loads((OUT / "scores.json").read_text(encoding="utf8"))
    m = data["metrics"]
    rows = audit()
    risks=compare(rows,data["recorded"][1])
    stats = {k:sum(row["verdict"] == k for row in rows) for k in ("通过","错误","待核实")}
    (OUT / "relation-audit.json").write_text(json.dumps(dict(counts=stats, risks=risks,rows=rows),
        ensure_ascii=False, indent=2), encoding="utf8")
    html = ["""<!doctype html><html lang=zh-CN><meta charset=utf-8>
    <meta name=viewport content="width=device-width,initial-scale=1"><title>会话编辑离线验收</title>
    <style>body{margin:auto;padding:4vw;max-width:960px;font:16px/1.7 system-ui;color:#17344a;background:#f4f7fa}
    h2{margin:2em 0 .6em}details,article{background:white;padding:12px 18px;margin:6px 0;border-radius:10px}
    summary{cursor:pointer}pre{white-space:pre-wrap;overflow-wrap:anywhere}b{color:#006963}
    section{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:8px}
    strong{font-size:26px;display:block}</style><b>TASK 11-02　/　离线验收</b><h1>会话路由与增量编辑</h1>
    <p>点击每一轮查看目标、引用、模型与工具调用、字段变化和正式修订。离线回放使用历史模型响应，无法推断线上模型准确率。历史 Token 不计入本轮。</p><section>"""]
    for name,key in [("离线意图","offline_intent"),("离线定位","offline_target"),
                     ("不必要澄清","offline_unnecessary_clarification"),("受控错写任务","wrong_task_writes"),
                     ("回放旧项完整保留","preservation"),("回放越权变化","unauthorized_changes"),
                     ("严格结构回放","strict_replay"),("谓词规则","predicate_triage")]:
        value=m[key]
        html.append(f"<article>{name}<strong>{' / '.join(map(str,value)) if isinstance(value,list) else value}</strong></article>")
    for title,key in [("受控预期定位","controlled_plan_matches"),("计划外修改","outside_plan"),("调度外修改","outside_schedule"),
                       ("回放错写","replay_wrong_task_writes"),("风险检出","risk_recall"),("未标记错误","unmarked_errors"),
                       ("待核实未检出","unmarked_uncertain"),("误报","false_positives")]:
        v=risks[key] if key in risks else m[key]
        html.append(f"<article>{title}<strong>{' / '.join(map(str,v)) if isinstance(v,list) else v}</strong></article>")
    html.append("</section><p>风险分母为原始错误与待核实之和。每条关系保留模型输出、程序标记和最终送审版本。降级不改变原始评分。</p>")
    def group(title, items):
        html.append(f"<h2>{escape(title)}</h2>")
        for n,item in enumerate(items,1):
            text = item.get("input") or item.get("text") or " · ".join(item["edge"])
            label = item.get("kind") or item.get("intent") or item.get("verdict") or "澄清"
            html.append(f"<details><summary>{n:02}　<b>{escape(label)}</b>　{escape(text)}</summary>"
                        f"<pre>{escape(json.dumps(item, ensure_ascii=False, indent=2))}</pre></details>")
    counts=m["sources"]
    html.append(f"<p>历史回放含 {counts['shortcut']} 次快捷操作、{counts['offline_replay']} 次离线路由。"
                f"另有 {counts['controlled_planner']} 轮受控 Planner。真实 Planner、Research 和生成本轮均未执行。</p>")
    for stamp,trace in zip(("133329","170940"),data["recorded"]):
        group(f"真实轨迹离线回放 · {stamp}",trace)
    group("受控 Planner 派发",data["controlled"])
    group("无模型路由",data["offline_cases"])
    html.append("<p>以下为历史第五版原始关系的单次文本审阅。检查方向、角色和类别，待核实项不计为通过。未验证科学事实。</p>")
    group("历史关系 · "+"　".join(f"{k} {v}" for k,v in stats.items()),rows)
    (OUT/"report.html").write_text("".join(html)+"</html>",encoding="utf8")
    print(stats,risks)


if __name__ == "__main__":
    main()
