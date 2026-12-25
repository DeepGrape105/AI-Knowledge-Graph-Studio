"""Run from any directory with the Python backend virtual environment."""
import argparse
import asyncio
import hashlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]/"module2/python-backend"
sys.path.insert(0, str(BACKEND))
from grader import Case, aggregate, delivery, grade
from grader_v38 import score as grade_v38
from runtime import ENDPOINT, isolated_database, trial
from studio.db import database
from studio.migrate import migrate


def digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def load():
    dataset = json.loads((HERE/"cases.json").read_text(encoding="utf8"))
    cases = [Case.model_validate(row) for row in dataset["cases"]]
    if len({c.id for c in cases}) != len(cases):
        raise ValueError("Duplicate case")
    return dataset, {c.id:c for c in cases}


def configure(args):
    live = args.mode == "live"
    env = dict(STUDIO_MODEL_URL=ENDPOINT if live else "https://fixture.invalid",
               STUDIO_MODEL_NAME=args.model if live else "fixture", STUDIO_CONTEXT_TOKENS=str(args.context),
               STUDIO_EMBEDDING_URL="", STUDIO_MODEL_JSON_SCHEMA="0", STUDIO_MODEL_NO_THINKING="0",
               STUDIO_AGENT_MAX_OUTPUT_TOKENS="2500", STUDIO_ADMISSION_ENABLED="0",
               STUDIO_AGENT_RUN_MAX_TOKENS="150000", STUDIO_AGENT_RUN_MAX_MODEL_CALLS="30",
               STUDIO_AGENT_MAX_TOOL_CALLS="8")
    if live and (not args.allow_paid or not args.model or not os.getenv("SILICONFLOW_API_KEY")
                 or min(args.max_calls,args.max_tokens) <= 0):
        raise ValueError("Live requires --allow-paid, --model, SILICONFLOW_API_KEY and positive call/token caps")
    return env


async def execute(args, cases, dataset, env):
    remaining = dict(tokens=args.max_tokens, calls=args.max_calls)
    engine, sessions = database()
    result = dict(grader="v38",before_hash=digest(json.loads((BACKEND/"tests/context_before.json").read_text(encoding="utf8"))),
                  dataset=dataset["version"], dataset_hash=digest(dataset), mode=args.mode,
                  split=args.split, k=args.k, config=env,
                  caps=remaining.copy(), trials=[])
    try:
        await migrate(engine)
        for c in cases.values():
            if args.split != "all" and c.split != args.split:
                continue
            for i in range(1,args.k+1):
                if args.mode == "live" and (remaining["calls"] <= 0 or remaining["tokens"] < 2500):
                    raise ValueError("Live budget exhausted, incomplete experiment")
                t = await trial(sessions, c, i, args.mode == "live", remaining)
                if t.get("cap_reached"):
                    raise ValueError("Live budget exhausted, incomplete experiment")
                result["trials"].append(t)
                with (args.out/"partial.jsonl").open("a",encoding="utf8") as file:
                    file.write(json.dumps(t, ensure_ascii=False, default=str)+"\n")
    finally:
        await engine.dispose()
    return result


def report(data, cases, dataset, judge=None):
    if data["dataset_hash"] != digest(dataset):
        raise ValueError("Replay dataset mismatch")
    trials = data["trials"]
    expected = [(c.id,i) for c in cases.values() if data["split"] in ("all",c.split)
                for i in range(1,data["k"]+1)]
    if not expected or [(t["case"],t["trial"]) for t in trials] != expected or len(
            {t["id"] for t in trials}) != len(expected):
        raise ValueError("Incomplete or duplicate trials")
    before = json.loads((BACKEND/"tests/context_before.json").read_text(encoding="utf8"))
    if data["before_hash"] != digest(before):
        raise ValueError("V37 comparison snapshot changed")
    rows = []
    for t in trials:
        c = cases[t["case"]]
        grader = grade_v38 if data.get("grader") == "v38" else grade
        score = grader(c,t,dataset["confirmed_aliases"],judge)
        if c.id in before:
            b = before[c.id]
            score["before_missing"] = delivery(c,[b["research"],b["generate"]])
            for field in ("goal", "constraint"):
                term = getattr(c, field)
                if term:
                    score["before_"+field] = all(term in b[k][1]["content"] for k in ("research","generate"))
            score["before_query"] = b["query"]
            score["query"] = t["query"]
        calls = t["calls"]
        rows.append(dict(case=c.id, trial=t["trial"], split=c.split, id=t["id"], score=score,
                         control=c.control if data["mode"]=="offline" else "live",
                         ms=t["ms"], calls=len(calls), input_estimate=sum(x["estimated_input"] for x in calls),
                         reported_tokens=sum((x.get("usage") or {}).get("total_tokens",0) for x in calls) or None,
                         prompts=[digest(x["body"]["messages"][0]) for x in calls]))
    return dict(experiment={k:v for k,v in data.items() if k!="trials"}, summary=aggregate(rows),
                totals=dict(ms=round(sum(r["ms"] for r in rows),2),
                            calls=sum(r["calls"] for r in rows),
                            input_estimate=sum(r["input_estimate"] for r in rows)),
                splits={s:aggregate([r for r in rows if r["split"]==s]) for s in sorted({r["split"] for r in rows})},
                review={c.id:c.review for c in cases.values() if c.review and any(
                    r["case"]==c.id and r["score"]["pending"] for r in rows)}, trials=rows)


