"""docs 域的 Celery 任务：文档转换与 Dify 推送。

两个任务都是**领域内普通任务**（不接 core 的 Task/Stage）：进度直接用
``Document.status`` 表达（converting → converted / convert_failed，
pushing → pushed / push_failed），接口层只在事务提交后投递（``transaction.on_commit``），
任务内先 ``select_for_update`` 校验状态再落库，重复投递 / 竞态都按 skipped 收场。
接口与任务的共用逻辑（推送载荷、版本快照、附件打包）在 ``docs.service``。
"""

import logging

from celery import shared_task
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from docs import dify
from docs.convert import ConvertError, convert
from docs.models import Document
from docs.service import apply_revision, push_payload, unpack_attachments

logger = logging.getLogger(__name__)


def _actor(user_id):
    return get_user_model().objects.filter(pk=user_id).first() if user_id else None


@shared_task(name="docs.convert_document")
def convert_document(doc_id: int, user_id: int | None, note: str = "") -> str:
    """转换文档：首转读 ``source_file``，重转读 ``pending_source_file``（成功才覆盖）。"""
    doc = Document.objects.filter(pk=doc_id).first()
    if doc is None or doc.status != Document.STATUS_CONVERTING:
        logger.info("文档 %s 不在转换中，跳过", doc_id)
        return "skipped"

    source = bytes(doc.pending_source_file) or bytes(doc.source_file)  # pyrefly: ignore[unnecessary-type-conversion]
    try:
        result = convert(doc.name, source, unpack_attachments(doc.pending_attachments))
    except ConvertError as e:
        with transaction.atomic():
            doc = Document.objects.select_for_update().filter(pk=doc_id).first()
            if doc is None or doc.status != Document.STATUS_CONVERTING:
                return "skipped"
            doc.status = Document.STATUS_CONVERT_FAILED
            doc.error = str(e)[:2000]
            doc.updated_by = _actor(user_id)
            doc.save(update_fields=["status", "error", "updated_by", "updated_at"])
        logger.warning("文档 %s 转换失败：%s", doc_id, e)
        return "failed"

    user = _actor(user_id)
    with transaction.atomic():
        doc = Document.objects.select_for_update().filter(pk=doc_id).first()
        if doc is None or doc.status != Document.STATUS_CONVERTING:
            return "skipped"
        initial = doc.latest_revision == 0
        doc.source_file = source
        doc.pending_source_file = b""
        doc.pending_attachments = b""
        doc.error = ""
        doc.updated_by = user
        # 重转的已推送文档：转换完成后恢复 pushed 并标待同步（下次推送走 update 原地更新）
        doc.status = Document.STATUS_PUSHED if doc.dify_document_id else Document.STATUS_CONVERTED
        apply_revision(
            doc,
            "初始转换" if initial else (note or "重新转换"),
            user,
            edited=False,
            converted=result.text,
            target_format=result.target_format,
            has_images=result.has_images,
        )
    logger.info("文档 %s 转换完成：%s", doc_id, result.target_format)
    return "converted"


@shared_task(name="docs.push_document")
def push_document(doc_id: int, user_id: int | None, is_update: bool) -> str:
    """推送 Dify：未推送 create、已推送 pending_sync 时按 document_id 原地 update。"""
    doc = Document.objects.filter(pk=doc_id).first()
    if doc is None or doc.status != Document.STATUS_PUSHING:
        logger.info("文档 %s 不在推送中，跳过", doc_id)
        return "skipped"

    filename, content, content_type = push_payload(doc)
    try:
        if is_update:
            if doc.target_format == "pdf":
                body = dify.update_document_by_file(doc.dify_document_id, filename, content, content_type)
            else:
                body = dify.update_document_by_text(doc.dify_document_id, filename, content.decode("utf-8"))
        elif doc.target_format == "pdf":
            body = dify.create_document_by_file(filename, content, content_type)
        else:
            body = dify.create_document_by_text(filename, content.decode("utf-8"))
    except dify.DifyError as e:
        user = _actor(user_id)
        with transaction.atomic():
            doc = Document.objects.select_for_update().filter(pk=doc_id).first()
            if doc is None or doc.status != Document.STATUS_PUSHING:
                return "skipped"
            if is_update:
                # 知识库里仍是旧版（文档还在），只记错误、保持待同步等重试
                doc.status = Document.STATUS_PUSHED
                doc.pending_sync = True
            else:
                doc.status = Document.STATUS_PUSH_FAILED
            doc.error = str(e)[:2000]
            doc.updated_by = user
            doc.save(update_fields=["status", "pending_sync", "error", "updated_by", "updated_at"])
        logger.warning("文档 %s 推送失败：%s", doc_id, e)
        return "failed"

    created = body.get("document") or {}
    user = _actor(user_id)
    with transaction.atomic():
        doc = Document.objects.select_for_update().filter(pk=doc_id).first()
        if doc is None or doc.status != Document.STATUS_PUSHING:
            return "skipped"
        doc.status = Document.STATUS_PUSHED
        doc.error = ""
        doc.pending_sync = False
        doc.dify_document_id = str(created.get("id") or doc.dify_document_id or "")[:64]
        doc.dify_batch = str(body.get("batch") or "")[:64]
        doc.dify_indexing_status = str(created.get("indexing_status") or "")[:32]
        doc.pushed_at = timezone.now()
        doc.updated_by = user
        doc.save()
    logger.info("文档 %s 已推送 Dify：batch=%s", doc_id, doc.dify_batch)
    return "pushed"
