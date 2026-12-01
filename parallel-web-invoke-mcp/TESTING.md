# Тестирование parallel_web_invoke — пошаговый гайд

Три этапа: от изолированной проверки кода до полной интеграции с LM Studio.
Идём по порядку — следующий этап не имеет смысла если предыдущий упал.

---

## Установка (один раз)

```powershell
cd <INSTALL_DIR>
# Скопировать сюда папку parallel-web-invoke-mcp из пакета v9.

cd parallel-web-invoke-mcp
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

Проверка что зависимости встали:

```powershell
.\.venv\Scripts\python.exe -c "import httpx, primp, trafilatura, ddgs, pypdfium2, docx, openpyxl; print('OK')"
```

---

## Этап 1 — smoke-тест (без сети, без LM Studio)

Чисто логика тула. Должен пройти за 1-2 секунды.

```powershell
cd <INSTALL_DIR>\parallel-web-invoke-mcp
.\.venv\Scripts\python.exe smoke_test.py
```

Что проверяется:
- формула токенов на типичных строках
- truncate at gills (обрезка середины)
- кэш read/write/TTL
- DDG-фильтры (ad-redirects, low-value хосты)
- DDG-redirect resolver
- детект content-type (PDF/HTML/JSON/text)
- валидация входа `do_fetch` (массив, лимиты, типы)
- **компоненты каскадного сжатия** (новое в v0.3):
  - `_heal_json` — починка обрывов скобок и trailing commas
  - `CompressorState` — управление уровнями агрессии и патчами
  - `_classify_schema_error` — классификация ошибок схемы
  - `truncate_at_gills_30_30` — Фаза 2 обрезки
  - `apply_batch_compression` — применение verdict компрессора
  - `phase_2_truncate_items` — итеративная обрезка
  - `phase_3_delete_items` — удаление целиком

Должно вывести `PASS: 38+  FAIL: 0` в конце. Если хоть один FAIL — дальше не идём, чинить.

---

## Этап 2 — CLI с реальной сетью (без LM Studio саммари)

Полный pipeline: реальный HTTP, реальный DDG, парсеры. LM Studio пока **не нужна**
— если она выключена, тул запишет всё в кэш с пометкой `summary unavailable`,
ничего не сломается.

### 2.1 Одиночный URL

```powershell
.\.venv\Scripts\python.exe test_cli.py --url https://ru.wikipedia.org/wiki/GeForce_RTX_50
```

Что смотреть в выводе:
- логи в stderr: `parallel_web_invoke v0.1 starting`, потом `url: https://...`
- блок `# fetch 1` с `**result: ok**`, `**source: ...**`, `**parser: trafilatura**`, `**kind: html**`
- путь к cache-файлу — этот файл реально должен лежать в `%TEMP%\parallel_web_invoke_cache\`
- сам контент страницы внизу блока

### 2.2 Одиночный search

```powershell
.\.venv\Scripts\python.exe test_cli.py --search "RTX 5090 review 2026"
```

Что смотреть:
- `search 1` блок с `urls fetched: N` (обычно 5-10)
- следом 5-10 блоков `fetch 2 ... 11` с разными URL и результатами
- некоторые могут быть `result: fail` — это нормально (paywall, рекапча, 403)
- параллельность видна по логам: все «url: ...» строки появляются почти одновременно,
  потом ответы возвращаются вразнобой

### 2.3 Несколько items сразу (проверка лимита 5)

```powershell
.\.venv\Scripts\python.exe test_cli.py --json test_inputs\03_parallel_urls.json
```

Должно занять примерно столько же времени сколько один URL (параллельность работает).

### 2.4 Все готовые тесткейсы

```powershell
.\.venv\Scripts\python.exe test_cli.py --json test_inputs\01_basic_wiki.json
.\.venv\Scripts\python.exe test_cli.py --json test_inputs\02_basic_search.json
.\.venv\Scripts\python.exe test_cli.py --json test_inputs\03_parallel_urls.json
.\.venv\Scripts\python.exe test_cli.py --json test_inputs\04_search_plus_url.json
.\.venv\Scripts\python.exe test_cli.py --json test_inputs\06_error_handling.json
```

Тесткейс 05 (большие страницы) — для следующего этапа, чтоб посмотреть саммари.

### 2.5 Проверка дедупликации

Запусти один и тот же запрос два раза подряд:

```powershell
.\.venv\Scripts\python.exe test_cli.py --url https://ru.wikipedia.org/wiki/Python
.\.venv\Scripts\python.exe test_cli.py --url https://ru.wikipedia.org/wiki/Python
```

Второй раз должен быть **мгновенным** (доли секунды на сам fetch). В логах
увидишь `cache HIT for https://... (age N sec)`.

### 2.6 Сохранение полного вывода в файл

```powershell
.\.venv\Scripts\python.exe test_cli.py --json test_inputs\03_parallel_urls.json --save-output out.md --quiet
```

`--quiet` чтоб не печатать в консоль (там длинные простыни). Откроешь `out.md`
любым редактором — увидишь финальный markdown который пошёл бы в Roo.

