"""Tests for article analytics collection keyed by WeChat message id."""

from __future__ import annotations

import json

import pytest

from scripts import fetch_stats


def test_collect_day_calls_all_current_article_endpoints():
    calls = []

    def fake_post(url, *, params, json, timeout):
        endpoint = url.rsplit("/", 1)[-1]
        calls.append((endpoint, json))
        return FakeResponse({"list": []})

    result = fetch_stats.collect_day(
        "token",
        "2026-07-15",
        request_post=fake_post,
    )

    assert list(result) == ["read", "share", "summary", "detail"]
    assert [endpoint for endpoint, _ in calls] == [
        "getarticleread",
        "getarticleshare",
        "getbizsummary",
        "getarticletotaldetail",
    ]
    assert all(
        body == {"begin_date": "2026-07-15", "end_date": "2026-07-15"}
        for _, body in calls
    )


def test_normalize_uses_message_id_not_title():
    payloads = {
        "read": {
            "list": [
                {
                    "msgid": "8001",
                    "title": "相同标题",
                    "user_source": 1,
                    "int_page_read_user": 10,
                    "int_page_read_count": 12,
                },
                {
                    "msgid": "8001",
                    "title": "相同标题",
                    "user_source": 2,
                    "int_page_read_user": 5,
                    "int_page_read_count": 6,
                },
                {
                    "msg_data_id": "8002",
                    "title": "相同标题",
                    "user_source": 1,
                    "int_page_read_user": 3,
                    "int_page_read_count": 4,
                },
            ]
        },
        "share": {
            "list": [
                {
                    "msg_data_id": "8001",
                    "share_user": 2,
                    "share_count": 3,
                },
                {
                    "msg_data_id": "8002",
                    "share_user": 1,
                    "share_count": 1,
                },
            ]
        },
        "summary": {
            "list": [
                {"msg_data_id": "8001", "new_follow_user": 4},
            ]
        },
        "detail": {
            "list": [
                {"msg_data_id": "8001", "avg_read_time": 37},
            ]
        },
    }

    articles = fetch_stats.normalize_article_metrics(payloads)

    assert set(articles) == {"8001", "8002"}
    assert articles["8001"]["title"] == "相同标题"
    assert articles["8001"]["read_user"] == 15
    assert articles["8001"]["read_count"] == 18
    assert articles["8001"]["share_user"] == 2
    assert articles["8001"]["share_count"] == 3
    assert articles["8001"]["sources"] == {
        "1": {"read_user": 10, "read_count": 12},
        "2": {"read_user": 5, "read_count": 6},
    }
    assert articles["8001"]["summary"]["new_follow_user"] == 4
    assert articles["8001"]["detail"]["avg_read_time"] == 37
    assert articles["8002"]["read_user"] == 3


def test_normalize_ignores_channel_rows_without_message_id():
    articles = fetch_stats.normalize_article_metrics(
        {
            "read": {"list": [{"ref_date": "2026-07-15", "read_user": 99}]},
            "share": {"list": []},
            "summary": {"list": []},
            "detail": {"list": []},
        }
    )

    assert articles == {}


def test_atomic_json_output_contains_date_and_articles(tmp_path):
    output = tmp_path / "stats.json"
    payload = {
        "date": "2026-07-15",
        "fetched_at": "2026-07-16T08:20:00+08:00",
        "articles": {"8001": {"msg_data_id": "8001", "read_user": 7}},
    }

    fetch_stats.atomic_write_json(output, payload)

    assert json.loads(output.read_text(encoding="utf-8")) == payload
    assert list(tmp_path.iterdir()) == [output]


def test_dry_run_does_not_load_credentials_or_create_output(tmp_path, monkeypatch, capsys):
    output = tmp_path / "stats.json"

    def fail_credentials():
        raise AssertionError("dry-run must not load credentials")

    monkeypatch.setattr(fetch_stats, "get_wechat_credentials", fail_credentials)

    exit_code = fetch_stats.main(
        [
            "--date",
            "2026-07-15",
            "--output",
            str(output),
            "--dry-run",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert not output.exists()
    assert "getarticleread" in captured.out
    assert "getarticleshare" in captured.out
    assert "getbizsummary" in captured.out
    assert "getarticletotaldetail" in captured.out
    assert "2026-07-15" in captured.out


def test_token_is_not_returned_or_printed_on_api_error(capsys):
    def fake_post(url, *, params, json, timeout):
        return FakeResponse(
            {
                "errcode": 48001,
                "errmsg": "unauthorized access_token=secret-token",
            }
        )

    with pytest.raises(Exception) as caught:
        fetch_stats.collect_day(
            "secret-token",
            "2026-07-15",
            request_post=fake_post,
        )

    captured = capsys.readouterr()
    assert "secret-token" not in str(caught.value)
    assert "secret-token" not in captured.out
    assert "secret-token" not in captured.err


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload
