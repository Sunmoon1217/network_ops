"""文档转换与 Dify 推送接口：上传转换 → 编辑/重转（落版本快照）→ 推送（create 或原地 update）。

转换与推送都在 Celery 任务里跑（``docs.tasks``），接口只在事务提交后投递并立即返回
当前状态（converting / pushing），前端轮询详情拿最终结果。三步管道、pdf 的特殊性与
推送失败的处理见 handbook/docs-domain.md
"""

import logging
from urllib.parse import quote

from django.db import IntegrityError, transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from docs import dify
from docs import tasks as docs_tasks
from docs.convert import MAX_TEXT_BYTES, SOURCE_FORMATS, ConvertError, render_preview
from docs.models import Document, DocumentRevision
from docs.service import apply_revision, pack_attachments

logger = logging.getLogger(__name__)

# 序列化（响应形状的唯一来源；后端字段将来与前端 types 对账）


def _summary(doc: Document) -> dict:
    return {
        "id": doc.pk,
        "name": doc.name,
        "source_format": doc.source_format,
        "target_format": doc.target_format,
        "has_images": doc.has_images,
        "status": doc.status,
        "edited": doc.edited,
        "pending_sync": doc.pending_sync,
        "latest_revision": doc.latest_revision,
        "error": doc.error,
        "dify_document_id": doc.dify_document_id,
        "dify_batch": doc.dify_batch,
        "dify_indexing_status": doc.dify_indexing_status,
        "pushed_at": doc.pushed_at,
        "created_by": doc.created_by.username if doc.created_by else None,
        "created_at": doc.created_at,
        "updated_at": doc.updated_at,
    }


def _detail(doc: Document) -> dict:
    return {**_summary(doc), "converted": doc.converted}


def _revision_summary(rev: DocumentRevision) -> dict:
    return {
        "id": rev.pk,
        "revision": rev.revision,
        "note": rev.note,
        "target_format": rev.target_format,
        "has_images": rev.has_images,
        "edited": rev.edited,
        "created_by": rev.created_by.username if rev.created_by else None,
        "created_at": rev.created_at,
    }


def _revision_detail(rev: DocumentRevision) -> dict:
    return {**_revision_summary(rev), "converted": rev.converted}


# 内部


def _read_upload(f) -> bytes:
    if f.size > MAX_TEXT_BYTES:
        raise ConvertError(f"文件超过 {MAX_TEXT_BYTES // (1024 * 1024)}MB 限制")
    return f.read()


def _note(request) -> str:
    return str(request.data.get("note") or "").strip()[:200]


def _enqueue_conversion(doc: Document, user_id: int, note: str) -> None:
    """事务提交后投递转换任务；投递失败置 ``convert_failed``（可重新转换重试）。"""

    def _submit() -> None:
        try:
            docs_tasks.convert_document.delay(doc.pk, user_id, note)  # pyrefly: ignore
        except Exception as e:
            logger.exception("投递文档转换任务失败: document=%s", doc.pk)
            Document.objects.filter(pk=doc.pk, status=Document.STATUS_CONVERTING).update(status=Document.STATUS_CONVERT_FAILED, error=f"任务投递失败：{e}"[:2000])

    transaction.on_commit(_submit)


def _enqueue_push(doc: Document, user_id: int, is_update: bool, prev_status: str, prev_pending: bool) -> None:
    """事务提交后投递推送任务；投递失败恢复原状态，避免卡在 pushing 无法重试。"""

    def _submit() -> None:
        try:
            docs_tasks.push_document.delay(doc.pk, user_id, is_update)  # pyrefly: ignore
        except Exception as e:
            logger.exception("投递文档推送任务失败: document=%s", doc.pk)
            Document.objects.filter(pk=doc.pk, status=Document.STATUS_PUSHING).update(status=prev_status, pending_sync=prev_pending, error=f"任务投递失败：{e}"[:2000])

    transaction.on_commit(_submit)


# 上传 / 列表 / 详情 / 编辑 / 下载 / 删除


@api_view(["GET", "POST"])
def document_list(request):
    """文档列表（不含转换产物）/ 上传转换。"""
    if request.method == "GET":
        return Response({"results": [_summary(d) for d in Document.objects.all()]})

    f = request.FILES.get("file")
    if not f:
        return Response({"detail": "请上传文件（file 字段）"}, status=status.HTTP_400_BAD_REQUEST)
    fmt = str(f.name).rsplit(".", 1)[-1].lower() if "." in str(f.name) else ""
    if fmt not in SOURCE_FORMATS:
        return Response({"detail": f"不支持的文件格式：.{fmt or '(无扩展名)'}，支持 {'/'.join(sorted(SOURCE_FORMATS))}"}, status=status.HTTP_400_BAD_REQUEST)

    try:
        content = _read_upload(f)
        attachments = {}
        for att in request.FILES.getlist("attachments"):
            attachments[str(att.name).lower()] = _read_upload(att)
    except ConvertError as e:
        return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    with transaction.atomic():
        doc = Document.objects.create(
            name=str(f.name)[:255],
            source_format=fmt,
            target_format="",
            source_file=content,
            converted="",
            has_images=False,
            status=Document.STATUS_CONVERTING,
            pending_attachments=pack_attachments(attachments),
            latest_revision=0,
            created_by=request.user,
            updated_by=request.user,
        )
        _enqueue_conversion(doc, request.user.id, "初始转换")
    return Response(_detail(doc), status=status.HTTP_201_CREATED)


