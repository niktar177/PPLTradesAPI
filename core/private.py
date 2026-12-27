"""
PPLTrades Private API — ядро.
PPLTrades Private API — core.

Единственная точка выхода в сеть для приватного API (/v1/api/...).
Single network entry point for the private API (/v1/api/...).
"""

from __future__ import annotations

import collections
import http.client
import json
import os
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from typing import Any

__all__ = [
    "get_private_pplt",
    "private_api_key",
    "set_base",
    "set_user_agent",
    "set_timeout",
    "set_retries",
    "set_backoff",
    "set_storage_path",
    "set_log_path",
    "set_private_key",
    "add_user",
    "add_key",
    "remove_user",
    "remove_key",
    "users",
    "log_count",
    "auto_clean",
    "clear_log",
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
    "StorageError",
    "UserNotFoundError",
    "UserExistsError",
    "KeyNotFoundError",
    "KeyIndexError",
    "NoKeysError",
    "DefaultUserInUseError",
    "DefaultKeyInUseError",
]


# ─────────────────────────────────────────────────────────────
# Конфигурация / Configuration
# ─────────────────────────────────────────────────────────────

_BASE: str = "https://ppltrades.pages.dev"
_USER_AGENT: str = "PPLTradesPrivateAPI/0.1"
_TIMEOUT: float = 30.0
_MAX_RETRIES: int = 2
_BACKOFF_BASE: float = 0.5
_RETRY_AFTER_CAP: float = 3600.0
_MAX_BODY_BYTES: int = 10 * 1024 * 1024

_MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
_KEYS_PATH: str = os.path.join(_MODULE_DIR, "private_keys.json")
_LOG_PATH: str = os.path.join(_MODULE_DIR, "private_log.json")

# Выбранный по умолчанию ключ: (номер пользователя, номер ключа).
# Default selected key: (user index, key index).
private_api_key: tuple[int, int] = (0, 0)

# Лимиты: bucket -> (limit, window_seconds).
_LIMITS: dict[str, tuple[int, float]] = {
    "shop": (60, 60.0),
    "wallet": (30, 60.0),
    "wallet_deposit": (10, 60.0),
    "wallet_withdraw": (10, 60.0),
    "observations": (300, 3600.0),
    "ip": (120, 60.0),
}

_LOCK = threading.RLock()
_LOADED_CONFIG = False
_LOADED_LOG = False

# Внутреннее состояние: список пользователей [{"nick": str, "keys": [str, ...]}, ...].
_USERS: list[dict[str, Any]] = []

# Журнал запросов (JSON-массив) и индекс для лимитов в памяти.
_LOG: list[dict[str, Any]] = []
_RATE_INDEX: dict[tuple[str, str], collections.deque[float]] = {}
_PAUSED_UNTIL: dict[tuple[str, str], float] = {}


def set_base(url: str) -> None:
    global _BASE
    if not url:
        raise ValueError("BASE must not be empty")
    _BASE = url.rstrip("/")


def set_user_agent(ua: str) -> None:
    global _USER_AGENT
    if not ua:
        raise ValueError("User-Agent must not be empty")
    _USER_AGENT = ua


def set_timeout(seconds: float) -> None:
    global _TIMEOUT
    if seconds <= 0:
        raise ValueError("timeout must be positive")
    _TIMEOUT = float(seconds)


def set_retries(n: int) -> None:
    global _MAX_RETRIES
    if n < 0:
        raise ValueError("retries must be >= 0")
    _MAX_RETRIES = int(n)


def set_backoff(seconds: float) -> None:
    global _BACKOFF_BASE
    if seconds < 0:
        raise ValueError("backoff must be >= 0")
    _BACKOFF_BASE = float(seconds)


def set_storage_path(path: str) -> None:
    """Сменить путь к private_keys.json. Change path to private_keys.json."""
    global _KEYS_PATH, _LOADED_CONFIG
    if not path:
        raise ValueError("storage path must not be empty")
    with _LOCK:
        _KEYS_PATH = path
        _LOADED_CONFIG = False
        _ensure_config_loaded()


