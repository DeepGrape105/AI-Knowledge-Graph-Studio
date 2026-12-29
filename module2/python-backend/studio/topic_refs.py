"""Request-local topic references. Only the server snapshot contains database keys."""
import re
from unicodedata import normalize

# Strip creation boilerplate, never guess a domain synonym by substring similarity.
PREFIX = re.compile(r"^(?:(?:新话题|新任务|脑暴|探索)[: ]+)?(?:请)?(?:帮我|为我)?(?:构建|创建|生成|建立|制作|绘制)(?:一个|一份)?(?:关于)?")
SUFFIX = re.compile(r"(?:的)?知识图谱[。.!！]?$")


def normalized(text):
    return " ".join(normalize("NFKC", text or "").casefold().split())


def subject(text):
    title = normalized(text)
    core = re.sub(r"^(?:新话题|新任务|脑暴|探索)\s*:\s*", "", title)
    core = PREFIX.sub("", core).strip()
    return SUFFIX.sub("", core).strip() or title


def scope(ctx):
    return {f"T{i}": task for i,task in enumerate(
        (t for t in ctx["tasks"] if t["intent"] != "RESTORE"), 1)}


def mentions(tasks, text):
    text = normalized(text)
    hits = []
    for task in tasks:
        key = subject(task["topic"])
        if not key:
            continue
        # ASCII words must be complete, including in mixed-language input.
        pattern = (r"(?<![a-z0-9])" if key[0].isascii() else "") + re.escape(key)
        if key[-1].isascii():
            pattern += r"(?![a-z0-9])"
        for match in re.finditer(pattern, text):
            hits.append((*match.span(), task["id"]))
    # Prefer a whole title to a nested shorter title at the same position.
    return {tid for a,b,tid in hits if not any(c<=a and b<=d and d-c>b-a for c,d,_ in hits)}