@api_view(["GET", "PUT", "DELETE"])
def document_detail(request, pk):
    """文档详情（含转换产物，供查看/编辑）/ 编辑产物 / 删除。"""
    doc = get_object_or_404(Document, pk=pk)
    if request.method == "DELETE":
        doc.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
    if request.method == "GET":
        return Response(_detail(doc))

    if doc.status in (Document.STATUS_CONVERTING, Document.STATUS_PUSHING):
        return Response({"detail": "文档正在转换或推送，请稍后再试"}, status=status.HTTP_409_CONFLICT)
    if not doc.target_format:
        return Response({"detail": "文档尚未成功转换，请重新转换"}, status=status.HTTP_400_BAD_REQUEST)
    if doc.target_format == "pdf":
        return Response({"detail": "pdf 直传没有转换产物可编辑，请用重新转换替换源文件"}, status=status.HTTP_400_BAD_REQUEST)
    converted = request.data.get("converted")
    if not isinstance(converted, str):
        return Response({"detail": "converted 必须是字符串"}, status=status.HTTP_400_BAD_REQUEST)
    try:
        rev = apply_revision(doc, _note(request) or "编辑产物", request.user, edited=True, converted=converted)
        if doc.status == Document.STATUS_CONVERT_FAILED:
            # 上次转换失败后人工修正了旧产物：回到待推送
            doc.status = Document.STATUS_CONVERTED
            doc.save(update_fields=["status", "updated_at"])
    except IntegrityError:
        return Response({"detail": "保存冲突：其他会话刚保存过，请刷新后重试"}, status=status.HTTP_409_CONFLICT)
    return Response({**_detail(doc), "revision": rev.revision}, status=status.HTTP_201_CREATED)


@api_view(["GET"])
def document_preview(request, pk):
    """查看用渲染产物：md 渲染成 html、html 原样（前端沙箱 iframe 展示）。"""
    doc = get_object_or_404(Document, pk=pk)
    if doc.target_format == "pdf":
        return Response({"detail": "pdf 直传无产物，请下载源文件查看"}, status=status.HTTP_400_BAD_REQUEST)
    return Response({"html": render_preview(doc.converted, doc.target_format), "target_format": doc.target_format})


@api_view(["GET"])
def document_download(request, pk):
    """源文件下载（docx/pdf 等原文件留档）。"""
    doc = get_object_or_404(Document, pk=pk)
    response = HttpResponse(bytes(doc.source_file), content_type="application/octet-stream")
    response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(doc.name)}"
    return response


# 重新转换（替换源文件）


@api_view(["POST"])
def document_reconvert(request, pk):
    """替换源文件并重新转换（异步任务；产物落新版本，已推送文档完成后标记待同步）。

    人工编辑过的产物会被新转换覆盖——但旧产物还在版本历史里，可回滚。
    """
    doc = get_object_or_404(Document, pk=pk)
    if doc.status in (Document.STATUS_CONVERTING, Document.STATUS_PUSHING):
        return Response({"detail": "文档正在转换或推送，请稍后再试"}, status=status.HTTP_409_CONFLICT)
    f = request.FILES.get("file")
    if not f:
        return Response({"detail": "请上传文件（file 字段）"}, status=status.HTTP_400_BAD_REQUEST)
    fmt = str(f.name).rsplit(".", 1)[-1].lower() if "." in str(f.name) else ""
    if fmt not in SOURCE_FORMATS:
        return Response({"detail": f"不支持的文件格式：.{fmt or '(无扩展名)'}，支持 {'/'.join(sorted(SOURCE_FORMATS))}"}, status=status.HTTP_400_BAD_REQUEST)

    try:
        content = _read_upload(f)
        attachments = {}
        for att in request.FILES.getlist("attachments"):
            attachments[str(att.name).lower()] = _read_upload(att)
    except ConvertError as e:
        return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)

    note = _note(request) or "重新转换"
    with transaction.atomic():
        doc.name = str(f.name)[:255]
        doc.source_format = fmt
        doc.pending_source_file = content
        doc.pending_attachments = pack_attachments(attachments)
        doc.status = Document.STATUS_CONVERTING
        doc.error = ""
        doc.updated_by = request.user
        doc.save(update_fields=["name", "source_format", "pending_source_file", "pending_attachments", "status", "error", "updated_by", "updated_at"])
        _enqueue_conversion(doc, request.user.id, note)
    return Response(_detail(doc), status=status.HTTP_202_ACCEPTED)


