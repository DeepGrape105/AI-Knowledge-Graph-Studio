"""Chat attachments materialize into the shared, retention-aware document catalog."""
import hashlib
import os
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePath
from uuid import uuid4

from pypdf import PdfReader

from .db import Problem, execute, one, rows

MAX_FILE_BYTES = 5 * 1024 * 1024
CHUNK_CHARS = 2800
MAX_CHUNKS = 500
MAX_TEXT = 1_400_000


@dataclass(frozen=True)
class Upload:
    filename: str
    media_type: str
    format: str
    payload: bytes

    @property
    def sha256(self):
        return sha256(self.payload)


def sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def utf16_size(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def inspect(filename: str, media_type: str, payload: bytes) -> Upload:
    formats = {".txt": ("TXT", "text/plain"), ".md": ("MARKDOWN", "text/markdown"),
               ".markdown": ("MARKDOWN", "text/markdown"), ".pdf": ("PDF", "application/pdf")}
    if not filename or len(filename) > 240 or any(part in filename for part in ("/", "\\", "..", "\0")):
        raise Problem(422, "文件名无效")
    entry = formats.get(PurePath(filename).suffix.lower())
    if not entry:
        raise Problem(415, "支持 TXT、Markdown 和可提取文本的 PDF")
    fmt, canonical = entry
    if not payload or len(payload) > MAX_FILE_BYTES:
        raise Problem(422, "文件为空或超过 5 MiB")
    allowed = {canonical, "application/octet-stream", ""}
    if fmt == "MARKDOWN":
        allowed |= {"text/plain", "text/x-markdown"}
    if payload.startswith(b"%PDF-") != (fmt == "PDF") or media_type.split(";")[0].strip().lower() not in allowed:
        raise Problem(415, "文件内容与声明格式不一致")
    if fmt != "PDF":
        try:
            if "\0" in payload.decode("utf-8-sig"):
                raise ValueError("NUL")
        except ValueError as error:
            raise Problem(422, "文本附件须为 UTF-8 且不含 NUL") from error
    return Upload(filename, canonical, fmt, payload)


def normalize_lines(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def parse(payload: bytes, fmt: str):
    if fmt == "PDF":
        reader = PdfReader(BytesIO(payload), strict=False)
        if reader.is_encrypted or len(reader.pages) > 500:
            raise ValueError("加密 PDF 或页数超限")
        segments = []
        total = 0
        for number, page in enumerate(reader.pages, 1):
            text = normalize_lines(page.extract_text() or "").replace("\0", "").strip()
            if text:
                total += len(text) + 1
                if total > MAX_TEXT:
                    raise ValueError("解析文本超限")
                segments.append((text + "\n", number, ""))
    else:
        text = normalize_lines(payload.decode("utf-8-sig"))
        segments = [(text, None, "")]
        if fmt == "MARKDOWN":
            segments = []
            matches = list(re.finditer(r"(?m)^#{1,6}\s+([^\n]+)$", text))
            start, section = 0, ""
            for match in matches:
                segments.append((text[start:match.start()], None, section))
                start, section = match.start(), match[1].strip()[:240]
            segments.append((text[start:], None, section))

    parsed = "".join(text for text, _, _ in segments)
    if not parsed.strip() or len(parsed) > MAX_TEXT:
        raise ValueError("无可提取文本，或文本超过限额")
    chunks = []
    offset = 0
    for text, page, section in segments:
        start = 0
        while start < len(text):
            end = min(len(text), start + CHUNK_CHARS)
            if end < len(text):
                boundary = max(text.rfind("\n", start + CHUNK_CHARS // 2, end),
                               text.rfind("。", start + CHUNK_CHARS // 2, end),
                               text.rfind(". ", start + CHUNK_CHARS // 2, end))
                if boundary >= 0:
                    end = boundary + 1
            part = text[start:end]
            next_offset = offset + utf16_size(part)
            if part.strip():
                chunks.append({"content": part, "page": page, "section": section, "start": offset, "end": next_offset})
            start, offset = end, next_offset
    if len(chunks) > MAX_CHUNKS:
        raise ValueError("文档分块超过单次执行上限")
    return parsed, chunks


async def attach(db, message_id, upload: Upload):
    await execute(db, """INSERT INTO studio_attachment(message_id,filename,media_type,format,sha256,byte_size,payload)
        VALUES (:id,:name,:mime,:fmt,:sha,:size,:payload)""", id=message_id, name=upload.filename,
                  mime=upload.media_type, fmt=upload.format, sha=upload.sha256,
                  size=len(upload.payload), payload=upload.payload)


async def reserve_upload(db, owner, incoming):
    await execute(db, "SELECT pg_advisory_xact_lock(hashtextextended(CAST(:owner AS text),0))", owner=str(owner))
    totals = await one(db, """SELECT
        (SELECT coalesce(sum(byte_size),0) FROM v1_document_import WHERE owner_user_id=:owner
            AND payload_purged_at IS NULL) +
        (SELECT coalesce(sum(a.byte_size),0) FROM studio_attachment a JOIN studio_chat_message m ON m.id=a.message_id
            JOIN studio_chat c ON c.id=m.chat_id WHERE c.owner_user_id=:owner AND a.payload IS NOT NULL) AS bytes""",
                       owner=owner)
    quota = int(os.getenv("DOCUMENT_AGENT_MAX_OWNER_STORED_BYTES", "104857600"))
    if totals["bytes"] + incoming > quota:
        raise Problem(413, "文档存储配额不足")


async def materialize(db, run, upload, parsed, chunks):
    # Shared graph lock serializes Python imports. The legacy live-content unique index
    # also arbitrates a concurrent import through the Java entry point.
    await one(db, "SELECT id FROM v1_graph WHERE id=:id AND deleted_at IS NULL FOR UPDATE", id=run["graph_id"])
    source = uuid4()
    metadata = {"filename": upload["filename"], "mediaType": upload["media_type"],
                "sha256": upload["sha256"], "importedBy": "python-chat"}
    await execute(db, """INSERT INTO v1_source_document(id,graph_id,source_kind,source_ref,metadata)
                         VALUES (:id,:graph,'DOCUMENT_IMPORT',:name,:metadata)""", id=source, graph=run["graph_id"],
                  name=upload["filename"], metadata=metadata, json_fields=("metadata",))
    inserted = await execute(db, """INSERT INTO v1_document_import
        (id,graph_id,owner_user_id,source_document_id,client_request_id,content_sha256,original_filename,
         media_type,document_format,byte_size,raw_content,parsed_text,status,provider,model,base_knowledge_revision,
         total_chunks,completed_chunks,completed_at)
        VALUES (:id,:graph,:owner,:id,:id,:sha,:name,:mime,:fmt,:size,:payload,:parsed,'CANDIDATES_READY',
         'python-chat','document-parser',:base,:count,:count,now())
        ON CONFLICT (owner_user_id,graph_id,content_sha256) WHERE payload_purged_at IS NULL DO NOTHING""",
        id=source, graph=run["graph_id"], owner=run["owner_user_id"], sha=upload["sha256"],
        name=upload["filename"], mime=upload["media_type"], fmt=upload["format"], size=upload["byte_size"],
        payload=upload["payload"], parsed=parsed, base=run["base_knowledge_revision"], count=len(chunks))
    if inserted.rowcount:
        for index, chunk in enumerate(chunks):
            await execute(db, """INSERT INTO v1_document_chunk
                (id,document_id,owner_user_id,sequence_no,section_path,start_offset,end_offset,page_start,page_end,
                 content,content_sha256,status) VALUES (:id,:doc,:owner,:n,:section,:start,:end,:page,:page,:content,
                 :sha,'EXTRACTED')""", id=uuid4(), doc=source, owner=run["owner_user_id"], n=index,
                          sha=sha256(chunk["content"].encode()), **chunk)
    else:
        await execute(db, "DELETE FROM v1_source_document WHERE id=:id", id=source)
        existing = await one(db, """SELECT id,status FROM v1_document_import WHERE graph_id=:graph
            AND owner_user_id=:owner AND content_sha256=:sha AND payload_purged_at IS NULL FOR SHARE""",
                             graph=run["graph_id"], owner=run["owner_user_id"], sha=upload["sha256"])
        if not existing or existing["status"] != "CANDIDATES_READY":
            raise ValueError("相同文件的导入尚未就绪")
        source = existing["id"]
    await execute(db, "UPDATE studio_attachment SET document_id=:doc,payload=NULL WHERE message_id=:id",
                  doc=source, id=upload["message_id"])
    return source


async def document_chunks(db, run, source):
    return await rows(db, """SELECT c.id,c.content,c.start_offset,c.end_offset,c.section_path,c.page_start,
        c.content_sha256,d.id AS document_id,d.content_sha256 AS document_sha256,d.original_filename
        FROM v1_document_chunk c JOIN v1_document_import d ON d.id=c.document_id
        WHERE d.id=:id AND d.graph_id=:graph AND d.owner_user_id=:owner AND d.payload_purged_at IS NULL
        AND c.status='EXTRACTED' ORDER BY c.sequence_no LIMIT :limit""", id=source, graph=run["graph_id"],
                      owner=run["owner_user_id"], limit=MAX_CHUNKS + 1)
