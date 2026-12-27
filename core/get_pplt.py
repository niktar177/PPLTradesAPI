"""
PPLTrades API — ядро. Единственная точка выхода в сеть для публичного API.
PPLTrades API — core. The single network entry point for the public API.

Всё остальное (price, history, listings, players, ...) — надстройки над get_pplt().
Everything else (price, history, listings, players, ...) is a thin wrapper over get_pplt().

Никакой авторизации, cookie или приватных маршрутов здесь нет и не будет.
No auth, no cookies, no private routes here — by design.
"""

from __future__ import annotations

import http.client
import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from typing import Any

__all__ = [
    "get_pplt",
    "set_base",
    "set_user_agent",
    "set_timeout",
    "set_retries",
    "set_backoff",
    "PPLTradesError",
    "NetworkError",
    "ParseError",
    "CloudflareBlockedError",
    "ApiError",
    "BadRequestError",
    "UnauthorizedError",
    "ForbiddenError",
    "NotFoundError",
    "ConflictError",
    "UnsupportedMediaError",
    "RateLimitError",
    "ServerError",
]


# ─────────────────────────────────────────────────────────────
# Конфигурация / Configuration
# ─────────────────────────────────────────────────────────────

# Базовый сервер. Меняется через set_base().
# Base server. Change it with set_base().
_BASE: str = "https://ppltrades.pages.dev"

# UA обязателен: дефолтный Python-urllib режется Cloudflare (error 1010).
# UA is mandatory: default Python-urllib gets blocked by Cloudflare (error 1010).
_USER_AGENT: str = "PPLTradesAPI/0.1"

# Таймаут одного HTTP-запроса, секунд.
# Single HTTP request timeout, seconds.
_TIMEOUT: float = 30.0

# Сколько повторов делать при 5xx / 429 / сети. 0 = без повторов.
# How many retries on 5xx / 429 / network errors. 0 = no retries.
_MAX_RETRIES: int = 2

# База экспоненциального backoff, секунд.
# Exponential backoff base, seconds.
_BACKOFF_BASE: float = 0.5

# Верхний предел ожидания по Retry-After, секунд. Чтобы не висеть вечно.
# Upper bound for Retry-After wait, seconds. So we never hang forever.
_RETRY_AFTER_CAP: float = 60.0

# Защита от бесконечного тела ответа, байт. 10 МиБ — с запасом.
# Guard against endless response bodies, bytes. 10 MiB — plenty.
_MAX_BODY_BYTES: int = 10 * 1024 * 1024


def set_base(url: str) -> None:
    """Сменить базовый сервер. Трейлинг-слэш убирается.
    Change the base server. Trailing slash is stripped."""
    global _BASE
    if not url:
        raise ValueError("BASE must not be empty")
    _BASE = url.rstrip("/")


def set_user_agent(ua: str) -> None:
    """Сменить User-Agent. Change the User-Agent."""
    global _USER_AGENT
    if not ua:
        raise ValueError("User-Agent must not be empty")
    _USER_AGENT = ua


def set_timeout(seconds: float) -> None:
    """Сменить таймаут одного запроса. Change the per-request timeout."""
    global _TIMEOUT
    if seconds <= 0:
        raise ValueError("timeout must be positive")
    _TIMEOUT = float(seconds)


def set_retries(n: int) -> None:
    """Сменить число повторов (0 = без повторов).
    Change the number of retries (0 = no retries)."""
    global _MAX_RETRIES
    if n < 0:
        raise ValueError("retries must be >= 0")
    _MAX_RETRIES = int(n)


def set_backoff(seconds: float) -> None:
    """Сменить базу backoff, секунд. Change the backoff base, seconds."""
    global _BACKOFF_BASE
    if seconds < 0:
        raise ValueError("backoff must be >= 0")
    _BACKOFF_BASE = float(seconds)


# ─────────────────────────────────────────────────────────────
# Ошибки / Errors
# ─────────────────────────────────────────────────────────────

class PPLTradesError(Exception):
    """База для всех ошибок библиотеки. Base for all library errors."""


class NetworkError(PPLTradesError):
    """Сеть: таймаут, обрыв, DNS, TLS.
    Network: timeout, disconnect, DNS, TLS."""


class ParseError(PPLTradesError):
    """Ответ 2xx, но тело — не JSON (или слишком большое).
    2xx response, but the body is not JSON (or too large)."""

    def __init__(self, message: str, body_head: str = "") -> None:
        super().__init__(message)
        self.body_head = body_head


