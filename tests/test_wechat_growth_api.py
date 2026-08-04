"""Tests for the safe WeChat mass-send and analytics client."""

from __future__ import annotations

from dataclasses import asdict

import pytest
import requests

from toolkit.wechat_growth_api import (
    FreePublishStatus,
    FreePublishSubmission,
    MassSendResult,
    MassStatus,
    WeChatAPIError,
    fetch_datacube,
    get_free_publish_status,
    get_mass_status,
    send_all,
    submit_free_publish,
)


class FakeResponse:
    def __init__(self, payload, *, status_error: Exception | None = None):
        self._payload = payload
        self._status_error = status_error

    def raise_for_status(self):
        if self._status_error:
            raise self._status_error

    def json(self):
        return self._payload


def test_submit_free_publish_returns_publish_identifiers():
    calls = []

    def fake_post(url, *, params, json, timeout):
        calls.append((url, params, json, timeout))
        return FakeResponse(
            {"errcode": 0, "publish_id": 1000000001, "msg_data_id": "data-1"}
        )

    result = submit_free_publish("secret-token", "draft-1", request_post=fake_post)

    assert result == FreePublishSubmission("1000000001", "data-1")
    assert calls[0][0].endswith("/cgi-bin/freepublish/submit")
    assert calls[0][2] == {"media_id": "draft-1"}


def test_get_free_publish_status_returns_normalized_article_url():
    def fake_post(url, *, params, json, timeout):
        return FakeResponse(
            {
                "errcode": 0,
                "publish_id": "publish-1",
                "publish_status": 0,
                "article_id": "article-1",
                "article_detail": {
                    "item": [
                        {
                            "idx": 1,
                            "article_url": "http://mp.weixin.qq.com/s?__biz=test",
                        }
                    ]
                },
            }
        )

    result = get_free_publish_status("token", "publish-1", request_post=fake_post)

    assert result == FreePublishStatus(
        publish_id="publish-1",
        status=0,
        article_id="article-1",
        article_url="https://mp.weixin.qq.com/s?__biz=test",
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"errcode": 0},
        {"errcode": 0, "publish_id": "publish-1", "publish_status": "bad"},
        {"errcode": 0, "publish_id": "publish-1", "publish_status": 0},
        {
            "errcode": 0,
            "publish_id": "publish-1",
            "publish_status": 0,
            "article_detail": {"item": [{"article_url": "https://evil.example/a"}]},
        },
    ],
)
def test_free_publish_rejects_missing_or_untrusted_fields(payload):
    def fake_post(url, *, params, json, timeout):
        return FakeResponse(payload)

    with pytest.raises((ValueError, WeChatAPIError)):
        if "publish_status" in payload:
            get_free_publish_status("token", "publish-1", request_post=fake_post)
        else:
            submit_free_publish("token", "draft-1", request_post=fake_post)


def test_send_all_builds_safe_mpnews_request():
    calls = []

    def fake_post(url, *, params, json, timeout):
        calls.append((url, params, json, timeout))
        return FakeResponse({"errcode": 0, "msg_id": "9001", "msg_data_id": "8001"})

    result = send_all(
        "secret-token",
        "draft-media-id",
        "20260716-run-abcd",
        request_post=fake_post,
    )

    assert result == MassSendResult(msg_id="9001", msg_data_id="8001")
    assert len(calls) == 1
    url, params, body, timeout = calls[0]
    assert url.endswith("/cgi-bin/message/mass/sendall")
    assert params == {"access_token": "secret-token"}
    assert timeout == 30
    assert body == {
        "filter": {"is_to_all": True},
        "mpnews": {"media_id": "draft-media-id"},
        "msgtype": "mpnews",
        "send_ignore_reprint": 0,
        "clientmsgid": "20260716-run-abcd",
    }


def test_send_all_requires_message_ids():
    def fake_post(url, *, params, json, timeout):
        return FakeResponse({"errcode": 0, "msg_id": "9001"})

    with pytest.raises(WeChatAPIError, match="missing msg_data_id"):
        send_all("token", "media", "client", request_post=fake_post)


@pytest.mark.parametrize(
    ("access_token", "media_id", "clientmsgid"),
    [
        ("", "media", "client"),
        ("token", "", "client"),
        ("token", "media", ""),
        ("token", "media", "x" * 65),
    ],
)
def test_send_all_rejects_invalid_input(access_token, media_id, clientmsgid):
    with pytest.raises(ValueError):
        send_all(access_token, media_id, clientmsgid, request_post=lambda *args, **kwargs: None)


def test_api_error_contains_code_but_not_access_token():
    def fake_post(url, *, params, json, timeout):
        return FakeResponse({"errcode": 48004, "errmsg": "api forbidden secret-token"})

    with pytest.raises(WeChatAPIError) as caught:
        send_all("secret-token", "media", "client", request_post=fake_post)

    message = str(caught.value)
    assert "48004" in message
    assert "secret-token" not in message
    assert caught.value.code == 48004
    assert caught.value.path == "/cgi-bin/message/mass/sendall"


def test_transport_error_does_not_echo_exception_or_token():
    def fake_post(url, *, params, json, timeout):
        raise requests.Timeout("request failed for access_token=secret-token")

    with pytest.raises(WeChatAPIError) as caught:
        send_all("secret-token", "media", "client", request_post=fake_post)

    message = str(caught.value)
    assert "Timeout" in message
    assert "secret-token" not in message
    assert "access_token" not in message
    assert caught.value.code == -1


def test_get_mass_status_parses_optional_counts():
    def fake_post(url, *, params, json, timeout):
        assert url.endswith("/cgi-bin/message/mass/get")
        assert json == {"msg_id": "9001"}
        return FakeResponse(
            {
                "errcode": 0,
                "msg_id": "9001",
                "msg_status": "SEND_SUCCESS",
                "total_count": 100,
                "sent_count": 98,
                "error_count": 2,
            }
        )

    status = get_mass_status("token", "9001", request_post=fake_post)

    assert status == MassStatus(
        msg_id="9001",
        status="SEND_SUCCESS",
        total_count=100,
        sent_count=98,
        error_count=2,
    )


def test_get_mass_status_defaults_missing_counts_to_zero():
    def fake_post(url, *, params, json, timeout):
        return FakeResponse({"errcode": 0, "msg_id": "9001", "msg_status": "SENDING"})

    status = get_mass_status("token", "9001", request_post=fake_post)

    assert asdict(status) == {
        "msg_id": "9001",
        "status": "SENDING",
        "total_count": 0,
        "sent_count": 0,
        "error_count": 0,
    }


def test_fetch_datacube_uses_whitelist_and_single_day_range():
    calls = []

    def fake_post(url, *, params, json, timeout):
        calls.append((url, json))
        return FakeResponse({"list": [{"msg_data_id": "8001"}]})

    result = fetch_datacube(
        "token",
        "getarticleread",
        "2026-07-15",
        request_post=fake_post,
    )

    assert result == {"list": [{"msg_data_id": "8001"}]}
    assert calls == [
        (
            "https://api.weixin.qq.com/datacube/getarticleread",
            {"begin_date": "2026-07-15", "end_date": "2026-07-15"},
        )
    ]


def test_fetch_datacube_rejects_unknown_endpoint_without_request():
    calls = []

    with pytest.raises(ValueError, match="unsupported datacube endpoint"):
        fetch_datacube(
            "token",
            "delete_everything",
            "2026-07-15",
            request_post=lambda *args, **kwargs: calls.append((args, kwargs)),
        )

    assert calls == []
