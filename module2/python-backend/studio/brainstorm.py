"""Optional single-topic path for providers with a low per-minute token quota."""
import os
import re


def direct_topic(text):
    return (os.getenv("STUDIO_FAST_BRAINSTORM") == "1"
            and os.getenv("STUDIO_ADMISSION_ENABLED") != "1"
            and bool(re.fullmatch(r"脑暴[：:][ \t]*[\w][\w +.#-]{0,59}", text)))


def empty_topic(run, context, has_documents):
    return (os.getenv("STUDIO_FAST_BRAINSTORM") == "1"
            and run["intent"] == "BRAINSTORM" and run["revision"] == 1
            and run["base_knowledge_revision"] == 0 and not has_documents
            and context["task"]["action"] == "CREATE_TASK"
            and not context.get("dependency_results") and not any(context["subgraph"].values())
            and direct_topic(run["instructions"][0]))
