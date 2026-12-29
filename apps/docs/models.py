from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models


class Spreadsheet(models.Model):
    """通用表格工作簿（一份 xlsx 对应一条记录）。

    前后端唯一交换格式 ``data``（JSON）::

        {"sheets": [{"name": "Sheet1", "rows": [[单元格, ...], ...]}, ...]}

    - 单元格只能是 JSON 标量（str / int / float / bool / None）；
    - ``rows`` 的前 ``header_rows`` 行是表头行（多行表头），其余是数据行——
      ``header_rows`` 缺省 1（单行表头不落键）、上限见 ``docs.schema.MAX_HEADER_ROWS``；
    - 整张表就是一张矩形网格，语义由使用者自己定义；
    - 当前状态存这里；每次保存在 :class:`SpreadsheetRevision` 落一份全量快照
      + 单元格级 diff（修改历史与回滚都基于快照，导出历史版本也直接读快照）。
    """

    name = models.CharField("名称", max_length=200)
    data = models.JSONField("当前数据", default=dict)
    latest_revision = models.PositiveIntegerField("最新版本号", default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name="创建人")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name="最后修改人")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "表格工作簿"
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"{self.name} (v{self.latest_revision})"


class SpreadsheetRevision(models.Model):
    """工作簿的一次保存快照（修改历史）。

    - ``revision``：工作簿内自增版本号（上传导入是 1，之后每次保存 +1，恢复也 +1）；
    - ``data``：该版本的全量快照——历史查看、导出历史版本、回滚都不再依赖前一版本；
    - ``changes``：相对上一版本的单元格级 diff（截断上限见 ``docs.diff.MAX_CHANGES``）；
    - ``summary``：变更计数（cells_changed / rows_added / rows_removed / sheets_added /
      sheets_removed / truncated），供历史列表直接展示。
    """

    spreadsheet = models.ForeignKey(Spreadsheet, on_delete=models.CASCADE, related_name="revisions", verbose_name="工作簿")
    revision = models.PositiveIntegerField("版本号")
    note = models.CharField("变更说明", max_length=200, blank=True, default="")
    data = models.JSONField("快照数据", default=dict)
    changes = models.JSONField("变更明细", default=list)
    summary = models.JSONField("变更计数", default=dict)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name="操作人")
    created_at = models.DateTimeField("保存时间", auto_now_add=True)

    if TYPE_CHECKING:
        spreadsheet_id: int

    class Meta:
        ordering = ["-revision"]
        constraints = [models.UniqueConstraint(fields=["spreadsheet", "revision"], name="uniq_spreadsheet_revision")]
        verbose_name = "表格版本"
        verbose_name_plural = verbose_name

    def __str__(self):
        # _id 是外键 attname（隐式属性，pyrefly 不识别）；不用 .pk 是为了避免 __str__ 里逐行查库
        return f"{self.spreadsheet_id} v{self.revision}"  # pyrefly: ignore


