# Баг: падение parallel_web_invoke из-под Roo (несовместимость MCP SDK 2.x)

Дата: 2026-09-11 · Статус: **исправлено и подтверждено в бою**

## Симптом

Тул `parallel_web_invoke` постоянно падал при запуске из Roo. В
[`parallel_web_invoke_debug.log`](parallel_web_invoke_debug.log) было только 7 раз
повторяющийся баннер старта:

```
[2026-09-11 02:19:00] MCP server starting (parallel_web_invoke v13)
[2026-09-11 02:20:23] MCP server starting (parallel_web_invoke v13)
... (ещё 5 раз)
```

Ни одного traceback'а, ни одной записи после баннера. Тул в системном промпте модели
не появлялся вовсе — только рестарты.

## Корневая причина

**Несовместимость версий MCP SDK.** В `.venv` был установлен `mcp==2.2.0`, а код
был написан под старый API (1.x), где тулы регистрировались декораторами:

```python
@server.list_tools()
async def list_tools(): ...

@server.call_tool()
async def call_tool(name, arguments): ...
```

В MCP SDK 2.x эти методы **удалены**. Поэтому процесс умирал прямо на этапе импорта
модуля (на строке с `@server.list_tools()`), ещё до старта stdio-сервера. Запущенный
напрямую, скрипт выдавал:

```
File "parallel_web_invoke_tool.py", line 2436, in <module>
    @server.list_tools()
AttributeError: 'Server' object has no attribute 'list_tools'
```

### Почему в логе не было traceback'а

Падение происходило на этапе импорта — до того как `main()` успевал что-то писать.
Traceback уходил в **stderr**, а Roo, судя по комментарию в коде (строки 94–98),
не показывает stderr от MCP-серверов («Output / Logs» панель иногда показывает 0
записей). Поэтому в debug-логе остались только баннеры старта, которые пишутся через
`dlog()` ещё до декораторов.

## Как исправлено

В [`parallel_web_invoke_tool.py`](parallel_web_invoke_tool.py):

1. **Расширен импорт типов** — добавлены `CallToolResult`, `ListToolsResult`,
   `PaginatedRequestParams`, `CallToolRequestParams`.

2. **Декораторы заменены на новый API 2.x.** Хендлеры теперь имеют сигнатуру
   `(ctx, params)` и возвращают типизированные результаты:

   ```python
   async def _on_list_tools(ctx, params) -> ListToolsResult:
       return ListToolsResult(tools=[Tool(name="fetch", ...)])

   async def _on_call_tool(ctx, params: CallToolRequestParams) -> CallToolResult:
       name = params.name
       arguments = params.arguments or {}
       result_md = await do_fetch(arguments.get("items", []), context)
       return CallToolResult(content=[TextContent(type="text", text=result_md)])
   ```

3. **Явная регистрация хендлеров** (вместо декораторов):

   ```python
   server.add_request_handler("tools/list", PaginatedRequestParams, _on_list_tools)
   server.add_request_handler("tools/call", CallToolRequestParams, _on_call_tool)
   ```

4. В `call_tool` имя и аргументы теперь берутся из `params.name` / `params.arguments`,
   ошибки помечаются `is_error=True`.

В [`requirements.txt`](requirements.txt): поднята версия `mcp>=1.2.0` → **`mcp>=2.0.0`**,
чтобы баг не вернулся при переустановке на старую версию SDK.

## Подтверждение

- `import parallel_web_invoke_tool` — **IMPORT OK** (ранее падал с `AttributeError`).
- `smoke_test.py` — **PASS: 38, FAIL: 0**.
- Тул появился в списке доступных инструментов модели как
  `mcp_parallel_web_invoke_fetch`.
- Живой вызов из Roo (`search` по «Qwen 3.8 27B dense NVFP4») вернул 7 результатов
  из DDG — тул работает end-to-end.

## Вывод / на будущее

При обновлении MCP SDK (1.x → 2.x) ломается регистрация тулов через декораторы.
Если в будущем снова появится «сервер стартует, но тула нет в промпте» и в логе
только баннеры — первым делом проверять версию `mcp` (`pip show mcp`) и совместимость
API регистрации хендлеров.
