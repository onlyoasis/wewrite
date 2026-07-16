#!/usr/bin/env python3
"""Collect current WeChat article metrics using message ids as primary keys."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import date as date_type
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

SKILL_DIR = Path(__file__).resolve().parent.parent
TOOLKIT_DIR = SKILL_DIR / "toolkit"
if str(TOOLKIT_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLKIT_DIR))

from wechat_growth_api import fetch_datacube


API_TIMEOUT = 30
TIMEZONE = ZoneInfo("Asia/Shanghai")
ARTICLE_ENDPOINTS = {
    "read": "getarticleread",
    "share": "getarticleshare",
    "summary": "getbizsummary",
    "detail": "getarticletotaldetail",
}


def get_wechat_credentials() -> tuple[str, str]:
    """Load credentials only when a real network run needs them."""

    from config import get_wechat_credentials as load_credentials

    return load_credentials()


def get_access_token(
    appid: str,
    secret: str,
    *,
    request_get: Callable[..., Any] = requests.get,
) -> str:
    """Request a token without echoing credentials in failures."""

    if not appid or not secret:
        raise ValueError("WeChat appid and secret are required")
    try:
        response = request_get(
            "https://api.weixin.qq.com/cgi-bin/token",
            params={
                "grant_type": "client_credential",
                "appid": appid,
                "secret": secret,
            },
            timeout=API_TIMEOUT,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise RuntimeError(
            f"WeChat token request failed: {type(exc).__name__}"
        ) from None
    except (TypeError, ValueError) as exc:
        raise RuntimeError(
            f"WeChat token response is invalid: {type(exc).__name__}"
        ) from None

    if not isinstance(payload, dict):
        raise RuntimeError("WeChat token response must be a JSON object")
    token = payload.get("access_token")
    if not isinstance(token, str) or not token:
        raw_code = payload.get("errcode", "unknown")
        raw_message = payload.get("errmsg", "token unavailable")
        message = raw_message if isinstance(raw_message, str) else "token unavailable"
        message = message.replace(appid, "[redacted]").replace(secret, "[redacted]")
        raise RuntimeError(f"WeChat token error {raw_code}: {message}")
    return token


def collect_day(
    access_token: str,
    date: str,
    *,
    request_post: Callable[..., Any] = requests.post,
) -> dict[str, dict[str, Any]]:
    """Collect the four current article datasets for one completed day."""

    return {
        name: fetch_datacube(
            access_token,
            endpoint,
            date,
            request_post=request_post,
        )
        for name, endpoint in ARTICLE_ENDPOINTS.items()
    }


def _rows(payload: Any, dataset: str) -> list[dict[str, Any]]:
    if not isinstance(payload, dict):
        raise ValueError(f"{dataset} payload must be an object")
    rows = payload.get("list", [])
    if not isinstance(rows, list):
        raise ValueError(f"{dataset}.list must be an array")
    if not all(isinstance(row, dict) for row in rows):
        raise ValueError(f"{dataset}.list entries must be objects")
    return rows


def _message_id(row: dict[str, Any]) -> str | None:
    for key in ("msg_data_id", "msgid", "msg_id"):
        value = row.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _integer(row: dict[str, Any], *names: str) -> int:
    for name in names:
        value = row.get(name)
        if value in (None, ""):
            continue
        try:
            return int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be an integer: {value!r}") from None
    return 0


def _article(articles: dict[str, dict[str, Any]], message_id: str) -> dict[str, Any]:
    return articles.setdefault(
        message_id,
        {
            "msg_data_id": message_id,
            "title": "",
            "read_user": 0,
            "read_count": 0,
            "share_user": 0,
            "share_count": 0,
            "sources": {},
            "summary": {},
            "detail": {},
        },
    )


def _copy_metrics(row: dict[str, Any], ignored: set[str]) -> dict[str, Any]:
    metrics = {}
    for key, value in row.items():
        if key in ignored or value is None:
            continue
        if isinstance(value, (str, int, float, bool)):
            metrics[key] = value
    return metrics


def normalize_article_metrics(
    payloads: dict[str, dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Merge endpoint rows by message id; titles are descriptive only."""

    articles: dict[str, dict[str, Any]] = {}
    identifier_fields = {
        "msg_data_id",
        "msgid",
        "msg_id",
        "title",
        "ref_date",
        "stat_date",
        "user_source",
    }

    for row in _rows(payloads.get("read", {}), "read"):
        message_id = _message_id(row)
        if message_id is None:
            continue
        article = _article(articles, message_id)
        if isinstance(row.get("title"), str) and row["title"]:
            article["title"] = row["title"]

        read_user = _integer(row, "int_page_read_user", "read_user")
        read_count = _integer(row, "int_page_read_count", "read_count")
        article["read_user"] += read_user
        article["read_count"] += read_count

        source = row.get("user_source")
        if source not in (None, ""):
            source_key = str(source)
            source_metrics = article["sources"].setdefault(
                source_key,
                {"read_user": 0, "read_count": 0},
            )
            source_metrics["read_user"] += read_user
            source_metrics["read_count"] += read_count

    for row in _rows(payloads.get("share", {}), "share"):
        message_id = _message_id(row)
        if message_id is None:
            continue
        article = _article(articles, message_id)
        if isinstance(row.get("title"), str) and row["title"]:
            article["title"] = row["title"]
        article["share_user"] += _integer(
            row,
            "share_user",
            "share_user_num",
        )
        article["share_count"] += _integer(
            row,
            "share_count",
            "share_count_num",
        )

    for dataset in ("summary", "detail"):
        for row in _rows(payloads.get(dataset, {}), dataset):
            message_id = _message_id(row)
            if message_id is None:
                continue
            article = _article(articles, message_id)
            if isinstance(row.get("title"), str) and row["title"]:
                article["title"] = row["title"]
            article[dataset].update(_copy_metrics(row, identifier_fields))

    return articles


def atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    """Write JSON atomically in the destination directory."""

    path.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temporary_path = tempfile.mkstemp(
        dir=path.parent,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
    try:
        with os.fdopen(file_descriptor, "w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2, sort_keys=True)
            output.write("\n")
        os.replace(temporary_path, path)
    except Exception:
        try:
            os.unlink(temporary_path)
        except OSError:
            pass
        raise


def _positive_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("days must be an integer") from None
    if days < 1 or days > 30:
        raise argparse.ArgumentTypeError("days must be between 1 and 30")
    return days


def _parse_completed_date(value: str, today: date_type) -> date_type:
    try:
        parsed = date_type.fromisoformat(value)
    except ValueError:
        raise ValueError(f"date must use YYYY-MM-DD: {value}") from None
    if parsed >= today:
        raise ValueError(f"date must be before today: {value}")
    return parsed


def _requested_dates(
    date_value: str | None,
    days_value: int | None,
    *,
    today: date_type,
) -> list[str]:
    if date_value is not None:
        return [_parse_completed_date(date_value, today).isoformat()]
    days = days_value if days_value is not None else 1
    return [(today - timedelta(days=offset)).isoformat() for offset in range(1, days + 1)]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Collect WeChat article metrics keyed by msg_data_id",
    )
    date_group = parser.add_mutually_exclusive_group()
    date_group.add_argument("--date", help="Completed day in YYYY-MM-DD format")
    date_group.add_argument(
        "--days",
        type=_positive_days,
        help="Number of completed days to collect, from yesterday backwards",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="JSON output path; defaults to output/stats-<date>.json",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show dates and endpoints without loading credentials or using the network",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    today = datetime.now(TIMEZONE).date()

    try:
        dates = _requested_dates(args.date, args.days, today=today)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    if args.dry_run:
        print(f"dates: {', '.join(dates)}")
        for name, endpoint in ARTICLE_ENDPOINTS.items():
            print(f"{name}: {endpoint}")
        return 0

    try:
        appid, secret = get_wechat_credentials()
        access_token = get_access_token(appid, secret)
        snapshots = {}
        for date in dates:
            payloads = collect_day(access_token, date)
            snapshots[date] = {
                "articles": normalize_article_metrics(payloads),
            }
    except Exception as exc:
        print(f"Error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    fetched_at = datetime.now(TIMEZONE).isoformat(timespec="seconds")
    if len(dates) == 1:
        result = {
            "date": dates[0],
            "fetched_at": fetched_at,
            **snapshots[dates[0]],
        }
    else:
        result = {
            "dates": dates,
            "fetched_at": fetched_at,
            "snapshots": snapshots,
        }

    output = args.output or SKILL_DIR / "output" / f"stats-{dates[0]}.json"
    atomic_write_json(output, result)
    print(f"Wrote {output} ({sum(len(item['articles']) for item in snapshots.values())} article rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
