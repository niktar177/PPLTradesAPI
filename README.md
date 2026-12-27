# PPLTradesAPI

Тонкий Python-клиент для публичного и приватного API PPLTrades. Никаких внешних
зависимостей: только стандартная библиотека Python 3.9+.

- **Публичный API** (`/v1/...`) — через `get_pplt()`. Без авторизации.
- **Приватный API** (`/v1/api/...`) — через `get_private_pplt()`. С ключами
  пользователей, локальным учётом лимитов и журналом запросов.

---

## Установка и структура

Скачай папку `PPLTradesAPI/` и положи рядом со своим проектом:

```
my_project/
├── PPLTradesAPI/
│   ├── __init__.py
│   └── core/
│       ├── __init__.py
│       ├── pplt.py
│       └── private.py
├── private_keys.json     # создаётся автоматически при работе с приватным API
├── private_log.json      # создаётся автоматически (журнал запросов)
└── my_script.py
```

Оба модуля независимы: приватный модуль не меняет код публичного и наоборот.
Общий у них только базовый адрес сервера по умолчанию и стиль работы.

---

## Публичный API (`get_pplt`)

```python
from PPLTradesAPI import get_pplt

data = get_pplt("v1", "/prices")
print(data["items"]["stone"])
```

Сигнатура:

```python
get_pplt(version, path, params=None, *, method="GET", headers=None, timeout=None)
```

- `version` — `"v1"` (первый позиционный аргумент).
- `path` — путь без версии: `"/prices"`, `"/players/0x02"`.
- `params` — query-параметры словарём. URL-кодируются автоматически, `None`
  пропускаются.
- Возвращает распарсенный JSON (`dict`/`list`/`None`).
- При ошибке бросает исключение (см. раздел «Ошибки»).

`path`-параметры (например, ник) кодирует вызывающий код:

```python
from urllib.parse import quote
profile = get_pplt("v1", f"/players/{quote('0x02', safe='')}")
```

Настройки публичного модуля:

```python
from PPLTradesAPI import (
    set_base,
    set_user_agent,
    set_timeout,
    set_retries,
    set_backoff,
)

set_base("https://ppltrades.pages.dev")
set_user_agent("PPLTradesAPI/0.1")
set_timeout(30.0)
set_retries(2)
set_backoff(0.5)
```

---

## Приватный API (`get_private_pplt`)

### 1. Пользователи и ключи

Библиотека хранит список пользователей (по нику) и их API-ключей в локальном
файле `private_keys.json`. Номера пользователей и ключей — это их порядковые
индексы в этом списке.

```python
from PPLTradesAPI import (
    add_user,
    add_key,
    remove_user,
    remove_key,
    users,
    set_private_key,
    private_api_key,
)

add_user("MrGrand434")                  # добавить пользователя (ник)
add_key("MrGrand434", "secret_hex_1")   # добавить ключ (позиция 0)
add_key("MrGrand434", "secret_hex_2")   # добавить ещё один ключ (позиция 1)

print(users())                          # {'MrGrand434': 2}

set_private_key(0, 1)                   # ключ по умолчанию: пользователь 0, ключ 1
print(private_api_key)                  # (0, 1)
```

Функции управления:

| Функция | Что делает |
|---|---|
| `add_user(nick)` | Добавить пользователя. Ошибка `UserExistsError`, если ник уже есть. |
| `add_key(nick, secret)` | Добавить ключ пользователю. |
| `remove_user(nick)` | Удалить пользователя. `DefaultUserInUseError`, если выбран по умолчанию. |
| `remove_key(nick, key_idx)` | Удалить ключ по номеру. `DefaultKeyInUseError`, если выбран по умолчанию. |
| `users()` | Вернуть `{ник: количество_ключей}`. Секреты не отдаются. |
| `set_private_key(user, key)` | Сменить ключ по умолчанию (кортеж `private_api_key`). |

> **Важно при удалении:** удаление пользователя или ключа сдвигает нумерацию
> всех, кто шёл после него. Если удаляемый элемент выбран по умолчанию —
> операция не выполняется и бросается соответствующая ошибка. Сначала
> переключи `set_private_key()`.

### 2. Хранение и файлы

- `private_keys.json` — конфиг: список пользователей, ключи, выбранный по
  умолчанию ключ. Перезаписывается атомарно и **только при изменении конфига**
  (`add_*`, `remove_*`, `set_private_key`).
- `private_log.json` — JSON-массив записей о фактически отправленных приватных
  запросах. Используется для локального учёта лимитов и как аудит-лог.

Пути можно менять:

```python
from PPLTradesAPI import set_storage_path, set_log_path

set_storage_path("/path/to/private_keys.json")
set_log_path("/path/to/private_log.json")
```

> **Безопасность:** секреты в `private_keys.json` хранятся в открытом виде
> (без внешних зависимостей шифровать нечем). Ограничь права на файл
> (`chmod 600 private_keys.json`) и не коммить его в репозиторий.

### 3. Вызов `get_private_pplt`

