"""Safe wrappers for WeChat mass-send and article analytics APIs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as date_type
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import requests


API_BASE_URL = "https://api.weixin.qq.com"
MASS_SEND_PATH = "/cgi-bin/message/mass/sendall"
MASS_STATUS_PATH = "/cgi-bin/message/mass/get"
FREE_PUBLISH_SUBMIT_PATH = "/cgi-bin/freepublish/submit"
FREE_PUBLISH_STATUS_PATH = "/cgi-bin/freepublish/get"
DATACUBE_ENDPOINTS = {
    "getarticleread",
    "getarticleshare",
    "getbizsummary",
    "getarticletotaldetail",
    "getarticlesummary",
    "getarticletotal",
    "getusersummary",
    "getusercumulate",
}


@dataclass(frozen=True)
class MassSendResult:
    msg_id: str
    msg_data_id: str


@dataclass(frozen=True)
class MassStatus:
    msg_id: str
    status: str
    total_count: int
    sent_count: int
    error_count: int


@dataclass(frozen=True)
class FreePublishSubmission:
    publish_id: str
    msg_data_id: str | None


@dataclass(frozen=True)
class FreePublishStatus:
    publish_id: str
    status: int
    article_id: str | None
    article_url: str | None


class WeChatAPIError(RuntimeError):
    """A credential-safe error returned by or while calling WeChat."""

    def __init__(self, code: int, message: str, *, path: str):
        self.code = code
        self.path = path
        super().__init__(f"WeChat API {path} failed ({code}): {message}")


def _required_text(name: str, value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value.strip()


def _post_json(
    path: str,
    access_token: str,
    body: dict[str, Any],
    *,
    request_post: Callable[..., Any] = requests.post,
    timeout: int = 30,
) -> dict[str, Any]:
    token = _required_text("access_token", access_token)
    try:
        response = request_post(
            f"{API_BASE_URL}{path}",
            params={"access_token": token},
            json=body,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise WeChatAPIError(
            -1,
            f"transport error: {type(exc).__name__}",
            path=path,
        ) from None
    except (TypeError, ValueError) as exc:
        raise WeChatAPIError(
            -2,
            f"invalid JSON response: {type(exc).__name__}",
            path=path,
        ) from None

    if not isinstance(payload, dict):
        raise WeChatAPIError(-2, "response must be a JSON object", path=path)

    raw_code = payload.get("errcode", 0)
    try:
        code = int(raw_code)
    except (TypeError, ValueError):
        raise WeChatAPIError(-2, "errcode must be an integer", path=path) from None
    if code != 0:
        message = payload.get("errmsg")
        safe_message = message if isinstance(message, str) else "unknown WeChat error"
        safe_message = safe_message.replace(token, "[redacted]")
        raise WeChatAPIError(code, safe_message, path=path)

    return payload


def send_all(
    access_token: str,
    media_id: str,
    clientmsgid: str,
    *,
    request_post: Callable[..., Any] = requests.post,
) -> MassSendResult:
    """Send one mpnews draft to all followers with duplicate protection."""

    token = _required_text("access_token", access_token)
    media = _required_text("media_id", media_id)
    client_id = _required_text("clientmsgid", clientmsgid)
    if len(client_id) > 64:
        raise ValueError("clientmsgid must be at most 64 characters")

    payload = _post_json(
        MASS_SEND_PATH,
        token,
        {
            "filter": {"is_to_all": True},
            "mpnews": {"media_id": media},
            "msgtype": "mpnews",
            "send_ignore_reprint": 0,
            "clientmsgid": client_id,
        },
        request_post=request_post,
    )

    msg_id = payload.get("msg_id")
    msg_data_id = payload.get("msg_data_id")
    if msg_id in (None, ""):
        raise WeChatAPIError(-2, "missing msg_id", path=MASS_SEND_PATH)
    if msg_data_id in (None, ""):
        raise WeChatAPIError(-2, "missing msg_data_id", path=MASS_SEND_PATH)

    return MassSendResult(msg_id=str(msg_id), msg_data_id=str(msg_data_id))


def _count(payload: dict[str, Any], name: str) -> int:
    value = payload.get(name, 0)
    try:
        return int(value)
    except (TypeError, ValueError):
        raise WeChatAPIError(
            -2,
            f"{name} must be an integer",
            path=MASS_STATUS_PATH,
        ) from None


def get_mass_status(
    access_token: str,
    msg_id: str,
    *,
    request_post: Callable[..., Any] = requests.post,
) -> MassStatus:
    """Return the platform truth for a submitted mass-send job."""

    token = _required_text("access_token", access_token)
    requested_msg_id = _required_text("msg_id", msg_id)
    payload = _post_json(
        MASS_STATUS_PATH,
        token,
        {"msg_id": requested_msg_id},
        request_post=request_post,
    )

    status = payload.get("msg_status")
    if not isinstance(status, str) or not status:
        raise WeChatAPIError(-2, "missing msg_status", path=MASS_STATUS_PATH)

    response_msg_id = payload.get("msg_id", requested_msg_id)
    return MassStatus(
        msg_id=str(response_msg_id),
        status=status,
        total_count=_count(payload, "total_count"),
        sent_count=_count(payload, "sent_count"),
        error_count=_count(payload, "error_count"),
    )


def _article_url(value: Any) -> str:
    raw = _required_text("article_url", value)
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or parsed.netloc != "mp.weixin.qq.com":
        raise WeChatAPIError(
            -2,
            "invalid article_url",
            path=FREE_PUBLISH_STATUS_PATH,
        )
    return urlunsplit(("https", parsed.netloc, parsed.path, parsed.query, parsed.fragment))


def submit_free_publish(
    access_token: str,
    media_id: str,
    *,
    request_post: Callable[..., Any] = requests.post,
) -> FreePublishSubmission:
    """Submit one draft for direct publication without a mass send."""

    payload = _post_json(
        FREE_PUBLISH_SUBMIT_PATH,
        access_token,
        {"media_id": _required_text("media_id", media_id)},
        request_post=request_post,
    )
    raw_publish_id = payload.get("publish_id")
    if isinstance(raw_publish_id, bool) or not isinstance(raw_publish_id, (str, int)):
        raise WeChatAPIError(-2, "invalid publish_id", path=FREE_PUBLISH_SUBMIT_PATH)
    publish_id = str(raw_publish_id).strip()
    if not publish_id:
        raise WeChatAPIError(-2, "invalid publish_id", path=FREE_PUBLISH_SUBMIT_PATH)
    raw_msg_data_id = payload.get("msg_data_id")
    msg_data_id = None if raw_msg_data_id in (None, "") else str(raw_msg_data_id)
    return FreePublishSubmission(publish_id=publish_id, msg_data_id=msg_data_id)


def get_free_publish_status(
    access_token: str,
    publish_id: str,
    *,
    request_post: Callable[..., Any] = requests.post,
) -> FreePublishStatus:
    """Return direct-publication status and its final article URL when ready."""

    requested_id = _required_text("publish_id", publish_id)
    payload = _post_json(
        FREE_PUBLISH_STATUS_PATH,
        access_token,
        {"publish_id": requested_id},
        request_post=request_post,
    )
    try:
        status = int(payload["publish_status"])
    except (KeyError, TypeError, ValueError):
        raise WeChatAPIError(
            -2,
            "invalid publish_status",
            path=FREE_PUBLISH_STATUS_PATH,
        ) from None

    article_id = payload.get("article_id")
    article_url = None
    if status == 0:
        detail = payload.get("article_detail")
        items = detail.get("item") if isinstance(detail, dict) else None
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            raise WeChatAPIError(
                -2,
                "missing article detail",
                path=FREE_PUBLISH_STATUS_PATH,
            )
        article_url = _article_url(items[0].get("article_url"))

    return FreePublishStatus(
        publish_id=str(payload.get("publish_id") or requested_id),
        status=status,
        article_id=None if article_id in (None, "") else str(article_id),
        article_url=article_url,
    )


def fetch_datacube(
    access_token: str,
    endpoint: str,
    date: str,
    *,
    request_post: Callable[..., Any] = requests.post,
) -> dict[str, Any]:
    """Fetch one day from an explicitly allowed WeChat analytics endpoint."""

    token = _required_text("access_token", access_token)
    endpoint_name = _required_text("endpoint", endpoint)
    if endpoint_name not in DATACUBE_ENDPOINTS:
        raise ValueError(f"unsupported datacube endpoint: {endpoint_name}")

    date_text = _required_text("date", date)
    try:
        date_type.fromisoformat(date_text)
    except ValueError:
        raise ValueError(f"date must use YYYY-MM-DD: {date_text}") from None

    return _post_json(
        f"/datacube/{endpoint_name}",
        token,
        {"begin_date": date_text, "end_date": date_text},
        request_post=request_post,
    )