def markdown(r):
    a, e = r["summary"], r["experiment"]
    lines = [f"# Agent Evaluation · {e['dataset']} · {e['mode']}",
             "", "Offline 使用受控输出，统计结构和确定性断言。不能推算真实模型语义准确率。",
             "待判没有计为成功，失败可同时包含待复核语义。Pass@k 为至少一次成功，Pass^k 为全部成功。",
             "", f"共 {a['trials']} 次，{a['passed']} 通过，{a['failed']} 失败，{a['pending']} 待判。",
             "", "|分组|k|首次|整体|Pass@k|Pass^k|","|---|---:|---:|---:|---:|---:|"]
    for name, s in sorted(r["splits"].items()):
        lines.append(f"|{name}|{s['k']}|{s['first']:.1%}|{s['overall']:.1%}|{s['pass_at_k']:.1%}|{s['pass_power_k']:.1%}|")
    totals = r["totals"]
    lines += ["", f"请求 {totals['calls']} 次，输入保守估算 {totals['input_estimate']}，Trial 累计 {totals['ms']} ms。"]
    if e["mode"] == "offline":
        controls = [x for x in r["trials"] if x["control"] == "negative"]
        lines.append(f"刻意注入的负例被检出 {sum(x['score']['status']=='fail' for x in controls)}/{len(controls)} 次，明细用 * 标注。")
    lines += ["", "## 确定性检查", "", "|检查|通过 / 适用|","|---|---:|"]
    for k,(ok,n) in a["checks"].items():
        lines.append(f"|{k}|{ok}/{n}|")
    for k in ("concept","relation"):
        if k in a:
            lines += ["", k+" 宏平均 "+" / ".join(f"{m} {v:.2%}" for m,v in a[k].items())]
    lines += ["","## V37 首次交付对照", "", "|样例|旧版缺失|当前缺失|","|---|---|---|"]
    for item in r["trials"]:
        s = item["score"]
        if "before_missing" in s and item["trial"] == 1:
            lines.append(f"|{item['case']}|{s['before_missing']}|{s['missing']}|")
    for field in ("goal", "constraint"):
        paired = [x["score"] for x in r["trials"] if x["trial"] == 1 and "before_"+field in x["score"]]
        if paired:
            old = sum(s["before_"+field] for s in paired)
            new = sum(s["checks"][field] for s in paired)
            lines += ["", f"{field} 交付 {old}/{len(paired)} → {new}/{len(paired)}"]
    lines += ["", "## Trial 明细", "", "|场景|序号|结果|失败检查及线索|模型请求|输入估算|毫秒|",
              "|---|---:|---|---|---:|---:|---:|"]
    for item in r["trials"]:
        s = item["score"]
        why = s["failures"]+s.get("missing",[])+s.get("tool_errors",[])
        marker = "*" if item["control"] == "negative" else ""
        lines.append(f"|{item['case']}{marker}|{item['trial']}|{s['status']}|{', '.join(why)}|{item['calls']}|"
                     f"{item['input_estimate']}|{item['ms']}|")
    lines += ["","## 人工复核",""]+[f"- {k} · {v}" for k,v in r["review"].items()]
    return "\n".join(lines)+"\n"


def save(path, data):
    path.write_text(json.dumps(data,ensure_ascii=False,indent=2,default=str)+"\n",encoding="utf8")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode", choices=["offline","live","replay"])
    p.add_argument("--split",choices=["dev","holdout","all"],default="dev")
    p.add_argument("--k",type=int,default=1)
    p.add_argument("--context",type=int,default=64000)
    p.add_argument("--model")
    p.add_argument("--max-calls",type=int,default=0)
    p.add_argument("--max-tokens",type=int,default=0)
    p.add_argument("--allow-paid",action="store_true")
    p.add_argument("--trace",type=Path)
    p.add_argument("--out",type=Path,required=True)
    args = p.parse_args()
    dataset, cases = load()
    if args.mode == "replay":
        if not args.trace:
            p.error("--trace required")
        data = json.loads(args.trace.read_text(encoding="utf8"))
        args.out.mkdir(parents=True)
    else:
        if args.k < 1 or args.context < 1:
            p.error("Invalid k or context")
        env = configure(args)
        args.out.mkdir(parents=True)
        with isolated_database() as url, patch.dict(os.environ, {**env, "STUDIO_DATABASE_URL":url,
                "STUDIO_MODEL_KEY":os.getenv("SILICONFLOW_API_KEY","") if args.mode=="live" else ""}):
            data = asyncio.run(execute(args,cases,dataset,env))
        save(args.out/"trace.json",data)
        (args.out/"partial.jsonl").unlink()
    result = report(data,cases,dataset)
    save(args.out/"report.json",result)
    (args.out/"report.md").write_text(markdown(result),encoding="utf8")
    print(result["summary"])


if __name__ == "__main__":
    main()
