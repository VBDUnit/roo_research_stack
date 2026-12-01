# merge-mcp

Минимальный MCP-сервер с одним инструментом `merge_files` — алгоритмически
склеивает несколько текстовых файлов в один. **Без участия LLM.**

Часть Roo Research Stack v16. Используется `research-report-manager`'ом
для сборки финального отчёта из частей.

---

## Что делает

```json
{
  "name": "merge_files",
  "arguments": {
    "files": [
      "research-tmp/topic/final-parts/part-01-materials.md",
      "research-tmp/topic/final-parts/part-02-integration.md",
      "research-tmp/topic/final-parts/part-03-market.md"
    ],
    "output_path": "research-topic.md",
    "separator": "\n\n---\n\n"
  }
}
```

Алгоритм:
1. Читает каждый файл по порядку (как указан в `files`)
2. Склеивает через `separator` (по умолчанию: пустая строка + `---` +
   пустая строка)
3. Записывает в `output_path`

Возвращает JSON с результатом: `ok`, `output_path`, `files_merged`,
`files_skipped`, `total_size_bytes`, `warnings`, `notes`.

---

## Авто-коррекции

Модель может налажать — тул сам разрулит и сообщит в `notes`/`warnings`:

| Проблема | Что делает | Сообщает |
|---|---|---|
| Нет `output_path` (пусто или null) | Генерит из имени первого файла | Warning + note |
| Запрещённые Windows-символы в имени (`< > : " \| ? *`) | Заменяет на `_` | Warning |
| Нет расширения `.md`/`.txt` у output | Добавляет `.md` | Warning |
| Один из файлов не существует | **Пропускает** (не фейлит всю операцию) | Warning + запись в `files_skipped` |
| Все файлы отсутствуют | `ok: false` с понятной ошибкой | error |
| Родительская директория не существует | Создаёт автоматически | - |
| Файл в UTF-8 с битыми байтами | Декодит с заменой | Warning |
| Не-строковая запись в `files` | Пропускает | Warning |

---

## Установка

```powershell
cd <INSTALL_DIR>\merge-mcp
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

В `mcp_settings.json` для Roo:

```json
"merge_files": {
  "command": "<INSTALL_DIR>\\merge-mcp\\.venv\\Scripts\\python.exe",
  "args": ["<INSTALL_DIR>\\merge-mcp\\merge_files_tool.py"],
  "alwaysAllow": ["merge_files"],
  "disabled": false
}
```

---

## Тестирование

```powershell
.\.venv\Scripts\python.exe smoke_test.py
```

Должно показать `PASS: 42    FAIL: 0`.

---

## Версия

0.1 — первая реализация. 1 tool, авто-коррекции, smoke-тесты.
