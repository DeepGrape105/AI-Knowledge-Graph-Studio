"""Optional single-topic path for providers with a low per-minute token quota."""
import os
import re


def direct_topic(text):
    return (os.getenv("STUDIO_FAST_BRAINSTORM") == "1"
            and os.getenv("STUDIO_ADMISSION_ENABLED") != "1"
            and bool(re.fullmatch(r"脑暴[：:][ \t]*[\w][\w +.#-]{0,59}", text)))


def empty_topic(run, context, has_documents):
    edit = run.get("edit") or {}
    if (edit.get("normalization") == "new_subject" and edit.get("research") == "auto"
            and edit.get("strategy") == "add" and not edit.get("references")
            and run["intent"] == "BRAINSTORM" and (run["revision"] == 1 or run.get("retry_initial")) and run["base_knowledge_revision"] == 0
            and context["task"]["action"] == "CREATE_TASK" and not has_documents
            and not context.get("dependency_results") and not context.get("prior_candidate")
            and not context.get("shared_attachments") and not any(context["subgraph"].values())):
        return True
    return (os.getenv("STUDIO_FAST_BRAINSTORM") == "1"
            and run["intent"] == "BRAINSTORM"
            and run["base_knowledge_revision"] == 0 and not has_documents
            and not any(context["subgraph"].values())
            and ((run["revision"] == 1 and context["task"]["action"] == "CREATE_TASK" and not context.get("dependency_results")
                  and direct_topic(run["instructions"][0]))
                 or (run["revision"] > 1 and context["task"]["action"] == "IMPROVE" and context.get("prior_candidate")
                     and context.get("scope", {}).get("source") not in ("graph", "shared")
                     and direct_topic(run["instructions"][0]))))