class Document(models.Model):
    """一份已转换、待推送 / 已推送 Dify 知识库的文档。

    管道：上传（源文件 + 可选图片附件）→ 转换（``docs.convert``：无图 → md；
    含图 → 自包含 html；pdf 直传不转换）→ 落库留档 → 推送 Dify 知识库
    （``docs.dify``：``document/create-by-file``，一次一个文件）。

    - ``source_file`` 存上传的原文件（留档与 pdf 直传用）；``converted`` 存转换
      产物文本（md / html；pdf 直传时为空）——都在库里，不依赖媒体卷；
    - 转换与推送都在 Celery 任务里跑（``docs.tasks``），``status`` 表达进度：
      ``converting``（转换中）/ ``convert_failed``（转换失败，``error`` 记原因，
      可重新转换重试）/ ``converted``（转换完成，待推送）/ ``pushing``（推送中）/
      ``pushed``（已推送）/ ``push_failed``（推送失败，可重试，``error`` 记原因）；
    - ``pending_source_file`` / ``pending_attachments``：待转换的源文件与图片附件
      （附件按 zip 打包），仅重转期间有值——转换成功后才覆盖 ``source_file``，
      失败保留以便重试；上传首转时源文件直接写 ``source_file``；
    - ``dify_indexing_status`` 由 ``/status/`` 接口从 Dify 的 indexing-status
      同步（waiting / indexing / completed / error）；
    - ``edited``：产物被人工编辑过（区别于纯转换产出）；``pending_sync``：产物
      已改但知识库里的还是旧的，等手动重推（已推送文档走 Dify update 接口原地
      更新，不产生重复文档）。
    """

    STATUS_CONVERTING = "converting"
    STATUS_CONVERT_FAILED = "convert_failed"
    STATUS_CONVERTED = "converted"
    STATUS_PUSHING = "pushing"
    STATUS_PUSHED = "pushed"
    STATUS_PUSH_FAILED = "push_failed"
    STATUS_CHOICES = [
        (STATUS_CONVERTING, "转换中"),
        (STATUS_CONVERT_FAILED, "转换失败"),
        (STATUS_CONVERTED, "已转换待推送"),
        (STATUS_PUSHING, "推送中"),
        (STATUS_PUSHED, "已推送"),
        (STATUS_PUSH_FAILED, "推送失败"),
    ]

    name = models.CharField("文件名", max_length=255)
    source_format = models.CharField("源格式", max_length=16)  # txt/md/docx/html/pdf/xlsx/csv
    target_format = models.CharField("产物格式", max_length=8)  # md/html/pdf（pdf 直传）
    # 读取侧显式 bytes() 归一：PG 的 psycopg2 会把 BinaryField 读成 memoryview，
    # pyrefly 对调用点的「冗余转换」告警是误报，用 # pyrefly: ignore 抑制
    source_file = models.BinaryField("源文件")
    pending_source_file = models.BinaryField("待转换源文件", blank=True, default=b"")
    pending_attachments = models.BinaryField("待转换图片附件（zip）", blank=True, default=b"")
    converted = models.TextField("转换产物", blank=True, default="")
    has_images = models.BooleanField("含图片", default=False)
    status = models.CharField("状态", max_length=16, choices=STATUS_CHOICES, default=STATUS_CONVERTED)
    error = models.TextField("错误信息", blank=True, default="")
    dify_document_id = models.CharField("Dify 文档 ID", max_length=64, blank=True, default="")
    dify_batch = models.CharField("Dify 批次号", max_length=64, blank=True, default="")
    dify_indexing_status = models.CharField("Dify 索引状态", max_length=32, blank=True, default="")
    latest_revision = models.PositiveIntegerField("最新版本号", default=0)
    edited = models.BooleanField("人工修改", default=False)
    pending_sync = models.BooleanField("待同步 Dify", default=False)
    pushed_at = models.DateTimeField("推送时间", null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name="创建人")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name="最后操作人")
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        ordering = ["-updated_at"]
        verbose_name = "文档"
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"{self.name} ({self.status})"


class DocumentRevision(models.Model):
    """文档产物的一次保存快照（查看 / 回滚都基于快照）。

    - ``revision``：文档内自增版本号（锚点是 :class:`Document.latest_revision`）——
      初始转换是 1，之后每次保存编辑 / 重新转换 / 恢复历史都 +1（恢复以新版本
      落地，历史不被改写，语义同 :class:`SpreadsheetRevision`）；
    - ``converted``：该版本的**转换产物**全量快照（md / html；pdf 直传无产物）。
      只快照产物不快照源文件：替换源文件是显式动作，回滚的是知识库要收的内容；
    - ``edited``：该版本是人工编辑产物（True）还是转换产出（False）；
    - ``target_format`` / ``has_images`` 随版本记（重新转换可能从 md 变 html）。
    """

    document = models.ForeignKey(Document, on_delete=models.CASCADE, related_name="revisions", verbose_name="文档")
    revision = models.PositiveIntegerField("版本号")
    note = models.CharField("变更说明", max_length=200, blank=True, default="")
    converted = models.TextField("产物快照", blank=True, default="")
    target_format = models.CharField("产物格式", max_length=8)
    has_images = models.BooleanField("含图片", default=False)
    latest_revision = models.PositiveIntegerField("最新版本号", default=0)
    edited = models.BooleanField("人工修改", default=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+", verbose_name="操作人")
    created_at = models.DateTimeField("保存时间", auto_now_add=True)

    if TYPE_CHECKING:
        document_id: int

    class Meta:
        ordering = ["-revision"]
        constraints = [models.UniqueConstraint(fields=["document", "revision"], name="uniq_document_revision")]
        verbose_name = "文档版本"
        verbose_name_plural = verbose_name

    def __str__(self):
        # _id 是外键 attname（隐式属性，pyrefly 不识别）；不用 .pk 是为了避免 __str__ 里逐行查库
        return f"{self.document_id} v{self.revision}"  # pyrefly: ignore
