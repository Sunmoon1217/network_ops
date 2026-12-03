"""docs.dify 客户端测试：请求形状（URL / Bearer / multipart）与错误映射，全部 mock 网络。

配置来自 ``core.IntegrationConfig``（system=dify），测试里直接建配置行。
"""

import json

import pytest

from core.models import IntegrationConfig, IntegrationCredential
from docs import dify


@pytest.fixture
def dify_row(db):
    row = IntegrationConfig.objects.create(
        system="dify",
        instance="default",
        base_url="https://dify.example.com/v1",
        timeout=5,
        params={"dataset_id": "ds-1", "indexing_technique": "high_quality"},
    )
    IntegrationCredential.objects.create(config=row, name="推送", auth_type="token", token="sk-test", is_default=True)
    return row


class _Resp:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


def test_not_configured_without_row(db):
    assert dify.is_configured() is False
    with pytest.raises(dify.DifyError, match="未配置"):
        dify.create_document_by_file("a.md", b"x")


def test_not_configured_when_row_disabled(dify_row):
    dify_row.enabled = False
    dify_row.save(update_fields=["enabled"])
    assert dify.is_configured() is False
    with pytest.raises(dify.DifyError, match="未配置"):
        dify.create_document_by_file("a.md", b"x")


def test_create_document_request_shape(dify_row, monkeypatch):
    seen = {}

    def fake_request(method, url, headers=None, timeout=None, **kwargs):
        seen.update(method=method, url=url, headers=headers, timeout=timeout, **kwargs)
        return _Resp(200, {"document": {"id": "doc-1", "indexing_status": "waiting"}, "batch": "b-1"})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    body = dify.create_document_by_file("报告.md", "内容".encode("utf-8"), "text/markdown")

    assert body["batch"] == "b-1"
    assert seen["method"] == "POST"
    assert seen["url"] == "https://dify.example.com/v1/datasets/ds-1/document/create-by-file"
    assert seen["headers"] == {"Authorization": "Bearer sk-test"}
    assert seen["timeout"] == 5
    data = json.loads(seen["data"]["data"])
    assert data["indexing_technique"] == "high_quality"
    assert data["process_rule"] == {"mode": "automatic"}
    filename, content, content_type = seen["files"]["file"]
    assert (filename, content, content_type) == ("报告.md", "内容".encode("utf-8"), "text/markdown")


def test_indexing_status(dify_row, monkeypatch):
    def fake_request(method, url, **kwargs):
        assert method == "GET"
        assert url.endswith("/datasets/ds-1/documents/b-1/indexing-status")
        return _Resp(200, {"data": [{"id": "doc-1", "indexing_status": "completed"}]})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    rows = dify.indexing_status("b-1")
    assert rows[0]["indexing_status"] == "completed"


def test_error_mapped_with_dify_code(dify_row, monkeypatch):
    def fake_request(*args, **kwargs):
        return _Resp(413, {"code": "file_too_large", "message": "File size exceeded."})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    with pytest.raises(dify.DifyError) as exc:
        dify.create_document_by_file("a.pdf", b"x", "application/pdf")
    assert exc.value.code == "file_too_large"
    assert exc.value.status == 413
    assert "File size exceeded." in str(exc.value)


def test_network_error_wrapped(dify_row, monkeypatch):
    import requests as requests_lib

    def fake_request(*args, **kwargs):
        raise requests_lib.ConnectionError("refused")

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    with pytest.raises(dify.DifyError, match="请求失败"):
        dify.indexing_status("b-1")


def test_create_by_text_request_shape(dify_row, monkeypatch):
    seen = {}

    def fake_request(method, url, headers=None, timeout=None, **kwargs):
        seen.update(method=method, url=url, headers=headers, **kwargs)
        return _Resp(200, {"document": {"id": "doc-2", "indexing_status": "waiting"}, "batch": "b-2"})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    body = dify.create_document_by_text("报告.md", "内容")
    assert body["batch"] == "b-2"
    # Dify 官方路径是下划线 create_by_text，别"统一"成连字符
    assert seen["url"] == "https://dify.example.com/v1/datasets/ds-1/document/create_by_text"
    assert seen["json"] == {"name": "报告.md", "text": "内容", "indexing_technique": "high_quality", "process_rule": {"mode": "automatic"}}


def test_update_by_text_request_shape(dify_row, monkeypatch):
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update(method=method, url=url, **kwargs)
        return _Resp(200, {"document": {"id": "doc-2"}, "batch": "b-3"})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    dify.update_document_by_text("doc-2", "报告.md", "新内容")
    assert seen["url"] == "https://dify.example.com/v1/datasets/ds-1/documents/doc-2/update_by-text"
    assert seen["json"] == {"name": "报告.md", "text": "新内容"}


def test_update_by_file_request_shape(dify_row, monkeypatch):
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update(method=method, url=url, **kwargs)
        return _Resp(200, {"document": {"id": "doc-2"}, "batch": "b-4"})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    dify.update_document_by_file("doc-2", "手册.pdf", b"%PDF", "application/pdf")
    assert seen["url"] == "https://dify.example.com/v1/datasets/ds-1/documents/doc-2/update-by-file"
    filename, content, content_type = seen["files"]["file"]
    assert (filename, content, content_type) == ("手册.pdf", b"%PDF", "application/pdf")


def test_custom_process_rule_payload(dify_row, monkeypatch):
    dify_row.params = {**dify_row.params, "process_mode": "custom", "segment_separator": "\\n- ", "segment_max_tokens": 200}
    dify_row.save(update_fields=["params"])
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update(**kwargs)
        return _Resp(200, {"document": {"id": "d"}, "batch": "b"})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    dify.create_document_by_text("表.md", "内容")
    rule = seen["json"]["process_rule"]
    assert rule["mode"] == "custom"
    # params 里存的是 \n 两字符，客户端还原成真换行
    assert rule["rules"]["segmentation"] == {"separator": "\n- ", "max_tokens": 200}
    # URL / 邮箱不清洗（运维文档里它们可能是检索目标）
    assert {"id": "remove_urls_emails", "enabled": False} in rule["rules"]["pre_processing_rules"]


def test_default_process_rule_is_automatic(dify_row, monkeypatch):
    seen = {}

    def fake_request(method, url, **kwargs):
        seen.update(**kwargs)
        return _Resp(200, {"document": {"id": "d"}, "batch": "b"})

    monkeypatch.setattr("docs.dify.requests.request", fake_request)
    dify.create_document_by_text("表.md", "内容")
    assert seen["json"]["process_rule"] == {"mode": "automatic"}
