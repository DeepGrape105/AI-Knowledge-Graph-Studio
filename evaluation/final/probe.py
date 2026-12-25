import sys,os
import httpx,time
from uuid import uuid4
def uid():return str(uuid4())
client=httpx.Client(base_url="http://127.0.0.1:13331/api",trust_env=False)
def login(name,key):
 return {"Authorization":"Bearer "+client.post("/auth/login",json=dict(usernameOrEmail=name,password=os.environ[key])).raise_for_status().json()["token"]}
client.headers.update(login("demo","STUDIO_DEMO_PASSWORD"))
g=sys.argv[1]
graph="/graph/v1/"+g
other=login("demo2","STUDIO_DEMO_SECONDARY_PASSWORD")
base="/studio/graphs/"+g
for path in (graph,base+"/shared-materials"):
 assert client.get(path,headers=other).status_code==404
old=client.get(graph).json()
assert client.post(graph+"/concepts",json=dict(id=uid(),label="过期",expectedKnowledgeRevision=0),headers={"X-Operation-Id":uid()}).status_code==409
chat=uid()
client.post(base+"/chats",json=dict(id=chat,title="混合验收")).raise_for_status()
url=base+"/chats/"+chat
body=dict(content="脑暴：光伏发电",request_id=uid())
first=client.post(url+"/messages",json=body).raise_for_status().json()
assert first==client.post(url+"/messages",json=body).raise_for_status().json()
for _ in range(40):
 state=client.get(url).json()
 task,=state["tasks"]
 if task["status"]=="REVIEW":break
 time.sleep(.5)
assert task["status"]=="REVIEW"
cs=url+"/changesets/"+task["change_set_id"]
obs=client.get(cs+"/observations").raise_for_status().json()
ranks=[node.get("ranks") for o in obs for node in o["output"].get("concepts",[]) if node["label"]=="光伏发电"]
print(ranks,flush=True)
assert any("vector" in r and "lexical" in r for r in ranks if r)
final=dict(request_id=uid(),snapshot_hash=task["snapshot_hash"],decisions={op["id"]:"REJECTED" for op in task["operations"]})
response=client.post(cs+"/finalize",json=final).raise_for_status()
assert client.post(cs+"/finalize",json=final).json()==response.json()
assert client.get(cs+"/references").status_code==404
assert client.get(url).json()["tasks"][0]["status"]=="FINALIZED"
assert old["graph"]["knowledgeRevision"]==client.get(graph).json()["graph"]["knowledgeRevision"]
print("PASS owner isolation, stale revision, message replay, RRF, rejected Finalize replay + terminal state")