### Опции test_cli.py

```
--url URL              Добавить URL-item (можно повторять)
--search QUERY         Добавить search-item (можно повторять)
--json FILE            Загрузить items из JSON
--context "..."        Контекст для саммари (если активируется)
--quiet                Не печатать контент, только статистику в stderr
--save-output FILE     Сохранить полный результат в файл
--no-sounds            Выключить beep даже на Windows
```

---

## Этап 3 — с LM Studio (саммари заработает)

LM Studio с 0.3.17 умеет быть MCP-хостом — то есть подключать MCP-сервера
напрямую к чату с моделью, без Roo. Это **идеально** для отладки нашего тула:
ты видишь как именно модель его дёргает, что присылает, что получает обратно.

### 3.1 Подключение MCP к LM Studio

В LM Studio:
1. Открой панель **Program** (иконка `>_` справа).
2. Кликни **Install > Edit mcp.json**.
3. Откроется файл `mcp.json`. Добавь блок `parallel_web_invoke` в `mcpServers`:

```json
{
  "mcpServers": {
    "parallel_web_invoke": {
      "command": "<INSTALL_DIR>\\parallel-web-invoke-mcp\\.venv\\Scripts\\python.exe",
      "args": [
        "<INSTALL_DIR>\\parallel-web-invoke-mcp\\parallel_web_invoke_tool.py"
      ]
    }
  }
}
```

Сохрани. LM Studio должна подхватить — внизу панели появится `parallel_web_invoke`
в списке доступных серверов с зелёной точкой (запущен) или красной (упал — смотри логи).

### 3.2 Запуск с правильной моделью

В LM Studio:
1. Загрузи Qwen 3.6 27B Q4_K_XL (или какую обычно используешь для research).
2. Убедись что в Server Settings включён сервер на `localhost:1234`.
3. Открой новый чат.
4. **В нижней панели чата** включи `parallel_web_invoke` — у тебя должна
   появиться иконка-переключатель показывающая что MCP-сервер подключён к этому чату.

### 3.3 Простой тест в чате LM Studio

Напиши в чат:

```
Use the fetch tool from parallel_web_invoke to read https://ru.wikipedia.org/wiki/Python.
Pass context "looking for: Python history and key versions".
After you get the result, give me a one-paragraph summary of what's on that page.
```

Что должно произойти:
1. Модель решает вызвать tool `fetch`.
2. LM Studio показывает **tool call confirmation dialog** — там увидишь аргументы
   (массив items, context). Можно посмотреть/подправить.
3. Жмёшь **Run** — тул отрабатывает, возвращает markdown.
4. На винде во время фетча — без бипов (страница не большая, саммари не запустится).
5. Модель видит результат и пишет финальный ответ.

### 3.4 Провокация каскада сжатия

В чат:

```
Fetch https://en.wikipedia.org/wiki/Russia using parallel_web_invoke.
Pass context "looking for: population, GDP, area".
Then tell me the population and area.
```

Тут страница большая (~50K токенов). Что должно произойти:
- видишь **beep на старте** (600 Гц) — старт Фазы 1 каскада
- в логах MCP-сервера в LM Studio: `total N > threshold 30000 — starting cascade compression`, далее `--- Phase 1: batch compression ---`
- `compressor attempt 1/5 (aggression=1, patches=0)` — первая попытка
- если первая попытка прошла: `compressor succeeded on attempt 1: 1 items, ~N output tokens`
- если упала: следующие попытки с `aggression=2, patches=1...`
- если все 5 не уложились: лог `--- Phase 1.5: per-item compression ---`, потом `--- Phase 2 ---`, потом `--- Phase 3 ---`
- beep на завершение (1000 Гц) — каскад финишировал
- в итоговом блоке `# fetch 1` будут пометки `**compressor_status: ok**` или `**compressor_status: dropped**` etc., плюс сверху `# pre` блок с `compressor_notes`
- модель отвечает по сжатому результату

Проще — большой PDF:

```
Fetch this NVIDIA annual report PDF using parallel_web_invoke:
https://s201.q4cdn.com/141608511/files/doc_financials/2025/q4/177440d5-3b32-4185-8cc8-95500a9dc783.pdf

Pass context "looking for: revenue, segments, R&D spend".
Then tell me the total revenue and R&D expenses.
```

Этот PDF ~150 страниц, после парсинга ≈ 100K токенов. Каскад
запустится точно. Время — 5-15 минут на компрессию через LM Studio
(сильно зависит от скорости модели на твоей GPU).

### 3.5 Провокация параллельности

```
I need data from three Wikipedia pages at once. Use parallel_web_invoke with
ONE call containing three items:
- https://en.wikipedia.org/wiki/RTX_5090 (if exists)
- https://en.wikipedia.org/wiki/Ryzen
- https://en.wikipedia.org/wiki/Python_(programming_language)
Context: "tech overview".
After getting results, tell me which page was the biggest in tokens.
```