def set_log_path(path: str) -> None:
    """Сменить путь к private_log.json. Change path to private_log.json."""
    global _LOG_PATH, _LOADED_LOG
    if not path:
        raise ValueError("log path must not be empty")
    with _LOCK:
        _LOG_PATH = path
        _LOADED_LOG = False
        _ensure_log_loaded()


# ─────────────────────────────────────────────────────────────
# Ошибки / Errors
# ─────────────────────────────────────────────────────────────

class PPLTradesError(Exception):
    """База для всех ошибок библиотеки. Base for all library errors."""


class NetworkError(PPLTradesError):
    """Сеть: таймаут, обрыв, DNS, TLS."""


class ParseError(PPLTradesError):
    """Ответ 2xx, но тело — не JSON (или слишком большое)."""

    def __init__(self, message: str, body_head: str = "") -> None:
        super().__init__(message)
        self.body_head = body_head


class CloudflareBlockedError(PPLTradesError):
    """Cloudflare 1010/1020 и прочие блокировки. НЕ ретраить."""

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
    """Ошибка от самого API."""

    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self.body = body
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
    """400 / 422 — неверные параметры."""


class UnauthorizedError(ApiError):
    """401 — нужна авторизация / ключ недействителен."""


class ForbiddenError(ApiError):
    """403 — нет прав (и это не Cloudflare)."""


class NotFoundError(ApiError):
    """404 — путь или функция недоступны."""


class ConflictError(ApiError):
    """409 — конфликт состояния."""


class UnsupportedMediaError(ApiError):
    """415 — нужен JSON."""


class RateLimitError(ApiError):
    """429 — лимит частоты (серверный или локальный)."""

    def __init__(
        self,
        status: int,
        body: Any,
        retry_after: float | None = None,
        *,
        user: str | None = None,
        bucket: str | None = None,
    ) -> None:
        super().__init__(status, body)
        self.retry_after = retry_after
        self.user = user
        self.bucket = bucket


class ServerError(ApiError):
    """5xx — сервер сломался после всех повторов."""


class StorageError(PPLTradesError):
    """Ошибка чтения/записи локальных файлов."""


class UserNotFoundError(PPLTradesError):
    """Пользователь с таким ником/номером не найден."""


class UserExistsError(PPLTradesError):
    """Пользователь с таким ником уже существует."""


class KeyNotFoundError(PPLTradesError):
    """Ключ не найден."""


class KeyIndexError(PPLTradesError):
    """Неверный номер ключа."""


class NoKeysError(PPLTradesError):
    """У пользователя нет ключей."""


class DefaultUserInUseError(PPLTradesError):
    """Нельзя удалить пользователя, выбранного по умолчанию."""


class DefaultKeyInUseError(PPLTradesError):
    """Нельзя удалить ключ, выбранный по умолчанию."""


# ─────────────────────────────────────────────────────────────
# Файлы конфигурации и лога / Config and log files
# ─────────────────────────────────────────────────────────────

def _write_json_atomic(path: str, data: Any) -> None:
    """Атомарно записать JSON. Atomically write JSON."""
    directory = os.path.dirname(os.path.abspath(path))
    try:
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp_path = f"{path}.tmp.{os.getpid()}"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
    except OSError as exc:
        raise StorageError(f"cannot write {path}: {exc}") from exc


