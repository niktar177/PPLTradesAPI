# PPLTradesAPI

Тонкий Python-клиент для публичного API PPLTrades. Одна функция выхода в сеть —
`get_pplt()` — и немного настроек. Никаких внешних зависимостей: только
стандартная библиотека Python 3.9+.

> Только **публичные** маршруты (`/v1/...`). Авторизации, cookie и приватных
> эндпоинтов здесь нет.

---

## Установка

Скачай папку `PPLTradesAPI/` и положи рядом со своим проектом (или установи
как пакет — структура уже готова).

```
my_project/
├── PPLTradesAPI/
│   ├── __init__.py
│   └── core/
│       ├── __init__.py
│       └── pplt.py
└── my_script.py
```

---

## Быстрый старт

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
- `params` — query-параметры словарём. URL-кодируются автоматически.
- Возвращает распарсенный JSON (`dict`/`list`/`None`).
- При ошибке бросает исключение (см. ниже).

---

## Смена сервера

```python
from PPLTradesAPI import set_base

set_base("https://my-server.example.com")
```

Трейлинг-слэш убирается сам. По умолчанию — `https://ppltrades.pages.dev`.

---

## Настройки

```python
from PPLTradesAPI import (
    set_user_agent,
    set_timeout,
    set_retries,
    set_backoff,
)

set_user_agent("MyApp/1.0")   # по умолчанию "PPLTradesAPI/0.1"
set_timeout(30.0)             # таймаут одного запроса, сек
set_retries(2)                # 0 = без повторов; 1 + N попыток
set_backoff(0.5)              # база экспоненциальной паузы, сек
```

---

## Примеры запросов

```python
from PPLTradesAPI import get_pplt
from urllib.parse import quote

# Цены всех товаров
prices = get_pplt("v1", "/prices")

# История одного товара
history = get_pplt("v1", "/history", {"key": "stone", "range": "week"})

# Лоты одного товара
listings = get_pplt("v1", "/listings", {"key": "stone", "limit": 20})

# Журнал изменений рынка (курсор — в ответе)
changes = get_pplt("v1", "/market/changes", {"after": 0, "limit": 200})

# Каталог игроков
players = get_pplt("v1", "/players")

# Профиль игрока — ник кодируем сами
profile = get_pplt("v1", f"/players/{quote('0x02', safe='')}")

# Аналитика, сводка, статистика
analysis = get_pplt("v1", "/analysis", {"key": "stone"})
overview = get_pplt("v1", "/overview")
stats    = get_pplt("v1", "/stats")
```

> `path`-параметры (например, ник) кодирует **вызывающий код**. `params`
> кодируются автоматически — это важно для ключей вида
> `enchanted_book@protection=4`.

---

## Обработка ошибок

Все исключения наследуют `PPLTradesError`:

| Исключение | Когда |
|---|---|
| `NetworkError` | Таймаут, обрыв, DNS, TLS, сбой протокола |
| `CloudflareBlockedError` | 403 с флагом `cloudflare_error` (не ретраится) |
| `ParseError` | 2xx, но тело не JSON или слишком большое |
| `BadRequestError` | 400 / 422 — неверные параметры |
| `UnauthorizedError` | 401 |
| `ForbiddenError` | 403 (не Cloudflare) |
| `NotFoundError` | 404 (для `/players` — легитимный ответ) |
| `ConflictError` | 409 |
| `UnsupportedMediaError` | 415 |
| `RateLimitError` | 429 после всех повторов; есть `.retry_after` |
| `ServerError` | 5xx после всех повторов |
| `ApiError` | любой другой не-2xx |

Пример:

```python
from PPLTradesAPI import (
    get_pplt,
    CloudflareBlockedError,
    NotFoundError,
    RateLimitError,
    ApiError,
)

try:
    data = get_pplt("v1", "/players/0x02")
except CloudflareBlockedError as e:
    print("Cloudflare:", e.detail)
except NotFoundError:
    print("нет такого игрока или профили выключены")
except RateLimitError as e:
    print("слишком часто, ждать:", e.retry_after)
except ApiError as e:
    print("API вернул ошибку:", e.status)
```

---

## Что важно знать

- **User-Agent обязателен.** Дефолтный `Python-urllib` режется Cloudflare
  (error 1010). Клиент всегда ставит явный UA. Если сервер начнёт резать
  конкретное значение — поменяй через `set_user_agent()`.
- **Ретраи встроены.** 5xx, 429 и сетевые ошибки повторяются с экспоненциальным
  backoff; 4xx (кроме 429) и Cloudflare-блок — не повторяются. `Retry-After`
  уважается.
- **Cloudflare vs API.** 403 от Cloudflare (`cloudflare_error: true`) и 403 от
  API — разные исключения. Это разные вещи.
- **Только публичный API.** Никаких `Authorization`, cookie и `/v1/api/...`.
- **Ноль зависимостей.** Только stdlib.

---

## Минимальный пример

```python
from PPLTradesAPI import get_pplt

data = get_pplt("v1", "/prices")
for item, price in data["items"].items():
    print(f"{item}: {price}")
```

Всё. Для сырых запросов к публичному API этого достаточно.