Что смотреть:
- ONE tool call с массивом из 3 items, не три отдельных вызова
- параллельная загрузка (все три fetch'а стартуют одновременно, видно в логах)
- три блока `fetch N` в результате
- никаких саммари (страницы средние)

### 3.6 Подсмотреть что вообще происходит

В LM Studio логи MCP-сервера видны в **Program** > клик на `parallel_web_invoke`
> **Server Logs**. Там можно отслеживать:
- старт сервера и его настройки (cache dir, threshold, etc)
- каждый вызов `fetch`
- DDG-результаты и их фильтрацию
- HTTP-запросы (cache hit / miss)
- вызовы LM Studio для саммари
- ошибки если есть

---

## Этап 4 — интеграция в Roo

После того как этапы 1-3 прошли успешно — добавляешь блок в Roo
`mcp_settings.json` (тот же что и в LM Studio mcp.json, формат тот же):

```json
"parallel_web_invoke": {
  "command": "<INSTALL_DIR>\\parallel-web-invoke-mcp\\.venv\\Scripts\\python.exe",
  "args": ["<INSTALL_DIR>\\parallel-web-invoke-mcp\\parallel_web_invoke_tool.py"],
  "alwaysAllow": ["fetch"],
  "disabled": false
}
```

**Критически важно — поставить Network Timeout через UI Roo:**

Дефолтный таймаут Roo для MCP-вызовов = 60 секунд. Каскад на жирном
файле может работать 5-15 минут. Поле `timeout` в JSON Roo **не читает**.

1. Панель MCP в Roo
2. Найди блок `parallel_web_invoke`
3. Внизу — выпадающий список **«Network Timeout»**
4. Поставь **3600 sec / 60 min**
5. Перезапусти сервер кнопкой Restart

Без этого получишь `MCP error -32001: Request timed out` при первой
большой компрессии.

Меняешь `custom_modes.yaml` на v9-версию, Reload Window.

Запускаешь 🔥 Research Orchestrator — search-subagent теперь использует
`parallel_web_invoke`.

---

## Troubleshooting

### `ImportError: cannot import name X`

В venv не доустановилось. Перевыполни `pip install -r requirements.txt`.

### LM Studio не видит `parallel_web_invoke` (нет в Program tab)

Проверь:
- путь в `mcp.json` указывает на `.venv\Scripts\python.exe`, не на системный
  питон
- JSON валидный (запятые, кавычки)
- LM Studio перезапущен после правки `mcp.json` (или сохранил при открытом окне —
  должен подхватить)

### Сервер падает при запуске

Открой LM Studio Server Logs для `parallel_web_invoke` — будет stacktrace.
Если непонятно — запусти руками:

```powershell
.\.venv\Scripts\python.exe parallel_web_invoke_tool.py
```

(Сервер встанет ждать stdio-вход — это нормально, Ctrl+C чтобы выйти. Сам факт
что startup-логи прошли — уже хорошо.)

### Все fetch'и падают на `primp GET failed`

primp на Windows иногда требует MS Visual C++ Redistributable. Поставь
последний с сайта Microsoft.

### Что значат разные сообщения об ошибках fetch

Тул классифицирует HTTP/сетевые ошибки в человекочитаемый формат:

| Сообщение | Что означает | Что делать модели |
|---|---|---|
| `site did not respond within 15s (timeout)` | Сайт не ответил вовремя | Попробовать другой источник |
| `site refused connection` | Сервер не принимает соединения | Источник недоступен, искать ещё |
| `DNS lookup failed` | Домен не существует или DNS проблема | URL неверный, проверить |
| `SSL/TLS handshake failed` | Проблема с сертификатом | Скорее всего обход недоступен |
| `too many redirects` | Сайт залип в цикле редиректов | Источник сломан |
| `site reset the connection` | Сайт блокирует user-agent | Бот-защита, искать другой |
| `HTTP 403: Forbidden` | Бот-детекция или гео-блок | Очень частый кейс — искать другой |
| `HTTP 404: Not Found` | Страницы не существует | URL устарел |
| `HTTP 429: Too Many Requests` | Rate limit | Подождать или другой сайт |
| `site returned content but parsed to empty` | JS-rendered страница или paywall | Контент за JS/paywall — другой источник |

Каждая ошибка снабжена пометкой `this is the SITE's fault, not yours —
try a different source`, чтобы модель не уходила в спирали анализа.

### Саммари не запускается даже на больших страницах

- проверь что LM Studio API доступен: `curl http://localhost:1234/v1/models`
  должен вернуть JSON с моделями
- если ничего не возвращает — в LM Studio Server tab нажми **Start Server**
- может быть `Max Concurrent Predictions: 0` — поставь в `1`

### Beep задолбал

В `mcp.json` добавь env:

```json
"parallel_web_invoke": {
  "command": "...",
  "args": [...],
  "env": {
    "PARALLEL_WEB_INVOKE_SOUNDS": "0"
  }
}
```

И рестарт LM Studio. То же самое работает в Roo `mcp_settings.json`.