def _ensure_config_loaded() -> None:
    global _LOADED_CONFIG, _USERS, private_api_key
    if _LOADED_CONFIG:
        return
    if os.path.exists(_KEYS_PATH):
        try:
            with open(_KEYS_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageError(f"cannot read {_KEYS_PATH}: {exc}") from exc
        if not isinstance(raw, dict):
            raise StorageError(f"{_KEYS_PATH}: expected JSON object")
        default = raw.get("default", [0, 0])
        if (
            isinstance(default, list)
            and len(default) == 2
            and all(isinstance(x, int) for x in default)
        ):
            private_api_key = (default[0], default[1])
        else:
            private_api_key = (0, 0)
        users_raw = raw.get("users", [])
        if not isinstance(users_raw, list):
            raise StorageError(f"{_KEYS_PATH}: 'users' must be a list")
        parsed: list[dict[str, Any]] = []
        for item in users_raw:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("nick"), str)
                or not isinstance(item.get("keys"), list)
            ):
                raise StorageError(f"{_KEYS_PATH}: bad user entry")
            parsed.append(
                {
                    "nick": item["nick"],
                    "keys": [str(k) for k in item["keys"]],
                }
            )
        _USERS = parsed
    else:
        _USERS = []
    _LOADED_CONFIG = True


def _save_config() -> None:
    _ensure_config_loaded()
    payload = {
        "default": [private_api_key[0], private_api_key[1]],
        "users": [
            {"nick": u["nick"], "keys": list(u["keys"])}
            for u in _USERS
        ],
    }
    _write_json_atomic(_KEYS_PATH, payload)


def _rebuild_rate_index_from_log() -> None:
    _RATE_INDEX.clear()
    now = time.time()
    max_window = max(w for _, w in _LIMITS.values())
    cutoff = now - max_window
    for entry in _LOG:
        if not isinstance(entry, dict):
            continue
        ts = entry.get("ts")
        user = entry.get("user")
        bucket = entry.get("bucket")
        if not isinstance(ts, (int, float)) or not isinstance(user, str):
            continue
        if ts < cutoff:
            continue
        ts = float(ts)
        _RATE_INDEX.setdefault(("__ip__", "ip"), collections.deque()).append(ts)
        if isinstance(bucket, str):
            _RATE_INDEX.setdefault((user, bucket), collections.deque()).append(ts)
            if bucket in ("wallet_deposit", "wallet_withdraw"):
                _RATE_INDEX.setdefault((user, "wallet"), collections.deque()).append(ts)