class CloudflareBlockedError(PPLTradesError):
    """Cloudflare 1010/1020 и прочие блокировки. НЕ ретраить.
    Cloudflare 1010/1020 and other blocks. DO NOT retry."""

    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status = status
        self.body = body
        self.error_code = body.get("error_code")
        self.error_name = body.get("error_name")
        self.detail = body.get("detail") or body.get("title") or "Cloudflare block"
        self.retryable = bool(body.get("retryable", False))
        self.what_to_do = body.get("what_you_should_do", "")
        super().__init__(
            f"Cloudflare blocked the request: {self.detail} "
            f"(code={self.error_code}, name={self.error_name})"
        )


class ApiError(PPLTradesError):
    """Ошибка от самого API. Error returned by the API itself."""

    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self.body = body
        # Короткое человекочитаемое сообщение, если в теле есть что взять.
        # A short human-readable message if the body has something to grab.
        snippet = ""
        if isinstance(body, dict):
            for key in ("detail", "message", "error", "title"):
                value = body.get(key)
                if isinstance(value, str):
                    snippet = value
                    break
        elif isinstance(body, str):
            snippet = body[:200]
        super().__init__(f"API error {status}: {snippet or 'no details'}")


class BadRequestError(ApiError):
    """400 / 422 — неверные параметры. Bad parameters."""


class UnauthorizedError(ApiError):
    """401 — нужна авторизация. Authorization required."""


class ForbiddenError(ApiError):
    """403 — нет прав (и это не Cloudflare). No permission (not Cloudflare)."""


class NotFoundError(ApiError):
    """404 — путь или функция недоступны. Path or feature unavailable."""


class ConflictError(ApiError):
    """409 — конфликт состояния. State conflict."""


class UnsupportedMediaError(ApiError):
    """415 — нужен JSON. JSON required."""


class RateLimitError(ApiError):
    """429 — лимит частоты после всех повторов. Rate limited after retries."""

    def __init__(self, status: int, body: Any, retry_after: float | None = None) -> None:
        super().__init__(status, body)
        self.retry_after = retry_after


class ServerError(ApiError):
    """5xx — сервер сломался после всех повторов. Server failed after retries."""


# ─────────────────────────────────────────────────────────────
# Вспомогательное / Helpers
# ─────────────────────────────────────────────────────────────

def _build_url(version: str, path: str, params: dict[str, Any] | None) -> str:
    """Собрать URL: BASE + /version + path + ?query.
    Build URL: BASE + /version + path + ?query."""
    if not version or "/" in version:
        raise ValueError(f"bad version: {version!r}")
    if not path or not path.startswith("/"):
        raise ValueError(f"path must start with '/': {path!r}")

    url = f"{_BASE}/{version}{path}"

    if params:
        # None-значения пропускаем: "cursor=None" в query — почти всегда ошибка.
        # Skip None values: "cursor=None" in a query is almost always a bug.
        filtered = {k: v for k, v in params.items() if v is not None}
        if filtered:
            # quote_via=quote: пробелы -> %20, '@' и '=' в значениях кодируются.
            # Это важно для ключей вида 'enchanted_book@looting=3'.
            # quote_via=quote: spaces -> %20; '@' and '=' in values are encoded.
            # Crucial for keys like 'enchanted_book@looting=3'.
            query = urllib.parse.urlencode(
                filtered, doseq=True, quote_via=urllib.parse.quote
            )
            url = f"{url}?{query}"

    return url


def _parse_retry_after(value: str | None) -> float | None:
    """Разобрать Retry-After: секунды или HTTP-дата. Ограничиваем сверху.
    Parse Retry-After: seconds or HTTP-date. Capped from above."""
    if not value:
        return None
    value = value.strip()
    # Сначала пробуем как число секунд.
    # First, try as a number of seconds.
    try:
        secs = float(value)
        return max(0.0, min(secs, _RETRY_AFTER_CAP))
    except ValueError:
        pass
    # Потом как HTTP-дату (RFC 7231).
    # Then as an HTTP-date (RFC 7231).
    try:
        dt = parsedate_to_datetime(value)
        delta = dt.timestamp() - time.time()
        return max(0.0, min(delta, _RETRY_AFTER_CAP))
    except Exception:
        return None


def _backoff_delay(attempt: int) -> float:
    """Экспоненциальный backoff с джиттером. attempt: 0, 1, 2, ...
    Exponential backoff with jitter. attempt: 0, 1, 2, ..."""
    raw = _BACKOFF_BASE * (2 ** attempt)
    # 0.5..1.0 от базы — чтобы клиенты не били синхронно.
    # 0.5..1.0 of the base — so clients do not hammer in sync.
    return raw * (0.5 + random.random() * 0.5)


def _is_cloudflare_body(body: Any) -> bool:
    """Cloudflare-ответ? Смотрим на флаг cloudflare_error в теле.
    Cloudflare response? Check the cloudflare_error flag in the body."""
    return isinstance(body, dict) and body.get("cloudflare_error") is True


def _decode_json(raw: bytes) -> Any:
    """Распарсить JSON. Пустое тело -> None. Не JSON -> ParseError.
    Parse JSON. Empty body -> None. Not JSON -> ParseError."""
    if not raw:
        return None
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"response is not valid JSON: {exc}", text[:200]) from exc


def _read_body(resp) -> bytes:
    """Прочитать тело с ограничением размера.
    Read the body with a size cap."""
    # Читаем на 1 байт больше лимита, чтобы понять, что тело больше допустимого.
    # Read one byte over the cap to detect an oversized body.
    data = resp.read(_MAX_BODY_BYTES + 1)
    if len(data) > _MAX_BODY_BYTES:
        raise ParseError(
            f"response body exceeds {_MAX_BODY_BYTES} bytes",
            data[:200].decode("utf-8", errors="replace"),
        )
    return data


def _normalize_headers(headers) -> dict[str, str]:
    """Заголовки в нижнем регистре: HTTP-заголовки регистронезависимы.
    Lowercase headers: HTTP headers are case-insensitive."""
    if not headers:
        return {}
    try:
        items = headers.items()
    except AttributeError:
        return {}
    return {str(k).lower(): str(v) for k, v in items}


def _one_request(
        url: str,
        method: str,
        headers: dict[str, str],
        timeout: float,
) -> tuple[int, dict[str, str], bytes]:
    """Один HTTP-запрос. Возвращает (status, headers, body) даже для 4xx/5xx.
    One HTTP request. Returns (status, headers, body) even for 4xx/5xx."""
    req = urllib.request.Request(url, method=method)
    for key, value in headers.items():
        req.add_header(key, value)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = _read_body(resp)
            return resp.status, _normalize_headers(resp.headers), body

    except urllib.error.HTTPError as exc:
        # HTTPError — это уже ответ с кодом 4xx/5xx. Тело читаем тоже.
        # HTTPError is a 4xx/5xx response. Read the body as well.
        try:
            body = exc.read(_MAX_BODY_BYTES + 1)
            if len(body) > _MAX_BODY_BYTES:
                body = body[:_MAX_BODY_BYTES]
        except Exception:
            body = b""
        finally:
            try:
                exc.close()
            except Exception:
                pass
        return exc.code, _normalize_headers(exc.headers), body

    except urllib.error.URLError as exc:
        raise NetworkError(f"network error: {exc.reason}") from exc
    except TimeoutError as exc:
        raise NetworkError(f"timeout after {timeout}s") from exc
    except http.client.HTTPException as exc:
        # IncompleteRead, RemoteDisconnected и прочие протокольные сбои.
        # IncompleteRead, RemoteDisconnected and other protocol failures.
        raise NetworkError(f"HTTP protocol error: {exc}") from exc
    except OSError as exc:
        raise NetworkError(f"OS error: {exc}") from exc


# ─────────────────────────────────────────────────────────────
# Главная функция / The main function
# ─────────────────────────────────────────────────────────────

