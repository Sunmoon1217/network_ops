"""文档域共享逻辑：推送载荷、版本落库与图片附件打包（API 与 Celery 任务共用）。"""

import io
import zipfile
from pathlib import Path

from django.db import transaction

from docs.models import Document, DocumentRevision

PUSH_CONTENT_TYPES = {"md": "text/markdown", "html": "text/html", "pdf": "application/pdf"}


def push_name(doc: Document) -> str:
    """推送用文件名：产物是 md/html 时换成产物扩展名，pdf 直传用原名。"""
    if doc.target_format == "pdf":
        return doc.name
    stem = Path(doc.name).stem or doc.name
    return f"{stem}.{doc.target_format}"


def push_payload(doc: Document) -> tuple[str, bytes, str]:
    """推送内容：pdf 直传源文件，其余推转换产物。返回 (文件名, 字节, content_type)。"""
    if doc.target_format == "pdf":
        return doc.name, bytes(doc.source_file), PUSH_CONTENT_TYPES["pdf"]  # pyrefly: ignore[unnecessary-type-conversion]
    return push_name(doc), doc.converted.encode("utf-8"), PUSH_CONTENT_TYPES[doc.target_format]


def pack_attachments(attachments: dict[str, bytes]) -> bytes:
    """图片附件打包成一个 zip 存 ``pending_attachments``（空附件返回空字节）。"""
    if not attachments:
        return b""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, blob in attachments.items():
            zf.writestr(name, blob)
    return buf.getvalue()


def unpack_attachments(blob) -> dict[str, bytes]:
    """还原 ``pack_attachments`` 的产物（空字节 → 无附件）。"""
    if not blob:
        return {}
    with zipfile.ZipFile(io.BytesIO(bytes(blob))) as zf:
        return {name: zf.read(name) for name in zf.namelist()}


def apply_revision(
    doc: Document, note: str, user, *, edited: bool, converted: str | None = None, target_format: str | None = None, has_images: bool | None = None
) -> DocumentRevision:
    """落一份新版本快照并推进文档状态（回滚也走这里，历史不被改写）。

    产物变更后：已推送文档标 ``pending_sync``（等手动重推 update）；``edited``
    只反映本次动作（人工编辑 / 恢复到人工版本 = True，转换产出 = False）。
    """
    with transaction.atomic():
        if converted is not None:
            doc.converted = converted
        if target_format is not None:
            doc.target_format = target_format
        if has_images is not None:
            doc.has_images = has_images
        doc.edited = edited
        if doc.status == Document.STATUS_PUSHED:
            doc.pending_sync = True
        doc.latest_revision += 1
        doc.updated_by = user
        doc.save()
        rev = DocumentRevision.objects.create(
            document=doc,
            revision=doc.latest_revision,
            note=note[:200],
            converted=doc.converted,
            target_format=doc.target_format,
            has_images=doc.has_images,
            edited=edited,
            created_by=user,
        )
    return rev