def _ensure_log_loaded() -> None:
    global _LOADED_LOG, _LOG
    if _LOADED_LOG:
        return
    if os.path.exists(_LOG_PATH):
        try:
            with open(_LOG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except (OSError, json.JSONDecodeError) as exc:
            raise StorageError(f"cannot read {_LOG_PATH}: {exc}") from exc
        if not isinstance(raw, list):
            raise StorageError(f"{_LOG_PATH}: expected JSON array")
        _LOG = raw
    else:
        _LOG = []
    _rebuild_rate_index_from_log()
    _LOADED_LOG = True


def _append_log_entry(entry: dict[str, Any]) -> None:
    _ensure_log_loaded()
    _LOG.append(entry)
    _write_json_atomic(_LOG_PATH, _LOG)


# ─────────────────────────────────────────────────────────────
# Управление пользователями и ключами / Users & keys management
# ─────────────────────────────────────────────────────────────

def _find_user_index(nick: str) -> int:
    for idx, item in enumerate(_USERS):
        if item["nick"] == nick:
            return idx
    raise UserNotFoundError(f"user not found: {nick!r}")


def add_user(nick: str) -> None:
    """Добавить пользователя по нику. Add a user by nickname."""
    if not nick or not isinstance(nick, str):
        raise ValueError("nick must be a non-empty string")
    with _LOCK:
        _ensure_config_loaded()
        try:
            _find_user_index(nick)
        except UserNotFoundError:
            pass
        else:
            raise UserExistsError(f"user already exists: {nick!r}")
        _USERS.append({"nick": nick, "keys": []})
        _save_config()


def add_key(nick: str, secret: str) -> None:
    """Добавить API-ключ пользователю. Add an API key to a user."""
    if not secret or not isinstance(secret, str):
        raise ValueError("secret must be a non-empty string")
    with _LOCK:
        _ensure_config_loaded()
        idx = _find_user_index(nick)
        _USERS[idx]["keys"].append(secret)
        _save_config()


def remove_user(nick: str) -> None:
    """Удалить пользователя. Нельзя удалить выбранного по умолчанию."""
    with _LOCK:
        _ensure_config_loaded()
        idx = _find_user_index(nick)
        if private_api_key[0] == idx:
            raise DefaultUserInUseError(
                f"cannot remove default user {nick!r} (index {idx})"
            )
        _USERS.pop(idx)
        _save_config()


def remove_key(nick: str, key_idx: int) -> None:
    """Удалить ключ по нику и номеру. Нельзя удалить ключ по умолчанию."""
    if not isinstance(key_idx, int):
        raise KeyIndexError("key index must be int")
    with _LOCK:
        _ensure_config_loaded()
        user_idx = _find_user_index(nick)
        keys = _USERS[user_idx]["keys"]
        if key_idx < 0 or key_idx >= len(keys):
            raise KeyIndexError(f"key index {key_idx} out of range")
        if private_api_key == (user_idx, key_idx):
            raise DefaultKeyInUseError(
                f"cannot remove default key {key_idx} of user {nick!r}"
            )
        keys.pop(key_idx)
        _save_config()


def users() -> dict[str, int]:
    """Вернуть {ник: количество_ключей}. Return {nick: key_count}."""
    with _LOCK:
        _ensure_config_loaded()
        return {u["nick"]: len(u["keys"]) for u in _USERS}


def set_private_key(user: int, key: int) -> None:
    """Сменить ключ по умолчанию. Change the default key."""
    if not isinstance(user, int) or not isinstance(key, int):
        raise KeyIndexError("user and key must be int")
    with _LOCK:
        _ensure_config_loaded()
        if user < 0 or user >= len(_USERS):
            raise UserNotFoundError(f"user index {user} out of range")
        keys = _USERS[user]["keys"]
        if not keys:
            raise NoKeysError(f"user {_USERS[user]['nick']!r} has no keys")
        if key < 0 or key >= len(keys):
            raise KeyIndexError(f"key index {key} out of range")
        global private_api_key
        private_api_key = (user, key)
        _save_config()


# ─────────────────────────────────────────────────────────────
# Лог / Log helpers
# ─────────────────────────────────────────────────────────────

def log_count() -> int:
    """Количество записей в private_log.json. Number of log entries."""
    with _LOCK:
        _ensure_log_loaded()
        return len(_LOG)


def auto_clean(seconds: float = 86400.0) -> int:
    """Удалить записи старше указанного числа секунд (по умолчанию 24 часа).
    Remove entries older than given seconds (default 24h)."""
    if seconds < 0:
        raise ValueError("seconds must be >= 0")
    with _LOCK:
        _ensure_log_loaded()
        cutoff = time.time() - seconds
        before = len(_LOG)
        _LOG[:] = [e for e in _LOG if isinstance(e, dict) and float(e.get("ts", 0)) >= cutoff]
        removed = before - len(_LOG)
        if removed:
            _write_json_atomic(_LOG_PATH, _LOG)
            _rebuild_rate_index_from_log()
        return removed


def clear_log(until_ts: float = 0.0) -> int:
    """Удалить все записи с ts < until_ts (0 — очистить полностью).
    Remove all entries with ts < until_ts (0 — clear all)."""
    with _LOCK:
        _ensure_log_loaded()
        before = len(_LOG)
        _LOG[:] = [e for e in _LOG if isinstance(e, dict) and float(e.get("ts", 0)) >= until_ts]
        removed = before - len(_LOG)
        if removed:
            _write_json_atomic(_LOG_PATH, _LOG)
            _rebuild_rate_index_from_log()
        return removed


# ─────────────────────────────────────────────────────────────
# Вспомогательное / Helpers
# ─────────────────────────────────────────────────────────────

def _build_url(version: str, path: str, params: dict[str, Any] | None) -> str:
    if not version or "/" in version:
        raise ValueError(f"bad version: {version!r}")
    if not path or not path.startswith("/"):
        raise ValueError(f"path must start with '/': {path!r}")

    url = f"{_BASE}/{version}/api{path}"
    if params:
        filtered = {k: v for k, v in params.items() if v is not None}
        if filtered:
            query = urllib.parse.urlencode(
                filtered, doseq=True, quote_via=urllib.parse.quote
            )
            url = f"{url}?{query}"
    return url


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        secs = float(value)
        return max(0.0, min(secs, _RETRY_AFTER_CAP))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(value)
        delta = dt.timestamp() - time.time()
        return max(0.0, min(delta, _RETRY_AFTER_CAP))
    except Exception:
        return None


def _backoff_delay(attempt: int) -> float:
    raw = _BACKOFF_BASE * (2 ** attempt)
    return raw * (0.5 + random.random() * 0.5)


def _is_cloudflare_body(body: Any) -> bool:
    return isinstance(body, dict) and body.get("cloudflare_error") is True


def _decode_json(raw: bytes) -> Any:
    if not raw:
        return None
    text = raw.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(f"response is not valid JSON: {exc}", text[:200]) from exc


def _read_body(resp) -> bytes:
    data = resp.read(_MAX_BODY_BYTES + 1)
    if len(data) > _MAX_BODY_BYTES:
        raise ParseError(
            f"response body exceeds {_MAX_BODY_BYTES} bytes",
            data[:200].decode("utf-8", errors="replace"),
        )
    return data


def _normalize_headers(headers) -> dict[str, str]:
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
    body_bytes: bytes | None,
    timeout: float,
) -> tuple[int, dict[str, str], bytes]:
    req = urllib.request.Request(url, data=body_bytes, method=method)
    for key, value in headers.items():
        req.add_header(key, value)

    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = _read_body(resp)
            return resp.status, _normalize_headers(resp.headers), body
    except urllib.error.HTTPError as exc:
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
        raise NetworkError(f"HTTP protocol error: {exc}") from exc
    except OSError as exc:
        raise NetworkError(f"OS error: {exc}") from exc


def _buckets_for(path: str, method: str) -> list[str]:
    """Определить бакеты лимитов по пути и методу (без IP-бакета).
    Determine rate-limit buckets by path and method (excluding IP bucket)."""
    norm = path.rstrip("/") or "/"
    m = method.upper()
    if norm == "/wallet/deposit-notices" and m == "POST":
        return ["wallet", "wallet_deposit"]
    if norm == "/wallet/withdrawals" and m == "POST":
        return ["wallet", "wallet_withdraw"]
    if norm == "/wallet" or norm.startswith("/wallet/"):
        return ["wallet"]
    if norm == "/shop" or norm.startswith("/shop/"):
        return ["shop"]
    if norm in ("/observations", "/observation-window") or norm.startswith("/observations/"):
        return ["observations"]
    return []


def _primary_bucket(path: str, method: str) -> str:
    buckets = _buckets_for(path, method)
    if buckets:
        return buckets[-1]
    return "ip"


def _resolve_credentials(user: int | None, key: int | None) -> tuple[int, int, str, str]:
    with _LOCK:
        _ensure_config_loaded()
        if user is None:
            user_idx = private_api_key[0]
            if key is None:
                key_idx = private_api_key[1]
            else:
                key_idx = key
        else:
            user_idx = user
            if key is None:
                key_idx = 0
            else:
                key_idx = key

        if user_idx < 0 or user_idx >= len(_USERS):
            raise UserNotFoundError(f"user index {user_idx} out of range")
        user_obj = _USERS[user_idx]
        keys = user_obj["keys"]
        if not keys:
            raise NoKeysError(f"user {user_obj['nick']!r} has no keys")
        if key_idx < 0 or key_idx >= len(keys):
            raise KeyIndexError(f"key index {key_idx} out of range")
        return user_idx, key_idx, user_obj["nick"], keys[key_idx]


def _reserve_rate_limit(nick: str, buckets: list[str], wait: bool) -> None:
    """Проверить и зарезервировать слоты лимитов (или ждать при wait=True).
    Check and reserve rate-limit slots (or sleep when wait=True)."""
    all_buckets = list(buckets)
    if "ip" not in all_buckets:
        all_buckets.append("ip")

    while True:
        blocked: list[tuple[tuple[str, str], str, float]] = []
        with _LOCK:
            _ensure_log_loaded()
            now = time.time()
            for bucket in all_buckets:
                if bucket == "ip":
                    idx_key = ("__ip__", "ip")
                else:
                    idx_key = (nick, bucket)
                limit, window = _LIMITS[bucket]
                cutoff = now - window
                dq = _RATE_INDEX.setdefault(idx_key, collections.deque())
                while dq and dq[0] < cutoff:
                    dq.popleft()
                paused = _PAUSED_UNTIL.get(idx_key, 0.0)
                if paused > now:
                    blocked.append((idx_key, bucket, paused - now))
                elif len(dq) >= limit:
                    retry_after = max(0.0, dq[0] + window - now)
                    blocked.append((idx_key, bucket, retry_after))

            if not blocked:
                for bucket in all_buckets:
                    if bucket == "ip":
                        idx_key = ("__ip__", "ip")
                    else:
                        idx_key = (nick, bucket)
                    _RATE_INDEX.setdefault(idx_key, collections.deque()).append(now)
                return

        idx_key, bucket, retry_after = max(blocked, key=lambda x: x[2])
        if not wait:
            raise RateLimitError(
                429,
                {"local_limit": True, "user": idx_key[0], "bucket": bucket},
                retry_after=retry_after,
                user=idx_key[0],
                bucket=bucket,
            )
        time.sleep(max(0.05, retry_after))


def _make_request_with_retries(
    url: str,
    method: str,
    headers: dict[str, str],
    body_bytes: bytes | None,
    timeout: float,
    nick: str,
    buckets: list[str],
    path: str,
    wait: bool,
) -> tuple[int, dict[str, str], bytes]:
    """Выполнить запрос с проверкой лимитов и ретраями 5xx/сеть/429."""
    last_exc: Exception | None = None
    for attempt in range(_MAX_RETRIES + 1):
        _reserve_rate_limit(nick, buckets, wait=wait)
        try:
            status, resp_headers, raw_body = _one_request(
                url, method, headers, body_bytes, timeout
            )
        except NetworkError as exc:
            # Логируем после отправки (сетевая ошибка = status 0).
            with _LOCK:
                _append_log_entry(
                    {
                        "ts": time.time(),
                        "user": nick,
                        "bucket": _primary_bucket(path, method),
                        "method": method,
                        "path": path,
                        "status": 0,
                    }
                )
            last_exc = exc
            if attempt < _MAX_RETRIES:
                time.sleep(_backoff_delay(attempt))
                continue
            raise

        # Логируем фактически выполненную попытку.
        with _LOCK:
            _append_log_entry(
                {
                    "ts": time.time(),
                    "user": nick,
                    "bucket": _primary_bucket(path, method),
                    "method": method,
                    "path": path,
                    "status": status,
                }
            )

        if status == 429:
            retry_after = _parse_retry_after(resp_headers.get("retry-after"))
            delay = retry_after if retry_after is not None else _backoff_delay(attempt)
            with _LOCK:
                _ensure_log_loaded()
                for bucket in buckets or ["ip"]:
                    idx_key = ("__ip__", "ip") if bucket == "ip" else (nick, bucket)
                    _PAUSED_UNTIL[idx_key] = max(
                        _PAUSED_UNTIL.get(idx_key, 0.0),
                        time.time() + delay,
                    )
            if wait and attempt < _MAX_RETRIES:
                time.sleep(max(0.05, delay))
                continue
            return status, resp_headers, raw_body

        if 500 <= status < 600:
            last_exc = ServerError(status, raw_body.decode("utf-8", errors="replace"))
            if attempt < _MAX_RETRIES:
                time.sleep(_backoff_delay(attempt))
                continue
            raise last_exc

        return status, resp_headers, raw_body

    raise last_exc if last_exc is not None else PPLTradesError("unreachable")


