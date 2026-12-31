"""Public chat activity. Never forward raw tool arguments, prompts or diagnostic errors."""
from .db import rows

STAGES = {
    "retrieving": "检索图谱中的相关知识", "parsing": "解析上传的文档",
    "researching": "查找相关概念和关系", "generating": "整理候选知识",
    "extracting": "从文档中提取知识", "validating": "核对候选关系和证据",
}

# Only the events with user-visible transitions are replayed as activity.
VISIBLE = """(event_type='progress' OR (event_type='step' AND (
    payload->>'status'='RETRY_WAIT' OR (payload->>'status'='RUNNING' AND
    (payload->>'step_key'='generate/repair' OR payload->>'step_key' LIKE 'research/%/tool/%'
     OR (payload->>'attempt_no')::int > 1)))))"""


def activity(entry):
    data = entry["payload"]
    status = "active"
    stage = data.get("stage")
    label = STAGES.get(stage, "处理任务")
    extra = {}
    if entry["event_type"] == "step":
        if data.get("status") == "RETRY_WAIT":
            stage, status = "waiting", "waiting"
            label = "模型服务限流，将自动重试，无需重新发送" if data.get("error_code") == "HTTP_429" else "等待继续处理"
            extra["retry_at"] = data.get("next_attempt_at")
        elif data.get("step_key") == "generate/repair":
            stage, label = "repair", "修正未通过校验的候选"
        elif "/tool/" in data.get("step_key", ""):
            stage, label = "tool", "读取相关图谱或资料"
        else:
            stage, label = "retry", "重新尝试上一步"
    elif stage == "graph_refresh":
        label = (f"图谱已从第 {data['previous_revision']} 版更新到第 {data['knowledge_revision']} 版，"
                 f"正在重新检索和生成（第 {data['refresh_count']} 次）")
    elif stage == "graph_busy":
        label = "图谱持续更新，已停止自动重试。请等修改完成后再试"
    elif stage == "reference_changed":
        label = "引用的节点已变化或不再可用，请重新引用后发送"
    elif stage == "retrieved":
        if data.get("focus_label"):
            source = "正式图谱" if data.get("focus_origin") == "formal" else "待审核候选"
            label = f"已在{source}中定位「{data['focus_label']}」，正在扩展相邻知识"
        elif data.get("candidates"):
            label = f"已读取上一版候选中的 {data['candidates']} 个概念，正式图谱匹配 {data['matches']} 个"
        else:
            label = f"正式图谱匹配 {data['matches']} 个相关概念" if data["matches"] else "正式图谱暂无匹配，正在整理候选"
        if data["sources"]:
            label += f"，匹配到 {data['sources']} 段资料"
        status = "complete"
    elif stage == "summary":
        counts = data["counts"]
        if data.get("isolated"):
            extra["notice"] = (f"部分生成成功。{data['isolated']} 条关系未通过校验，已隔离，不会写入正式图谱。"
                               "可以继续发送「重新梳理这些概念之间的关系」。")
        text = "、".join(str(counts[k])+name for k,name in (
            ("CONCEPT"," 个概念"),("RELATION"," 条关系"),("ASSERTION"," 条断言")) if counts[k])
        label = "已核对" + text + "，等待审核"
        status = "complete"
    elif stage == "researching":
        label = f"第 {data.get('research_round', 1)} 轮 · 查找相关知识"
        if data.get("tools_total"):
            label += f"（已完成 {data.get('tools_done', 0)}/{data['tools_total']} 项查询）"
    elif stage == "extracting" and data.get("total"):
        extra.update(completed=data.get("chunk", 0), total=data["total"])
    return dict(id=str(entry["id"]), format="activity", task_id=data.get("task_id"),
                run_id=data.get("run_id"), revision=data.get("revision"), stage=stage,
                label=label, status=status, at=entry["created_at"].isoformat(), **extra)


async def hydrate(db, chat_id, tasks):
    by_run = {str(t["run_id"]):t for t in tasks if t.get("run_id")}
    if not by_run:
        return
    events = await rows(db, f"""SELECT e.* FROM unnest(CAST(:ids AS text[])) AS r(run)
        CROSS JOIN LATERAL (
            SELECT id,created_at,event_type,payload FROM studio_event_log
            WHERE chat_id=:chat AND payload ? 'run_id' AND payload->>'run_id'=r.run AND {VISIBLE}
            ORDER BY id DESC LIMIT 32
        ) e ORDER BY e.id""", chat=chat_id, ids=list(by_run))
    for row in events:
        item = activity(row)
        task = by_run[item["run_id"]]
        if item["revision"] == task["revision"]:
            task.setdefault("activity", []).append(item)