def get_pplt(
        version: str,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
) -> Any:
    """
    Единственная точка выхода в сеть для публичного API PPLTrades.

    The single network entry point for the PPLTrades public API.

    Args:
        version: версия API, например "v1". Первый позиционный аргумент.
                 API version, e.g. "v1". First positional argument.
        path: путь без версии, например "/prices" или "/players/0x02".
              Вызывающий код сам кодирует path-параметры (ник и т.п.).
              Path without the version, e.g. "/prices" or "/players/0x02".
              The caller encodes path params (nickname, etc.) themselves.
        params: query-параметры (dict). Внутри URL-кодируются, None пропускаются.
                Query parameters (dict). URL-encoded internally, None values skipped.
        method: HTTP-метод. Сейчас используется только "GET", но оставлен
                параметром на будущее (публичные POST-маршруты, если появятся).
                HTTP method. Only "GET" is used now, kept as a parameter for
                future public POST routes, if any.
        headers: дополнительные заголовки. Для будущего (Authorization и т.п.).
                 Extra headers. For the future (Authorization, etc.).
        timeout: таймаут, секунд. None -> значение из конфига.
                 Timeout in seconds. None -> value from config.

    Returns:
        Распарсенный JSON (обычно dict). Пустое тело -> None.
        Parsed JSON (usually a dict). Empty body -> None.

    Raises:
        NetworkError: таймаут, обрыв, DNS, TLS.
        CloudflareBlockedError: 403 с флагом cloudflare_error. Не ретраится.
        ParseError: 2xx, но тело не JSON (или слишком большое).
        BadRequestError: 400, 422.
        UnauthorizedError: 401.
        ForbiddenError: 403 без cloudflare_error.
        NotFoundError: 404 (для /players — легитимный ответ).
        ConflictError: 409.
        UnsupportedMediaError: 415.
        RateLimitError: 429 после исчерпания повторов (есть .retry_after).
        ServerError: 5xx после исчерпания повторов.
        ApiError: любой другой не-2xx.
    """
    url = _build_url(version, path, params)
    actual_timeout = _TIMEOUT if timeout is None else float(timeout)

    # Собираем заголовки. UA — обязательный, остальное — как просили.
    # Build headers. UA is mandatory; the rest is as requested.
    req_headers: dict[str, str] = {
        "Accept": "application/json",
        "User-Agent": _USER_AGENT,
    }
    if method.upper() == "POST":
        # Пока не используется, но пусть будет: на POST сервер ждёт JSON.
        # Not used yet, but keep it: the server expects JSON on POST.
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)

    last_exc: Exception | None = None

    # Цикл: 1 попытка + _MAX_RETRIES повторов.
    # Loop: 1 attempt + _MAX_RETRIES retries.
    for attempt in range(_MAX_RETRIES + 1):
        try:
            status, resp_headers, raw_body = _one_request(
                url, method.upper(), req_headers, actual_timeout
            )
        except NetworkError as exc:
            # Сеть — ретраим с backoff.
            # Network — retry with backoff.
            last_exc = exc
            if attempt < _MAX_RETRIES:
                time.sleep(_backoff_delay(attempt))
                continue
            raise

        # Тело парсим один раз — оно нужно и для успеха, и для ошибок.
        # Parse the body once — needed for both success and error paths.
        try:
            body = _decode_json(raw_body)
        except ParseError:
            if 200 <= status < 300:
                # 2xx, но не JSON — это уже проблема, ретраить бессмысленно.
                # 2xx but not JSON — a real problem, retrying is pointless.
                raise
            # Не-2xx и не JSON — оставим как текст, чтобы попало в ApiError.
            # Non-2xx and not JSON — keep as text so it ends up in ApiError.
            body = raw_body.decode("utf-8", errors="replace")

        # 2xx — успех, возвращаем как есть.
        # 2xx — success, return as is.
        if 200 <= status < 300:
            return body

        # Cloudflare? По флагу в теле. Не ретраить.
        # Cloudflare? By the flag in the body. Do not retry.
        if _is_cloudflare_body(body):
            raise CloudflareBlockedError(status, body)  # type: ignore[arg-type]

        # 429 — ретраить, уважая Retry-After (если он есть).
        # 429 — retry, respecting Retry-After (if present).
        if status == 429:
            # Заголовки уже в нижнем регистре после _normalize_headers.
            # Headers are already lowercase after _normalize_headers.
            retry_after = _parse_retry_after(resp_headers.get("retry-after"))
            if attempt < _MAX_RETRIES:
                delay = (
                    retry_after
                    if retry_after is not None
                    else _backoff_delay(attempt)
                )
                time.sleep(delay)
                continue
            raise RateLimitError(status, body, retry_after=retry_after)

        # 5xx — ретраить.
        # 5xx — retry.
        if 500 <= status < 600:
            last_exc = ServerError(status, body)
            if attempt < _MAX_RETRIES:
                time.sleep(_backoff_delay(attempt))
                continue
            raise last_exc

        # 4xx (кроме 429) — не ретраить, классифицируем.
        # 4xx (except 429) — do not retry, classify.
        if status in (400, 422):
            raise BadRequestError(status, body)
        if status == 401:
            raise UnauthorizedError(status, body)
        if status == 403:
            raise ForbiddenError(status, body)
        if status == 404:
            raise NotFoundError(status, body)
        if status == 409:
            raise ConflictError(status, body)
        if status == 415:
            raise UnsupportedMediaError(status, body)

        # Всё остальное — общая ошибка API.
        # Anything else — a generic API error.
        raise ApiError(status, body)

    # Сюда дойдём, только если цикл завершился без return/raise — почти невозможно.
    # We get here only if the loop ended without a return/raise — nearly impossible.
    raise last_exc if last_exc is not None else PPLTradesError("unreachable")