# ─────────────────────────────────────────────────────────────
# Главная функция / The main function
# ─────────────────────────────────────────────────────────────

def get_private_pplt(
    version: str,
    path: str,
    params: dict[str, Any] | None = None,
    *,
    json_body: dict[str, Any] | None = None,
    method: str = "GET",
    user: int | None = None,
    key: int | None = None,
    try_other_keys: bool = False,
    wait: bool = False,
    timeout: float | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    """
    Единственная точка выхода в сеть для приватного API PPLTrades (/v1/api/...).
    Single network entry point for the PPLTrades private API (/v1/api/...).

    Args:
        version: версия API ("v1").
        path: путь без версии и без /api, например "/shop" или "/wallet".
        params: query-параметры словарём.
        json_body: тело JSON для POST (например, для /observations, /wallet/*).
                   requestId не генерируется автоматически — передаётся вызывающим.
        method: HTTP-метод (по умолчанию "GET").
        user: номер пользователя (индекс в списке пользователей).
              Если None — берётся из private_api_key.
        key: номер ключа пользователя. Если None — берётся ключ по умолчанию
             (или 0, если указан конкретный user).
        try_other_keys: при ForbiddenError попробовать другие ключи того же пользователя.
        wait: если True — спать при достижении лимита и повторять; если False —
              сразу бросать RateLimitError.
        timeout: таймаут запроса в секундах (None — из конфига).
        headers: дополнительные заголовки.
    """
    method_upper = method.upper()
    if json_body is not None and method_upper == "GET":
        raise ValueError("GET request cannot have json_body")

    body_bytes: bytes | None = None
    if json_body is not None:
        body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8")

    actual_timeout = _TIMEOUT if timeout is None else float(timeout)
    url = _build_url(version, path, params)
    buckets = _buckets_for(path, method_upper)

    user_idx, key_idx, nick, secret = _resolve_credentials(user, key)

    # Собираем список ключей для попытки.
    with _LOCK:
        _ensure_config_loaded()
        all_keys = list(_USERS[user_idx]["keys"])
    if try_other_keys:
        key_indices = [key_idx] + [i for i in range(len(all_keys)) if i != key_idx]
    else:
        key_indices = [key_idx]

    last_forbidden: ForbiddenError | None = None

    for current_key_idx in key_indices:
        current_secret = all_keys[current_key_idx]

        req_headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
            "Authorization": f"Bearer {current_secret}",
        }
        if method_upper == "POST" or body_bytes is not None:
            req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)

        status, resp_headers, raw_body = _make_request_with_retries(
            url=url,
            method=method_upper,
            headers=req_headers,
            body_bytes=body_bytes,
            timeout=actual_timeout,
            nick=nick,
            buckets=buckets,
            path=path,
            wait=wait,
        )

        try:
            body = _decode_json(raw_body)
        except ParseError:
            if 200 <= status < 300:
                raise
            body = raw_body.decode("utf-8", errors="replace")

        if 200 <= status < 300:
            return body

        if _is_cloudflare_body(body):
            raise CloudflareBlockedError(status, body)  # type: ignore[arg-type]

        if status == 429:
            retry_after = _parse_retry_after(resp_headers.get("retry-after"))
            raise RateLimitError(
                status, body, retry_after=retry_after, user=nick,
                bucket=_primary_bucket(path, method_upper),
            )

        if 500 <= status < 600:
            raise ServerError(status, body)

        if status in (400, 422):
            raise BadRequestError(status, body)
        if status == 401:
            raise UnauthorizedError(status, body)
        if status == 403:
            exc = ForbiddenError(status, body)
            if try_other_keys and current_key_idx != key_indices[-1]:
                last_forbidden = exc
                continue
            raise exc
        if status == 404:
            raise NotFoundError(status, body)
        if status == 409:
            raise ConflictError(status, body)
        if status == 415:
            raise UnsupportedMediaError(status, body)

        raise ApiError(status, body)

    if last_forbidden is not None:
        raise last_forbidden
    raise PPLTradesError("unreachable")