# 版本历史


@api_view(["GET"])
def revision_list(request, pk):
    """版本历史列表（新版本在前）。"""
    doc = get_object_or_404(Document, pk=pk)
    # related manager 是 Django 隐式属性（pyrefly 不识别），统一走显式 filter
    return Response({"results": [_revision_summary(rev) for rev in DocumentRevision.objects.filter(document=doc)]})


@api_view(["GET"])
def revision_detail(request, pk, revision):
    """单个版本：产物全量快照。"""
    doc = get_object_or_404(Document, pk=pk)
    rev = get_object_or_404(DocumentRevision, document=doc, revision=revision)
    return Response(_revision_detail(rev))


@api_view(["POST"])
def revision_restore(request, pk, revision):
    """回滚到指定版本（以一次新版本落地，历史不被改写；已推送文档标记待同步）。"""
    doc = get_object_or_404(Document, pk=pk)
    if doc.status in (Document.STATUS_CONVERTING, Document.STATUS_PUSHING):
        return Response({"detail": "文档正在转换或推送，请稍后再试"}, status=status.HTTP_409_CONFLICT)
    target = get_object_or_404(DocumentRevision, document=doc, revision=revision)
    try:
        rev = apply_revision(
            doc,
            _note(request) or f"恢复到版本 {target.revision}",
            request.user,
            edited=target.edited,
            converted=target.converted,
            target_format=target.target_format,
            has_images=target.has_images,
        )
        if doc.status == Document.STATUS_CONVERT_FAILED:
            doc.status = Document.STATUS_CONVERTED
            doc.save(update_fields=["status", "updated_at"])
    except IntegrityError:
        return Response({"detail": "保存冲突：其他会话刚保存过，请刷新后重试"}, status=status.HTTP_409_CONFLICT)
    return Response({**_detail(doc), "revision": rev.revision}, status=status.HTTP_201_CREATED)


# 推送 Dify（create / update 两态）与索引状态


@api_view(["POST"])
def document_push(request, pk):
    """投递 Dify 推送任务：未推送 create；已推送且 pending_sync 时 **update 原地更新**。

    接口只做校验与置 ``pushing``（幂等保护 409），最终状态由 ``docs.push_document``
    写回（pushed / push_failed；更新失败保持 pending_sync 可重试）。
    """
    doc = get_object_or_404(Document, pk=pk)
    if doc.status in (Document.STATUS_CONVERTING, Document.STATUS_CONVERT_FAILED):
        return Response({"detail": "文档尚未转换完成，无法推送"}, status=status.HTTP_409_CONFLICT)
    if doc.status == Document.STATUS_PUSHING:
        return Response({"detail": "文档正在推送中"}, status=status.HTTP_409_CONFLICT)
    if doc.status == Document.STATUS_PUSHED and not doc.pending_sync:
        return Response({"detail": "文档已推送且无待同步修改"}, status=status.HTTP_409_CONFLICT)
    if not dify.is_configured():
        return Response({"detail": "Dify 未配置（DIFY_API_BASE_URL / DIFY_API_KEY / DIFY_DATASET_ID）"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

    is_update = doc.status == Document.STATUS_PUSHED
    prev_status, prev_pending = doc.status, doc.pending_sync
    doc.status = Document.STATUS_PUSHING
    doc.error = ""
    doc.updated_by = request.user
    doc.save(update_fields=["status", "error", "updated_by", "updated_at"])
    _enqueue_push(doc, request.user.id, is_update, prev_status, prev_pending)
    return Response(_detail(doc), status=status.HTTP_202_ACCEPTED)


@api_view(["GET"])
def document_status(request, pk):
    """从 Dify 同步索引进度（waiting / indexing / completed / error）。"""
    doc = get_object_or_404(Document, pk=pk)
    if doc.status != Document.STATUS_PUSHED:
        return Response({"detail": "文档尚未推送，无索引状态可查"}, status=status.HTTP_400_BAD_REQUEST)
    if not dify.is_configured():
        return Response({"detail": "Dify 未配置（DIFY_API_BASE_URL / DIFY_API_KEY / DIFY_DATASET_ID）"}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    try:
        rows = dify.indexing_status(doc.dify_batch)
    except dify.DifyError as e:
        return Response({"detail": f"查询 Dify 索引状态失败：{e}"}, status=status.HTTP_502_BAD_GATEWAY)
    if rows:
        doc.dify_indexing_status = str(rows[0].get("indexing_status") or "")[:32]
        doc.save(update_fields=["dify_indexing_status", "updated_at"])
    return Response(_detail(doc))
