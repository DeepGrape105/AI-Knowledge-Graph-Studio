"""Controlled HTTP integration smoke. No external transport or live campaign artifacts."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
from unittest.mock import patch
import httpx

from conversation_meter import Meter
import conversation_campaign as campaign


def check(groups):
    url="https://fixture.invalid/v1/chat/completions"
    cases={c["turn"]:c for c in campaign.manifest() if c["group"] in groups}
    with tempfile.TemporaryDirectory() as temp:
        out=campaign.ROOT/"evaluation/private/task11-controlled"
        out.mkdir(exist_ok=True,parents=True)
        meter=Meter(Path(temp)/"checks.db",1,url)

        async def scripted(self,request):
            assert str(request.url)==url
            row=cases[meter.turn]
            content=json.loads(request.content)
            system=content["messages"][0]["content"]
            if "PlannerDraft" in system:
                kind=row["expected_intent"]
                action=dict(kind=kind,content=row["text"],semantics=dict(strategy="lookup" if kind=="QUESTION" else "add"))
                if row["feature"]=="history":
                    action["semantics"]["previous_version"]=True
                if kind in ("IMPROVE","FOLLOW_UP"):
                    action["target"]=dict(kind="task_ref",ref="T2" if row["turn"]=="2.3" else "T1")
                if meter.turn=="7.3":
                    action.update(kind="IMPROVE",target={"kind":"unresolved"})
                if meter.turn=="7.5":
                    action["semantics"]["research"]="required"
                if meter.turn in ("7.1","7.2"):
                    topics=json.loads(content["messages"][1]["content"])["tasks"]
                    action["target"]["ref"]=next(t["ref"] for t in topics if "卷积" in t["topic"])
                response=json.dumps(dict(actions=[action]),ensure_ascii=False)
            elif meter.turn=="6.1":
                response="这是候选湿地。"
            elif meter.turn=="4.1":
                fact=dict(description="增强层承担拉伸载荷。",quotes=[campaign.DOC],
                          participants=[dict(mention=s,role=r,concept=s) for s,r in
                                        (("增强层","ACTOR"),("拉伸载荷","TARGET"))])
                response=json.dumps(dict(concepts=[dict(label=s,quotes=[campaign.DOC]) for s in
                                                ("增强层","拉伸载荷")],assertions=[fact],relations=[]),ensure_ascii=False)
            elif meter.turn=="4.3" and not content.get("tools"):
                response=json.dumps(dict(concepts=[dict(label="基体",quotes=[campaign.DOC])],relations=[]),ensure_ascii=False)
            elif content.get("tools"):
                response="ready"
            else:
                labels={"1.1":["光伏发电","光能","电能"],"1.2":["硅片"],"1.4":["光子"],
                        "1.5":["电网"],"2.1":["卷积神经网络"],"2.2":["光伏发电","光能"],
                        "2.3":["池化"],"2.5":["计算机网络"],"3.1":["恒星"],"3.4":["白矮星","中子星"],
                        "3.5":["致密星"],"3.6":["红巨星"],"5.4":["轨道交通"],"5.5":["地铁"],"6.4":["湿地恢复"],"7.1":["池化层"],"7.2":["卷积核"],"7.5":["水生植物"]}[meter.turn]
                edges=[dict(source=source,target=labels[0],label="关联",category="RELATED_TO")
                       for source in {"1.4":["光能"],"1.5":["电能"],"3.5":["白矮星","中子星"]}.get(meter.turn,[])]
                response=json.dumps(dict(concepts=[dict(label=l,definition=l+"的测试定义") for l in labels],relations=edges),ensure_ascii=False)
            payload=dict(choices=[dict(message=dict(role="assistant",content=response))],usage=dict(total_tokens=200))
            if (meter.turn=="7.5" and content.get("tools") and
                    not any(m["role"]=="tool" for m in content["messages"])):
                payload["choices"][0]["message"]["tool_calls"]=[dict(id="graph1",type="function",
                    function=dict(name="search_graph",arguments=json.dumps(dict(query="湿地"))))]
            return httpx.Response(200,stream=httpx.ByteStream(json.dumps(payload).encode()))

        env={k:v for k,v in os.environ.items() if not k.startswith(("STUDIO_","SILICONFLOW_","TASK11_"))}
        env.update(STUDIO_MODEL_URL=url,STUDIO_MODEL_NAME=campaign.MODEL,STUDIO_MODEL_KEY="fixture")
        with patch.dict(os.environ,env,clear=True),patch.object(campaign,"OUT",out),patch.object(
                httpx.AsyncHTTPTransport,"handle_async_request",scripted),meter.intercept():
            for group in groups:
                meter.phase=1 if group<3 else 2
                with campaign.isolated() as db:
                    try:
                        asyncio.run(campaign.group_run([c for c in cases.values() if c["group"]==group],db,meter))
                    except Exception:
                        row=json.loads((out/(meter.turn+".json")).read_text(encoding="utf8"))
                        meter.db.close()
                        print({k:row.get(k) for k in ("turn","http","detail","assessment","steps","response")})
                        raise
        sources={r[0] for r in meter.db.execute("SELECT DISTINCT source FROM attempts")}
        assert {"llm_planner","candidate"}<=sources
        print("Controlled rehearsal passed",len(cases),"turns",meter.totals()[0],"synthetic attempts")
        meter.db.close()


if __name__=="__main__":
    import sys
    for batch in ([list(map(int,sys.argv[1:]))] if sys.argv[1:] else [[1,2],[3,5,7],[4,6]]):
        check(batch)
