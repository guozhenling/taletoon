from __future__ import annotations

from taletoon.workbench.errors import _provider_diagnostic


def test_provider_diagnostic_redacts_secrets_and_classifies_http_status() -> None:
    error = RuntimeError("HTTP 503 provider=demo api_key=sk-secret response=upstream unavailable")
    payload = _provider_diagnostic(error)

    assert payload["http_status"] == 503
    assert payload["retryable"] is True
    assert "sk-secret" not in payload["response_summary"]
    assert payload["remediation"] == "上游或网络错误，可按任务节点重试。"


def test_provider_diagnostic_gives_configuration_remediation_for_bad_request() -> None:
    payload = _provider_diagnostic(RuntimeError("HTTP 400 invalid model"))

    assert payload["http_status"] == 400
    assert payload["retryable"] is False
    assert "模型名称" in payload["remediation"]