```python
from PPLTradesAPI import get_private_pplt

# GET /v1/api/shop ключом по умолчанию
shop = get_private_pplt("v1", "/shop")

# Конкретный пользователь и ключ
shop = get_private_pplt("v1", "/shop", user=0, key=1)

# Только пользователь (key по умолчанию станет 0 для этого пользователя)
shop = get_private_pplt("v1", "/shop", user=1)

# GET /v1/api/shop/events
events = get_private_pplt(
    "v1",
    "/shop/events",
    {"after": 0, "limit": 50, "unread": True},
)

# POST /v1/api/observations
obs = get_private_pplt(
    "v1",
    "/observations",
    method="POST",
    json_body={
        "modVersion": "collector-1",
        "server": "mc.pepeland.net",
        "reports": [
            {
                "observationId": "8cba7a700a1743ec92e3f7de8b247334",
                "age": 3,
                "dimension": "minecraft:overworld",
                "x": 10, "y": 64, "z": -5,
                "item": "redstone", "count": 1280, "maxStack": 64,
                "distinctItems": 1,
                "signs": [["Редстоун", "2 ст - 1 алм", "", "MrGrand434"]],
            }
        ],
    },
    user=0,
    key=0,
)

# POST /v1/api/wallet/withdrawals — requestId передаёт вызывающий!
import uuid
withdraw = get_private_pplt(
    "v1",
    "/wallet/withdrawals",
    method="POST",
    json_body={
        "requestId": uuid.uuid4().hex,
        "diamonds": 2,
    },
)
```

Сигнатура:

```python
get_private_pplt(
    version,
    path,
    params=None,
    *,
    json_body=None,
    method="GET",
    user=None,
    key=None,
    try_other_keys=False,
    wait=False,
    timeout=None,
    headers=None,
)
```

- `path` — путь **без** версии и **без** `/api`: `"/shop"`, `"/shop/events"`,
  `"/wallet"`, `"/observations"`. Префикс `/{version}/api` подставляется сам.
- `params` — query-параметры (dict), `None` пропускаются.
- `json_body` — тело JSON для POST. Для `GET` передача `json_body` запрещена
  (`ValueError`).
- `method` — `"GET"` или `"POST"`.
- `user` / `key` — индексы пользователя и ключа. Если оба `None` — берутся из
  `private_api_key`. Если указан только `user`, ключ берётся `0`.
- `try_other_keys` — при `403 Forbidden` попробовать остальные ключи этого же
  пользователя. По умолчанию `False`.
- `wait` — что делать при достижении лимита: `False` (по умолчанию) — сразу
  бросить `RateLimitError`; `True` — спать до освобождения слота и повторить.
- `timeout` — таймаут запроса; `None` — значение из конфига.
- `headers` — дополнительные HTTP-заголовки.

Заголовок `Authorization: Bearer <секрет>` добавляется автоматически и только
для приватных запросов. В URL, query, лог и тексты ошибок секрет не попадает.

> **`requestId` для кошелька.** Библиотека не генерирует `requestId` сама.
> Для `POST /wallet/deposit-notices` и `POST /wallet/withdrawals` передавай
> `requestId` в `json_body` (32 строчных hex-символа, например
> `uuid.uuid4().hex`). При внутренних ретраях отправляется ровно то же тело,
> что ты передал.

### 4. Локальные лимиты и журнал

Лимиты считаются **на пользователя (ник)**, а не на отдельный ключ: если у
игрока два ключа, квота у них общая. Дополнительно есть общий IP-бакет на
процесс.

Встроенные лимиты (соответствуют документации сервера):

| Бакет | Лимит | Окно | Что попадает |
|---|---|---|---|
| `shop` | 60 | 60 сек | `/shop`, `/shop/events`, `/shop/events/ack`, `/shop/barrels/remove` |
| `wallet` | 30 | 60 сек | `/wallet`, `/wallet/deposit-notices`, `/wallet/withdrawals` |
| `wallet_deposit` | 10 | 60 сек | `POST /wallet/deposit-notices` |
| `wallet_withdraw` | 10 | 60 сек | `POST /wallet/withdrawals` |
| `observations` | 300 | 3600 сек | `/observation-window`, `/observations` |
| `ip` | 120 | 60 сек | любой приватный запрос (общий на процесс) |

Как это работает:

1. Перед запросом проверяются нужные бакеты для ника и IP-бакет.
2. Если лимит исчерпан (или для бакета стоит пауза после серверного `429`):
   - `wait=False` → сразу `RateLimitError` (с полями `user`, `bucket`,
     `retry_after`);
   - `wait=True` → ожидание и повтор.
3. После отправки запроса в `private_log.json` добавляется запись:
   `{"ts": ..., "user": "...", "bucket": "...", "method": "...", "path": "...", "status": 200}`.
   При сетевой ошибке пишется `status: 0`.
4. При ответе сервера `429` на бакет ставится локальная пауза в памяти (с
   учётом `Retry-After`, если он есть). В файл пауза не пишется.

Работа с журналом:

```python
from PPLTradesAPI import log_count, auto_clean, clear_log

print(log_count())       # сколько записей в private_log.json
auto_clean()             # удалить записи старше 24 часов (86400 сек)
auto_clean(3600)         # удалить старше часа
clear_log()              # очистить журнал полностью
clear_log(1797800000.0)  # удалить всё, что старше указанного Unix-времени
```

### 5. Параллельная работа с несколькими пользователями

Модуль синхронный, но счётчики лимитов раздельные по никам, а доступ к
индексу/файлу защищён `threading.RLock`. Поэтому можно запускать потоки на
разных пользователей: упёршийся в лимит пользователь не блокирует остальных.

Ограничение: если **два разных процесса Python** ходят с одним и тем же ником,
их локальные счётчики разойдутся. В этом случае сервер пришлёт `429`, модуль
поставит паузу и вернёт `RateLimitError`.

---

## Ошибки

Все исключения наследуют `PPLTradesError`.

| Исключение | Когда |
|---|---|
| `NetworkError` | Таймаут, обрыв, DNS, TLS, сбой протокола |
| `CloudflareBlockedError` | 403 с флагом `cloudflare_error` (не ретраится) |
| `ParseError` | 2xx, но тело не JSON или слишком большое |
| `BadRequestError` | 400 / 422 — неверные параметры |
| `UnauthorizedError` | 401 — ключ недействителен / нужна авторизация |
| `ForbiddenError` | 403 (не Cloudflare) — у ключа нет нужного права |
| `NotFoundError` | 404 — путь или функция недоступны |
| `ConflictError` | 409 — конфликт состояния |
| `UnsupportedMediaError` | 415 — нужен JSON |
| `RateLimitError` | 429 — серверный или локальный лимит; есть `.retry_after`, `.user`, `.bucket` |
| `ServerError` | 5xx после всех повторов |
| `ApiError` | любой другой не-2xx |
| `StorageError` | Ошибка чтения/записи `private_keys.json` или `private_log.json` |
| `UserNotFoundError` | Пользователь с таким ником/номером не найден |
| `UserExistsError` | Пользователь с таким ником уже существует |
| `KeyNotFoundError` | Ключ не найден |
| `KeyIndexError` | Неверный номер ключа |
| `NoKeysError` | У пользователя нет ключей |
| `DefaultUserInUseError` | Попытка удалить пользователя, выбранного по умолчанию |
| `DefaultKeyInUseError` | Попытка удалить ключ, выбранный по умолчанию |

Пример обработки:

```python
from PPLTradesAPI import (
    get_private_pplt,
    CloudflareBlockedError,
    ForbiddenError,
    RateLimitError,
    DefaultKeyInUseError,
    ApiError,
)

try:
    data = get_private_pplt("v1", "/wallet")
except ForbiddenError:
    print("у этого ключа нет права wallet:read")
except RateLimitError as e:
    print("лимит:", e.bucket, "для", e.user, "ждать:", e.retry_after)
except CloudflareBlockedError as e:
    print("Cloudflare:", e.detail)
except ApiError as e:
    print("API вернул ошибку:", e.status)
```

Права ключей библиотека локально не проверяет: если у ключа нет нужного scope,
сервер вернёт `403`, и полетит `ForbiddenError`. Если у пользователя несколько
ключей с разными правами — переключи ключ вручную (`key=...`) или передай
`try_other_keys=True`.

---

## Ретраи

- `5xx`, сетевые ошибки и `429` повторяются с экспоненциальным backoff.
- `4xx` (кроме `429`) и Cloudflare-блок не повторяются.
- `Retry-After` уважается.
- Для `POST`-запросов при ретраях отправляется то же самое тело; для кошелька
  это значит, что `requestId` должен быть одинаковым (его передаёт вызывающий).
- `set_retries(0)` отключает повторы.

---

## Важные заметки

- **User-Agent обязателен.** Дефолтный `Python-urllib` режется Cloudflare
  (error 1010). Клиент всегда ставит явный UA.
- **Только свои маршруты.** Приватный модуль ходит на `/{version}/api/...`,
  публичный — на `/{version}/...`. Ключи не отправляются на публичные
  маршруты.
- **Секреты не логируются.** В `private_log.json` нет ни секретов, ни номеров
  ключей — только ник, бакет, метод, путь и статус.
- **Счётчики лимитов после перезапуска** восстанавливаются из
  `private_log.json` (метки старше максимального окна отбрасываются).
  Локальные паузы после серверного `429` живут только в памяти.
- **Ноль зависимостей.** Только stdlib.

---

## Минимальный пример (приватный API)

```python
from PPLTradesAPI import (
    add_user,
    add_key,
    set_private_key,
    get_private_pplt,
    auto_clean,
)

add_user("MrGrand434")
add_key("MrGrand434", "secret_hex_1")
set_private_key(0, 0)

shop = get_private_pplt("v1", "/shop")
print("бочек:", len(shop.get("barrels", [])))

auto_clean()  # подчистить журнал старше суток
```