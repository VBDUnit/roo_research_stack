# CHANGELOG

## v16 — 2026-06-19 (микрофайлы slice'ов + Decision Forcing + Stability formalised + Plausibility/Citogenesis)

Закрытие v15, переход на v16. Объединение в один релиз: фикс архитектурного бага slice фазы v15 **плюс** три поведенческих направления по эмпирике v14-прогона.

### Эмпирика v14-прогона и v15 бага

v15 выпустила map-reduce slice-фазу через `slice-extractor` + `slice-writer`. В архитектуре я заложил **баг**: все экстракторы для одного slice'а писали в **один** общий файл через read+append+rewrite. К 12-му экстрактору файл вырастал до 22K+ токенов и **каждый** следующий тратил контекст на чтение всего файла.

Цитата пользователя:
> «Просто у нас смысл был не перегружать контекст. Оно щас на каждый чих *** 20к токенов из за этого. Если ру не может ДОПИСЫВАТЬ, а только прочитал/записал, тогда я предлагаю по каждому субтопику для каждого слайса отдельный микрофайл заводить (в папке я думаю — по одной на слайс), чтобы не было ***.»

Параллельно по результатам v14-прогона выявились три категории других проблем:

1. **Зависание gpm-detector на К140УД8Б** — 15+ повторений одной фразы про slew rate. v13 hardening (SINGLE PASS ONLY) формально не нарушался, но модель «висла» на одной паре, не решаясь к классификации
2. **Нестабильность `formalised:` блоков** в search-subagent — то пишет (К140УД2А — 8 правильных), то забывает (К140УД7 — ни одного)
3. **Uncontested errors** через citogenesis (К140УД9 BIFET — все источники копируют eandc.ru) + **plausibility violations** (К140УД7 Iвх=10пА из мусорного источника, в 40 000 раз меньше реальности)

Решение: **v16 объединяет** фикс bag-а и три направления в один релиз. Иначе пришлось бы выпускать v15-hotfix и v16-плановый отдельно, и пользователь два раза установку делал.

### Блок A — Микрофайлы slice'ов (фикс бага v15)

**slice-extractor** переписан:
- НЕ читает существующий extracts-файл
- Сам формирует свой путь `<extracts_folder>/from-subtopic-NN.md` из номера subtopic-файла
- Пишет ТОЛЬКО свой микрофайл, ~500-2000 токенов

**slice-writer** переписан:
- Получает путь к **папке** extracts (не файлу)
- Делает `list_files` на папку
- Читает каждый микрофайл `from-subtopic-NN.md`
- Синтезирует slice essay 400-700 слов

**synthesis-manager** обновлён:
- STEP 2 — для каждого extractor'а передаёт путь к **папке**, не файлу
- STEP 3 — для writer'а тоже передаёт путь к **папке**

Контекст одного extractor'а стабильно ~10K токенов независимо от позиции в очереди. Идея map-reduce работает как и было задумано.

### Блок B — Decision Forcing в детекторах

В HARD RULES `collision-finder` и `gpm-detector` добавлены три правила:

**DECISION FORCING (critical):**
> «For each pair you MUST exit with one verdict within ONE evaluation. There is no "this pattern is interesting but doesn't fit". If you've evaluated a pair once against the checklist and it scored ZERO yeses — the verdict is NONE/OK. Move on. Pattern-noting without verdict is FORBIDDEN — it causes reasoning collapse in 27B models.»

**NO PATTERN OBSERVATIONS without classification:**
> «If you find yourself thinking "this is interesting but doesn't cleanly fit" — STOP. Resolve to NONE and move on.»

**THINKING BUDGET per pair: 3 reasoning passes maximum:**
> «If after 3 passes you haven't reached a verdict — exit with NONE. Better to miss a subtle G4 than to loop indefinitely.»

Замечание пользователя про реализм для 27B:
> «Мне кажется это не сработает для табуретки в 27 млрд параметров. Это ты так можешь, а оно нет. С другой стороны, чем богаты как говорится, другого варианта нет. Так что го, пробуем.»

Лечение operational через инструкции (других вариантов с маленькой моделью нет — не обучаем, не файнтюним).

### Блок C — Stability formalised блоков

В `research-search-subagent`:
- В **самое начало** customInstructions добавлена секция `## CRITICAL — read this first (v16)` с явным требованием formalised + примером правильного FINDING'а
- В HARD RULES вторым пунктом — `**FORMALISED BLOCK MANDATORY (v16, critical)**` с описанием self-check'а
- В STEP 4 (Write the findings file) — итоговый формalised self-check перед `write_to_file`:
  > «Count the FINDING blocks in your file. Verify each has a `formalised:` block with at least subject and property filled. If any FINDING is missing formalised — fix it BEFORE writing.»

В `research-collision-finder` методичку добавлен **Step A2 — Implicit Extraction**:
> «If FINDING blocks lack `formalised:` triples — extract (subject, property, value) yourself from datasheet tables (Parameter | Value columns ARE structured data) and prose statements like "X = Y". Continue with downstream steps using extracted triples.»

Аналогичный fallback в `research-gpm-detector` (упоминание Step A2 в STEP 2).

Это **легализует** defensive поведение которое детекторы уже проявляли по своей инициативе в v14-прогоне.

### Блок D — Plausibility self-check + Citogenesis (новая категория)

В `research-search-subagent` добавлен **новый STEP 3.5 — Plausibility & Citogenesis self-check**:

Три вопроса перед записью FINDING'а с критичной находкой:
1. **Order of magnitude check** — разумен ли порядок величины относительно ожидаемого? Универсальный механизм, применяется к любому домену
2. **Category consistency check** — согласуется ли категориальное утверждение с другими индикаторами в том же источнике?
3. **Single-source critical claim check** — критичное утверждение от одного источника? → флаг `single_source_critical`

При срабатывании concern: **не удалять** находку, добавить флаг + сделать ONE верификационный fetch. Если верификация опровергает — записать второй FINDING с противоположным значением (collision-finder ловит как противоречие).

В `research-collision-finder` методичку добавлен **Step F-prime — Standalone citogenesis check**:
- Даже когда нет противоречия, если ВСЕ FINDING'и для (subject, property) согласны, но источники показывают признаки копирования (cite each other, identical phrasing, no primary source) — флаг `single_origin_chain` в Notes
- Не означает что значение неверно — означает что верификация поверхностная

В `research-part-writer` добавлена обработка обоих флагов:
- В таблицах ставятся `*` для single-source critical
- `**` для single-origin-chain (citogenesis risk)
- Внизу части — legend объясняющий маркеры на OUTPUT LANGUAGE

Это даёт **прозрачность доверия** к данным. Пользователь сразу видит где сведения не верифицированы независимо.

### Принцип универсальности

Все правки v16 — **доменно-агностичны**. Принцип проверки каждой правки:
> «Если бы меня попросили исследовать тему о которой я ничего не знаю — это применимо?»

Order-of-magnitude reasoning, citogenesis detection, decision forcing, formalised stability — работают для любой темы. Тестовая тема (советские ОУ) — это **тест**, не **спецификация**.

### Архитектура v16 — 17 режимов (без изменений количества)

| Уровень | Режимы |
|---|---|
| 0 | research-orchestrator |
| 1 | glossary-builder, search-manager, synthesis-manager, report-manager |
| 2 | search-subagent, synthesizer (BATCH only), slice-extractor, slice-writer, part-writer |
| 3 | collision-finder |
| 3b | gpm-detector |
| 4 | conflict-resolver, light-resolver |

Плюс верхнего уровня: research-quick, research-medium, research-deep.

### Стоимость v16

- Microfiles fix (Блок A): экономит контекст экстрактора на ~10-20K на поздних позициях. **Уменьшает** время и стабилизирует
- Decision Forcing (Блок B): 0 fetch'ей, только инструкции. Уменьшает время прогона за счёт не-залипаний
- Stability formalised (Блок C): 0 fetch'ей, инструкции + defensive extraction в детекторах
- Plausibility (Блок D): +0-2 fetch'а на subtopic в редких случаях (verification fetches when concern raised)

Итого изменения по времени: **уменьшение** за счёт исчезновения зависаний; небольшое **увеличение** за счёт verification fetches. Чистый эффект — стабильнее и качественнее.

### Что НЕ меняется в v16

- MCP-тулы (`parallel_web_invoke`, `merge_files`) — без изменений
- debug-логирование parallel_web_invoke из v13 — остаётся
- Терминологический STEP 0 в conflict-resolver/light-resolver из v13 — остаётся
- v13 hardening против reasoning loop'ов в детекторах — остаётся (DECISION FORCING это **в добавок**)
- glossary-builder из v14 — остаётся
- Архитектура map-reduce slice'ов из v15 — остаётся (теперь с правильной реализацией)
- Все остальные режимы кроме перечисленных (search-subagent, collision-finder, gpm-detector, synthesis-manager, slice-extractor, slice-writer, part-writer) — без изменений

### Изменённые файлы

- `roo-modes/custom_modes.yaml`:
  - `research-search-subagent` — CRITICAL section в начало + HARD RULES + STEP 3.5 Plausibility + STEP 4 self-check
  - `research-collision-finder` — Step A2 Implicit Extraction + Step F-prime Citogenesis + DECISION FORCING + THINKING BUDGET
  - `research-gpm-detector` — DECISION FORCING + NO PATTERN OBSERVATIONS + THINKING BUDGET + упоминание Step A2
  - `research-synthesis-manager` — STEP 2/3 передают папку extracts вместо файла
  - `research-slice-extractor` — переписан на микрофайлы
  - `research-slice-writer` — переписан на чтение папки через list_files
  - `research-part-writer` — обработка `*` и `**` маркеров с legend
- `README.md`:
  - Версия v16
  - Таблица режимов уточнена
  - Новая секция «v16 — четыре блока правок»
- `parallel-web-invoke-mcp/README.md` — версия v16
- `merge-mcp/README.md` — версия v16
- `CHANGELOG.md` — этот блок
- `v16-plan.md` — обновлён до краткого описательного документа что v16 реализовала
- `v15-plan.md` — оставлен как есть (исторический документ что v15 сделал)

### Метрики успеха v16

После прогона v16 на любой research-теме:

1. **slice-фаза стабильна** — каждый extractor завершается за 1-2 минуты независимо от позиции в очереди. Контекст extractor'а ~10K, не растёт
2. **gpm-detector не залипает** — каждая подзадача завершается ≤ 5 минут даже на сложных subtopic'ах. THINKING BUDGET форсирует выход
3. **formalised блоки во всех subtopic'ах** — search-subagent стабильно пишет structured `formalised:` (поднятие требования в начало + дублирование + self-check работают)
4. **К140УД9 BIFET кейс** — search-subagent делает plausibility check на классификационное утверждение, видит single_source_critical (только eandc.ru) → verification fetch → находит опровержение в первичных источниках (datasheet/die-shot) → записывает второй FINDING → collision-finder ловит как противоречие
5. **Финальный отчёт** содержит `*` и `**` маркеры в таблицах + legend — пользователь сразу видит где данные не верифицированы

## v15 — 2026-05-24 (slice fidelity через map-reduce: новые режимы slice-extractor и slice-writer)

Закрытие v14, переход на v15. **Архитектурная правка** в фазе синтеза — переход от batch-based slice'ов к map-reduce подходу с raw subtopic'ами.

### Зачем v15 понадобилась

В v14 (и более ранних) `research-synthesizer` в SLICE mode читал **batch-файлы** (компактные сводки 3-4 subtopic'ов, сжатые до 14K каждый), не raw subtopic'и. Это давало контекст-экономию, но **теряло детали**:

- Конкретные цифры/факты из subtopic'а не попадали в batch при сжатии
- Citation drift при двойной агрегации (subtopic → batch → slice)
- Доменные нюансы (типа «К140УД8Б Uсм<2 мВ для прецизионной модификации») получались общими фразами в финальном slice'е

Архитектурно это **было видно** в инструкции v14 synthesizer'а: `«Read the batch-*.md files in the working folder (the compact batch files — NOT the raw subtopic files)»`.

### Решение: map-reduce slice phase

Для **каждого** slice — две фазы:

**Фаза Map (N подзадач `research-slice-extractor`):**
- Каждый extractor читает ОДИН subtopic-файл в чистом контексте + slice theme
- Извлекает ТОЛЬКО релевантное теме (конкретные числа/факты с [URL], Cross-source Notes если касаются)
- Дописывает (через write_to_file с read+append логикой) свой блок в общий файл `slice-extracts-<theme>.md`
- Если в subtopic'е нет ничего релевантного — пишет однострочную метку «no relevant content»

**Фаза Reduce (1 подзадача `research-slice-writer`):**
- Читает ТОЛЬКО pre-filtered extracts-файл (не raw subtopic'ы)
- Пишет финальный slice essay 400-700 слов (hard ceiling 1000)
- Сохраняет [URL] цитаты из extracts
- Обрабатывает Cross-source Notes явно — не sweeps под ковёр

### Преимущества

- **Fidelity:** конкретные числа/факты идут из subtopic'а в extracts напрямую, без сжатия через batch
- **Контекст-эконом per-подзадача:**
  - Extractor: 1 subtopic (5-10K) + slice theme = чистый локальный контекст
  - Writer: только extracts (10-20K) = тоже локальный контекст
- **Локализация ошибок:** залип одного extractor'а не валит остальные
- **Cross-source Notes сохраняются:** копируются verbatim в extracts через специальный механизм

### Стоимость

- v14 slice phase: P подзадач (P = число slice'ов)
- v15 slice phase: P × (N+1) подзадач (N = число subtopic'ов)

Для типичной темы 12 subtopic'ов × 4 slice'а: было 4 подзадачи, станет 52 подзадачи. Каждая короткая (extractor 1-2 минуты, writer 2-3 минуты). Полная slice-фаза занимает ~50-80 минут вместо ~10-15 в v14. Стоимость окупается существенным ростом точности.

### Архитектурные изменения

**2 новых режима:**
- `research-slice-extractor` (Level 2, рядом с synthesizer) — extractor для map-фазы
- `research-slice-writer` (Level 2) — writer для reduce-фазы

**Обновлённые режимы:**
- `research-synthesis-manager` — STEP 2 переписан с «синтезатор SLICE × P» на «extractor × (P × N) + writer × P», порядок interleaved (для каждого slice сначала все extractor'ы, потом writer)
- `research-synthesizer` — SLICE mode удалён, остался только BATCH. При получении SLICE сообщения возвращает аккуратную ошибку «mode removed in v15+, use research-slice-writer»
- `research-orchestrator` — дерево делегации обновлено до v15

### Архитектура v15 — 17 режимов

| Уровень | Режимы |
|---|---|
| 0 | research-orchestrator |
| 1 | glossary-builder, search-manager, synthesis-manager, report-manager |
| 2 | search-subagent, synthesizer (BATCH only), **slice-extractor**, **slice-writer**, part-writer |
| 3 | collision-finder |
| 3b | gpm-detector |
| 4 | conflict-resolver, light-resolver |

Также верхнего уровня: research-quick, research-medium, research-deep.

### Что НЕ меняется в v15

- MCP-тулы (`parallel_web_invoke`, `merge_files`) — без изменений
- Debug-логирование parallel_web_invoke из v13 — остаётся
- Терминологический STEP 0 в resolver'ах из v13 — остаётся
- Hardening против reasoning loop'ов из v13 — остаётся
- glossary-builder из v14 — остаётся, работает как раньше
- Все режимы кроме synthesis-manager, synthesizer и orchestrator — без изменений

### Что ОТЛОЖЕНО до v16

При составлении v15 мы изначально планировали блоки про Decision Forcing в детекторах, Stability formalised блоков в search-subagent, Plausibility & Citogenesis check. Эти **остались в плане v16** (`v16-plan.md` в комплекте). Решение разделить — потому что v15 это **архитектурная** правка одной фазы, а v16 будет **поведенческие** правки нескольких режимов. Разная природа изменений, разделение их облегчает тестирование.

### Изменённые файлы

- `roo-modes/custom_modes.yaml`:
  - **2 новых режима** `research-slice-extractor` и `research-slice-writer`
  - Обновлён `research-synthesis-manager` — STEP 2 переписан под map-reduce, STEP 3 добавлен
  - Обновлён `research-synthesizer` — удалён SLICE mode, остался только BATCH
  - Обновлён `research-orchestrator` — дерево делегации до v15
- `README.md`:
  - Версия v15
  - Таблица режимов расширена до 17
  - Новая секция «Slice fidelity через map-reduce (новое в v15)»
  - Архитектурная диаграмма обновлена
- `parallel-web-invoke-mcp/README.md` — версия v15
- `merge-mcp/README.md` — версия v15
- `CHANGELOG.md` — этот блок
- `v15-plan.md` — новый, краткий план v15 (только slice fidelity)
- `v16-plan.md` — новый, перенесённые из старого v15 плана блоки про Decision Forcing, Stability, Plausibility, Citogenesis

### Метрики успеха v15

После прогона v15 на любой теме research:

1. **Slice'ы содержат конкретные цифры/факты** из subtopic'ов, не общие фразы. Можно сравнить v14 slice'ы и v15 slice'ы по одной теме — v15 должен явно богаче деталями
2. **Все extractor'ы и writer'ы завершаются без залипаний** — каждая подзадача короткая в чистом контексте
3. **Cross-source Notes** из collision-finder/gpm-detector доезжают до финальных slice'ов через extracts (не теряются)

## v14 — 2026-05-24 (glossary-builder — отдельная подзадача для сбора доменного словаря с гуглением)

Закрытие v13, переход на v14. Точечная архитектурная правка по результатам анализа `_synonyms.json` сгенерированного оркестратором в v13-прогоне.

### Что было не так в v12-v13

В v12 был введён `_synonyms.json` — словарь синонимов для нормализации терминов между источниками. **Дизайн оказался ошибочным:** оркестратор генерировал словарь **из памяти 27B-модели**. В живом прогоне выяснилось что:

- Модель пишет **общие обыденности** типа `["voltage", "напряжение"]` (которые collision-finder и так понял бы без словаря)
- **Критичные доменные** пары пропускаются:
  - `ТКUсм` ↔ `TC(Vos)` ↔ `dVos/dT` — критичная для нашего К140УД7 кейса
  - `декомпенсированный` ↔ `decompensated` ↔ `unity-gain unstable` — критичная для К574УД2Б
  - `БИФЕТ` ↔ `BIFET` ↔ `bipolar-JFET` — критичная для К140УД9
  - `Iвх.см`, `СУсм`, короткие советские обозначения параметров
- В файл попадает **мусор**:
  - Ложные синонимы (`["bias current", "base current input"]` — неверно для BIFET)
  - Поисковые запросы (`["radiokot forum K574", "форум radiokot К574"]`)
  - Фактические утверждения (`["LM741 equivalent", "uA741 Soviet version"]`)
- Структура per-subtopic — дублирует общие термины в каждой записи

**Корневая проблема:** модель не знает заранее какие синонимы понадобятся collision-finder'у в реальных FINDING'ах. Генерация из головы — бессмысленный шаг при наличии веба.

Словарь нужен, чтобы восполнить пробелы в знаниях модели. Если она подбирает синонимы по памяти, те же пробелы переходят и в словарь.

### Решение

**Новый режим `research-glossary-builder`** на уровне 1 (рядом с `search-manager` / `synthesis-manager` / `report-manager`). Орестратор в STEP 3.5 спавнит его одним `new_task`, glossary-builder работает **в чистом контексте** и делает реальный сбор словаря из веба.

### Архитектура glossary-builder

**Что получает:**
- Тема исследования (свободный текст)
- Список subtopic'ов из `_plan.md`
- Working folder + точный путь к `_synonyms.json`

**Что делает (5 шагов):**

1. Анализирует тему — выявляет предметную область, cross-language риск, наличие специализированной нотации, жаргона
2. Планирует 2-5 целевых запросов на **доменную терминологию**, не на конкретные subtopic'и:
   - `"<domain>" terminology glossary table`
   - `"<domain>" Russian English notation`
   - `"<community>" jargon abbreviations`
   - `<product family> datasheet parameters`
3. Делает fetch'и через `parallel_web_invoke` (лимит 5 items)
4. Извлекает из ответов:
   - Cross-language пары (русский↔английский)
   - Short-vs-full notation (Iвх.см ↔ input bias current)
   - Domain jargon clusters (decompensated, BIFET и т.д.)
   - Specialised abbreviations (CMRR ↔ КОСС)
5. Пишет **flat** `_synonyms.json` (не per-subtopic):
   ```json
   {
     "synonyms": [
       ["term1_en", "term1_ru", "term1_short", ...],
       ["term2_en", "term2_ru", ...]
     ]
   }
   ```

**Жёсткие правила:**
- Не записывает общие очевидности типа `voltage/напряжение` (любая 27B уже знает)
- Не записывает поисковые запросы или факты
- Не выдумывает ложные синонимы — если в источниках не написано что термины эквивалентны, не объединяет их
- Жаргонизмы и community-терминология — отдельный пункт
- Если тема не требует словаря (общая лексика) — пишет минимальный `{"synonyms": []}` и возвращает «no specialised glossary needed»

### Обновление потребителей `_synonyms.json`

В `research-collision-finder` и `research-gpm-detector` обновлены инструкции по чтению `_synonyms.json` — теперь явно описана **flat-структура** и алгоритм матчинга:

> Looking through ALL groups; if both `prop_A` and `prop_B` (after lowercase+trim) appear in the SAME inner list — they are considered the SAME property.

### Обновление orchestrator

STEP 3.5 переписан с «генерация из головы» на:

> Делегирует ОДИН new_task to `research-glossary-builder`. Передаёт тему, список subtopic'ов, путь для записи. Ждёт `attempt_completion`. После завершения `_synonyms.json` готов в working folder — переходит к STEP 4.

Дерево делегации обновлено — теперь 5 уровней манагеров включая glossary-builder.

### Архитектура v14 — 15 режимов

| Уровень | Режимы |
|---|---|
| 0 | research-orchestrator |
| 1 | glossary-builder (NEW v14), search-manager, synthesis-manager, report-manager |
| 2 | search-subagent, synthesizer, part-writer |
| 3 | collision-finder |
| 3b | gpm-detector |
| 4 | conflict-resolver, light-resolver |

Также верхнего уровня: research-quick, research-medium, research-deep.

### Стоимость v14

- glossary-builder подзадача: +5-7 минут на старт прогона
- Окупается на порядок выше качеством обнаружения противоречий и GPM в финальном отчёте
- Особенно полезно для cross-language тем (Soviet electronics, переводные материалы, локальные источники vs международные стандарты)

### Метрика успеха

После прогона v14 на советских ОУ:
1. `_synonyms.json` должен содержать **специфические доменные пары** (БИФЕТ/BIFET, ТКUсм/TC(Vos), декомпенсированный/decompensated)
2. **НЕ** должен содержать общих обыденностей (voltage/напряжение)
3. **НЕ** должен содержать поисковых запросов и фактов
4. Collision-finder при сравнении FINDING'ов из русских и английских источников должен **успешно их парировать** через словарь

### Изменённые файлы

- `roo-modes/custom_modes.yaml`:
  - **Новый режим `research-glossary-builder`** на уровне 1
  - Обновлён `research-orchestrator` — STEP 3.5 теперь делегирует glossary-builder, дерево делегации обновлено
  - Обновлены `research-collision-finder` и `research-gpm-detector` — инструкции по чтению flat-структуры `_synonyms.json`
- `README.md`:
  - Версия v14
  - Таблица режимов расширена до 15
  - Новая секция «Доменный словарь через отдельную подзадачу (новое в v14)»
  - Архитектурная диаграмма обновлена — glossary-builder на STEP 3.5
- `parallel-web-invoke-mcp/README.md` — версия v14
- `merge-mcp/README.md` — версия v14
- `CHANGELOG.md` — этот блок

### Что НЕ меняется в v14

- MCP-тулы (`parallel_web_invoke`, `merge_files`) — без изменений
- Debug-логирование parallel_web_invoke из v13 — остаётся как есть
- Терминологический STEP 0 в conflict-resolver/light-resolver из v13 — остаётся как есть
- Hardening против reasoning loop'ов из v13 — остаётся как есть
- Все остальные режимы — без изменений

## v13 — 2026-05-24 (терминологический STEP 0 в resolver'ах + hardening против reasoning loop'ов + debug-логирование parallel_web_invoke)

Закрытие v12, переход на v13. По результатам **первого живого прогона v12** на советских ОУ выявились:
1. Conflict-resolver получает противоречия типа «не имеет внутренней коррекции» vs «Ku≥5 без внешней коррекции» — терминологически разные формулировки одного факта (decompensated). Без доменного тезауруса 27B-модель не понимает что это одно
2. Gpm-detector залип в reasoning loop по К574УД2Б — 138 строк «let me reconsider slew rate...» без tool calls
3. Каскадное сжатие parallel_web_invoke возможно отдаёт сырьё (двойной низкий пик после высокого, Roo's context condensation срабатывает сразу). Логи MCP-сервера в Roo показывают 0 записей — летим вслепую

### Три блока правок

### 1. Терминологический STEP 0 в resolver'ах

В `research-conflict-resolver` и `research-light-resolver` добавлен новый **STEP 0** перед фазой проверки значений. Этот шаг делает 1-2 целевых fetch'а с запросами на **определения** и **связи понятий**, не на **значения**:

```
"<property>" definition glossary
"<property>" "operational definition"
"<property>" vs "<related-term>" difference
```

Цель — подгрузить в контекст модели **доменный тезаурус** перед интерпретацией значений. 27B без этого не отличает «нет компенсации» (= не unity-gain stable) от «нужна внешняя коррекция для Ku<5» (= то же самое decompensated, разная формулировка).

В HARD RULES — жёсткое правило «STEP 0 → STEP 1 переход обязателен», запрет на возврат к глоссарию.

### 2. Hardening против reasoning loop'ов

В `research-gpm-detector` и `research-collision-finder` добавлены три новых правила в HARD RULES:

- **SINGLE PASS ONLY** — ровно один проход по парам FINDING'ов, без перепроверок
- **NOT YOUR TERRITORY** (gpm-detector) — не флагить пропущенные contradictions, не свой job
- **IMMEDIATE EXIT after one pass** — после прохода сразу write_to_file + attempt_completion без новых thinking-циклов

STEP 3-4 gpm-detector переписаны под явный single-pass формат с атомарным exit.

### 3. Debug-логирование parallel_web_invoke

Добавлен **отдельный канал логирования** `dlog()` в обход stdlib logging — прямой append в файл `parallel_web_invoke_debug.log` рядом со скриптом. Это нужно потому что Roo's «MCP Output / Logs» панель показывает 0 записей для нашего сервера (причина неизвестна), и мы летим вслепую при диагностике проблем каскадного сжатия.

58 точек логирования покрывают:
- Старт `do_fetch`, входные items, размеры в токенах
- Каждую фазу каскада с current_total до/после
- Каждый attempt Фазы 1 с HTTP timing, статусом, parse_err / validation_err
- Решения orchestrator каскада (apply partial, skip phase, цепочка переходов)
- **Финальный размер `_render_markdown` в токенах** — главный диагностический сигнал

Файл лога: `<INSTALL_DIR>\parallel-web-invoke-mcp\parallel_web_invoke_debug.log`

Отключение: env `PARALLEL_WEB_DEBUG_LOG=0` (по умолчанию ON в v13, отключим в стабильной версии).

### Документация в README

- Обновлены **sampling параметры LM Studio** под результаты живых прогонов: temperature 0.6 (было 1.0), presence_penalty 0.3 (было 1.5), repeat_penalty 1.15 (было 1.1)
- Добавлена рекомендация **OpenAI Compatible** провайдера вместо «LM Studio» из-за бага [Roo #5075](https://github.com/RooCodeInc/Roo-Code/issues/5075) с context window
- Добавлена опция **снижения порога сжатия** parallel_web_invoke через env

### Цепочка делегации без изменений

Никаких новых режимов, новых уровней вложенности, новых MCP-тулов. Только правки customInstructions в существующих 4 spawn-режимах + дополнения в коде parallel_web_invoke_tool.py.

### Стоимость v13

- STEP 0 в conflict-resolver: +1-2 fetch'а × 0-3 conflict-resolver = +2-6 fetch'ей за прогон
- STEP 0 в light-resolver: +1 fetch × 0-2 light-resolver = +0-2 fetch'а за прогон
- Debug-логирование: 0 fetch'ей, локальный файл ~30-60 KB на прогон
- Hardening: 0 fetch'ей, только инструкции

Итого +2-8 fetch'ей за прогон = +1-3 минуты времени.

### Изменённые файлы

- `roo-modes/custom_modes.yaml`:
  - `research-conflict-resolver` — STEP 0 + HARD RULES (mandatory transition)
  - `research-light-resolver` — STEP 0 + STEP 1 переструктурирование
  - `research-gpm-detector` — STEP 3-4 переписаны под single-pass + 3 новых HARD RULES
  - `research-collision-finder` — 2 новых HARD RULES симметрично
- `parallel-web-invoke-mcp/parallel_web_invoke_tool.py`:
  - Новая функция `dlog()` + конфиг через env `PARALLEL_WEB_DEBUG_LOG`
  - 58 dlog-вызовов в `do_fetch`, orchestrator каскада, `compress_batch_with_partial`, `call_tool`
- `README.md` — обновлены sampling параметры, новые секции про провайдер и порог сжатия
- `parallel-web-invoke-mcp/README.md` — версия v13
- `merge-mcp/README.md` — версия v13
- `CHANGELOG.md` — этот блок

### Источники доработки

- Архив проблемного прогона v12 `roo_task_may-24-2026_1-23-04-pm.md` — 12 повторяющихся «missing nativeArgs» ошибок (для контекста v12.1 hotfix)
- Файл с reasoning loop'ом gpm-detector `новы55й_1.txt` — 138 строк зацикленных мыслей
- Текст сообщения collision-finder → conflict-resolver про К574УД2Б compensation paradox — первый успешный триггер v12 архитектуры, но обнаруживший терминологический пробел

## v12 — 2026-05-23 (collision-finder + gpm-detector — обнаружение противоречий и GPM)

Закрытие v11, переход на v12. **Самая большая архитектурная правка с
момента v9** (где добавились managers). Добавлены **4 новых режима**,
обновлены **5 существующих**, ввёден **новый артефакт** `_synonyms.json`.

### Зачем v12 понадобилась

После выпуска v11 был сделан **сравнительный прогон**: одну и ту же
тему («сравнение советских операционных усилителей К140/К153/К574 для
прецизионного приложения») исследовали (1) референсный внешний LLM в deep-research-режиме и (2) наш стек v11 на Qwen 27B локально. Цель — понять
насколько локальный стек отстаёт от reference-результата.

Локальный стек выдал отчёт **с ошибочной финальной рекомендацией**:

- Поставил К140УД9 на 1-е место, К140УД7 на 2-е «из-за плохого дрейфа
  ТКUсм = 300 мкВ/°C»
- На самом деле дрейф К140УД7 = **10 мкВ/°C** (классическое
  паспортное значение, подтверждено справочниками Нефёдова, Перельмана/
  Шевелёва, Алексенко/Шагурина)
- Цифра «300 мкВ/°C» появилась из источника `rudatasheet.ru` где это
  на самом деле **полный дрейф во всём температурном диапазоне** (Δ300
  мкВ при ΔT≈130°C ≈ 2.3 мкВ/°C удельно), но **подписано как ТКUсм**
- Стек **не сравнил** с другими источниками, **тихо выбрал** большую
  цифру, и финальная рекомендация перевернулась

Аналогичные косяки в том же прогоне:

- К140УД9 указан как BIFET (по eandc.ru — рекламная неточность);
  реально биполярный
- К140УД5А дрейф +5 мкВ/°C из одного источника, 35 из другого; стек
  взял +5 без проверки

Корневая причина — **search-subagent записывает что нашёл**, не
сравнивает между собой, не поднимает тревогу при противоречиях.

### Архитектурное решение

Ввели **двухуровневый аудит качества** в search-фазе. Search-subagent
не сам аудирует свои FINDING'и (это была бы работа на загрязнённом
контексте после 10-15 fetch'ей), а **спавнит отдельные подзадачи**
с чистым контекстом:

```
search-subagent (пишет subtopic.md)
   ↓ (спавнит ровно одну в конце)
collision-finder (читает методичку противоречий, попарно проверяет)
   ↓ (спавнит на каждое противоречие)
conflict-resolver (5-10 fetch'ей, вердикт)
   ↓ затем
gpm-detector (читает методичку GPM, попарно проверяет другой класс)
   ↓ (спавнит только для G1 UNCERTAIN)
light-resolver (≤3 fetch'а)
```

Это **до 5 уровней** вложенности подзадач. Технически в Roo на
`new_task` нет лимита глубины, работает.

### Методичка обнаружения противоречий (collision-finder)

Базируется на двух deep-research'ах. Опорные источники:
- de Marneffe, Rafferty, Manning, «Finding Contradictions in Text»,
  ACL-08: HLT, pp. 1039–1047, Columbus, Ohio, June 2008
- Bowman, Angeli, Potts, Manning, SNLI corpus (EMNLP 2015)
- Williams, Nangia, Bowman, MultiNLI (NAACL 2018)
- Wikipedia:Conflicting sources + WP:NPOV + WP:RS
- GRADE guidelines 7 (Guyatt et al., J Clin Epidemiol. 2011)
- Munroe, xkcd #978 «Citogenesis», 2011

Алгоритм:
1. Извлечь из каждого FINDING'а тройку (Subject, Property, Value) —
   это делает уже **search-subagent при создании FINDING'а** (новое
   поле `formalised:` в v12)
2. Группировать FINDING'и по нормализованной паре (Subject, Property);
   нормализация использует `_synonyms.json` (новое в v12)
3. Внутри каждой группы попарно применить чек-лист из **7 вопросов**:
   - числовое расхождение >2×?
   - категориальное взаимоисключение?
   - отрицание против утверждения?
   - антонимы?
   - временные интервалы не пересекаются?
   - разные роли тех же сущностей (succeeded vs was succeeded)?
   - фактивность расходится?
4. **≥2 «да»** → CONTRADICTION → спавнить conflict-resolver
5. **1 «да»** → WEAK_FLAG → запись в Notes без resolver'а
6. **0 «да»** → пара пойдёт дальше в gpm-detector
7. Анти-триггеры: typ vs max, разные подмодели, разные даты, разные
   условия, грубее vs точнее (понижают счёт)
8. Citogenesis-проверка: если N FINDING'ов «согласуются», но это
   N копий одного первоисточника — пересчитать веса

### Методичка обнаружения GPM (gpm-detector)

GPM = Granularity / Precision Mismatch — класс ошибок где **оба
утверждения формально истинны**, но не комбинируются как обычные
численные сравнения. Опорные источники:
- Su, Yang, Li, Niu, Beihang University, «Tokenization, Fusion and
  Decoupling: Bridging the Granularity Mismatch Between Large
  Language Models and Knowledge Graphs», arXiv:2602.22698v1, 26 Feb 2026
- Grice (1975) maxim of Quantity; Horn (1972) scalar implicature;
  Hirschberg (1985) PhD «A Theory of Scalar Implicature»
- Bridgman (1927) «The Logic of Modern Physics» — split concept
- JEDEC JESD77D + ROHM AN-66 + TI SZZA036C + Analog Devices RAQ-50
  — datasheet spec-role definitions
- Hyland (1998, 2005) hedging in scientific articles

В v12 берём **только 4 подтипа** (из 7 в исходной классификации):

- **G1 — Measurand polysemy.** Два FINDING'а формально про «один и
  тот же параметр X», но операциональные определения разные.
  **Это в точности наш кейс с К140УД7** (производная dUсм/dT vs
  интегральный дрейф ΔUсм). Также Mars Climate Orbiter 1999
  (pound-seconds vs newton-seconds — потеря $327M)
- **G2 — Scalar weakness.** «<500 тонн» vs «73 кг» — слабая граница
  при наличии точной = неинформативная
- **G4 — Spec-role mismatch.** typ vs max vs abs-max в datasheet'ах
- **G5 — Temporal/categorical resolution.** «XX век» vs «1923»

G3 (qualitative vs quantitative — требует SPECITELLER, который не
работает с русским), G6 (false precision — эстетика), G7 (hedged vs
unhedged — нужна доводка cue-list'ов) **отложены до v13**.

### Резолверы

**conflict-resolver:** получает одно конкретное противоречие,
делает 5-10 fetch'ей по новым источникам, возвращает вердикт
RESOLVED / CONDITIONAL / UNRESOLVED (≤500 слов). Если UNRESOLVED —
помечается **ВАЖНО** и поднимается по цепочке. Не может спавнить
дальше (`is_crosscheck_subtask=true`, нет group `command`).

**light-resolver:** лёгкая версия только для G1 UNCERTAIN (когда
gpm-detector не смог сам определить SAME/DIFFERENT). Делает ≤3
fetch'ей, возвращает вердикт ≤1К токенов. Тоже не может спавнить
дальше.

### Что меняется в каждом из существующих режимов

**research-search-subagent:**
- Формат FINDING расширен блоком `formalised: {subject, property, value}`
  (или `?` для каждого поля если не извлекается). Бюджет ≤300 токенов
  на FINDING, суммарно ≤5К токенов на subtopic
- В конце добавлен **STEP 5 — Spawn collision-finder**. Search-subagent
  спавнит ровно **одну** collision-finder подзадачу, ждёт её, потом
  делает attempt_completion с дополнительной строкой о результатах
  аудита

**research-orchestrator:**
- Новый **STEP 3.5 — COLLECT SYNONYMS**. После _plan.md оркестратор
  создаёт `_synonyms.json` в working folder с 5-15 синонимов на
  подтему (RU/EN). Минимальный `{}` если тема не техническая
- STEP 4 (delegate search) — теперь передаёт путь `_synonyms.json`
  search-manager'у
- STEP 9 — упоминание **ВАЖНО** в финальном сообщении пользователю
  если в материалах есть неразрешённые противоречия

**research-search-manager:**
- Получает `_synonyms.json` от оркестратора, передаёт search-subagent'ам

**research-synthesizer:**
- BATCH режим — обязательно переносит `## Notes` из subtopic'ов в
  новый раздел `## Cross-source Notes` каждого batch'а. Не сглаживает
  в нейтральный текст. **ВАЖНО** выделяется в начале
- SLICE режим — учёт Cross-source Notes из batches при написании эссе

**research-report-manager:**
- RULES плана отчёта полностью переписаны: **Часть 1 обязательно
  TL;DR + Key Findings**, **последняя часть обязательно Итоговая
  рекомендация**. Это лечит косяк предыдущих прогонов — отчёты
  выглядели как глава учебника без сжатого ответа
- Спец. секция «Неоднозначности в данных» если есть **ВАЖНО**

**research-part-writer:**
- Обработка Cross-source Notes теперь явная. G1 measurand polysemy
  → 2 отдельные строки в таблице. G4 spec-role tags → разные колонки.
  G2 superseded → точное значение в таблицу. G5 resolution → finer в
  таблицу, coarser в нарратив. ВАЖНО → callout

### Опорные кейсы (как проверить что v12 работает)

После установки v12 — повторить прогон по советским ОУ. Должно
сработать:

1. **К140УД9 BIFET vs биполярный** — collision-finder ловит как
   categorical contradiction (вопрос 2 = «да»). Conflict-resolver
   находит правильный ответ
2. **К140УД7 ТКUсм 10 vs 300** — collision-finder может пометить
   как weak flag (1 «да» по числовому расхождению), но gpm-detector
   следующим шагом ловит это как **G1 measurand polysemy** (разные
   операциональные определения: производная vs интеграл). Split
   measurand_id. В таблице финального отчёта К140УД7 фигурирует с
   **двумя** строками: «ТКUсм типовое 10 мкВ/°C» и «полный дрейф во
   всём диапазоне ≤300 мкВ»
3. **Любой datasheet с typ/max** — G4 spec-role mismatch. В таблице
   разные колонки

### Что НЕ менялось в v12

- **MCP-тулы:** `parallel_web_invoke` v11 и `merge_files` без
  изменений. Никаких новых тулов
- **Фича v11** (напоминания про формат tool calls с вероятностью
  30%) — работает параллельно с новой архитектурой, не отключена
- **API внешний:** оркестратор по-прежнему получает запрос от
  пользователя в чате, отвечает в конце финальным отчётом. Никаких
  новых вопросов пользователю
- **Каскад сжатия** parallel_web_invoke — без изменений

### Источники доработки

- Материалы внешнего reference-прогона по методологии обнаружения противоречий (артефакты внешней системы не публикуются)
- Результаты внешнего reference-прогона по GPM и его подтипам (артефакты не публикуются)
- Результаты внешнего reference-прогона по советским ОУ — ground truth для сравнения (артефакты не публикуются)
- Промежуточные файлы проблемного прогона v11 — не публикуются: 28 файлов (12 subtopic'ов, 3 batches, 4 slices, 5 final-parts)

### Изменённые файлы

- `roo-modes/custom_modes.yaml`:
  - 4 новых режима: `research-collision-finder`, `research-conflict-resolver`,
    `research-gpm-detector`, `research-light-resolver`
  - Обновления в `research-search-subagent` (formalised блок,
    STEP 5 спавн collision-finder)
  - Обновления в `research-orchestrator` (STEP 3.5 collect synonyms,
    STEP 9 упоминание ВАЖНО, HARD RULES расширенное дерево)
  - Обновления в `research-search-manager` (передача synonyms.json)
  - Обновления в `research-synthesizer` (BATCH/SLICE перенос Cross-source Notes)
  - Обновления в `research-report-manager` (обязательная TL;DR структура)
  - Обновления в `research-part-writer` (обработка GPM метаданных)
- `README.md` (корневой):
  - Версия v12
  - Расширенная диаграмма архитектуры с новыми уровнями
  - Таблица режимов расширена до 14 (4 новых выделены)
  - Новая секция «Обнаружение противоречий и GPM (новое в v12)»
- `parallel-web-invoke-mcp/README.md` — версия v12
- `merge-mcp/README.md` — версия v12
- `CHANGELOG.md` — этот блок

## v11 — 2026-05-22 (напоминания про формат tool calls — лекарство от XML-в-thinking)

Закрытие v10, переход на v11. Точечная фича в `parallel_web_invoke`
которая лечит **известную неприятность** thinking-моделей.

### Зачем v11 вообще понадобилась

После выпуска v10 во время живого прогона исследования по советским
операционным усилителям возник **новый** класс ошибок — никак не
связанный с инкапсуляцией кэша:

- Подзадача успешно сделала research (написала
  subtopic-10-practical-experience.md)
- Хотела вызвать `attempt_completion` чтобы закрыть подзадачу
- Сгенерила в **reasoning** блок такой текст:

```
<tool_call> <function=attempt_completion> <parameter=result> I've completed
research on practical experience with Soviet op-amps... </parameter> </function>
</tool_call>
```

То есть **XML tool_call** **внутри** блока thinking. Roo нативный парсер
ожидает **native** function-calling JSON в стандартном поле `tool_calls`
OpenAI API. XML внутри reasoning он **молча игнорирует**. Модель видит
«пустой ответ» («Модель не предоставила никакого содержимого ответа»),
Roo ретраит, модель опять генерит XML, цикл.

### Что я нашёл по research

Это **известная** неприятность с именем «native tool calling regression»
для thinking-моделей. Подтверждено в:

- llama.cpp issue #20837 («Qwen3.5 9B often prints tool calls in XML
  and stops when thinking is enabled — tool calls inside thinking block»)
- Roo Code issue #9551 («Kimi K2 Thinking native tool calls do not work»)
- Roo Code issue #10541 («LM Studio Qwen-next Tool calling totally
  broken in versions 3.37.0+»)
- Roo Code issue #9896 («fails with 'no assistant messages' — 3-5+ retries before XML tool call»)
- Roo Code PR #10208 (добавил native tool calling support для LM Studio
  и Qwen-Code провайдеров, в 3.36.16+ это default)

Корень проблемы: Qwen и подобные thinking-модели обучались на данных
содержащих **разные** форматы tool calls. Под нагрузкой (длинный
thinking, накопленный контекст) модель **иногда** переключается на
XML-формат вместо native JSON. У RFC #4047 указано что **XML tool format
has ~10% failure rate with top models**.

### Эмпирическое лечение

В живом прогоне пользователь **обнаружил случайно**: написал в чат
«ты формат вызова тула не перепутал? xml или что?» — и модель **с одной
попытки** исправилась на native JSON, подзадача поехала.

То есть проблема **лечится промптом**. И не нужно ковыряться в JSON
config Roo (там нет поля `toolProtocol` на уровне profile), не нужно
откатывать Roo до 3.36.16, не нужно перекачивать модель. Достаточно
**напомнить** модели про правильный формат **в правильном месте**
контекста.

### Решение v11

Добавил в `parallel_web_invoke` фичу: в **конце** вывода тула, с
**вероятностью 30%** по умолчанию, добавляется **одна короткая строка**
напоминания про правильный формат tool calls. Это работает через
**recency effect**: последнее сообщение в контексте сильнее всего
влияет на следующую генерацию модели.

Две банки фраз:

- `PRAISE_LINES` (10 штук) — при **успехе** (хотя бы один item ok=true):
  «молодец, ты использовал native JSON, продолжай так»
- `SAD_LINES` (10 штук) — при **неудаче** (все ok=false): «жаль что
  не получилось — но **формат запроса был правильный** (native JSON),
  попробуй с другим URL»

«Грустная» фраза умна: она **косвенно подкрепляет** правильный формат
tool call, разделяя «формат был фине» от «результат плохой». Модель не
ассоциирует fetch failure со своим форматом вызова и не начинает
экспериментировать с альтернативными форматами.

### Почему рандомизация

Постоянная одинаковая фраза в каждом ответе тула — это **сам по себе
паттерн**, на котором Qwen 27B может деградировать на длинной дистанции
(практическое наблюдение пользователя). Поэтому:

- Вероятность **30%** (не 100%) — модель не привыкает
- **10 формулировок** в каждой банке
- Шанс встретить **одинаковую** фразу два раза подряд: 0.3 × 0.1 = 3%
  на следующий вызов, **0.09%** дважды подряд — это **не паттерн** с
  точки зрения модели

Поскольку `parallel_web_invoke` — это **98%** всех tool calls в
research (search, fetch, поиск страниц), модель почти **перед каждым**
новым шагом получает свежее напоминание про формат — но не слишком
часто чтобы привыкнуть.

### Конфигурация

Две новые env-переменные:

- `PARALLEL_WEB_INVOKE_REMIND_FORMAT` (default `1`) — общий
  включатель. Если в будущем Roo/LM Studio/Qwen починят native tool
  calling — можно поставить `0` чтобы выключить фичу **без перекачивания
  кода**
- `PARALLEL_WEB_INVOKE_REMIND_PROBABILITY` (default `0.3`) — вероятность
  напоминания на один вызов тула

Прописываются в блоке `env` твоего `parallel_web_invoke` сервера в
`mcp_settings.json` Roo.

### Изменённые файлы

- `parallel-web-invoke-mcp/parallel_web_invoke_tool.py`:
  - `import random` добавлен в импорты
  - Две новых константы env: `FORMAT_REMIND_ENABLED`,
    `FORMAT_REMIND_PROBABILITY`
  - Две банки фраз: `PRAISE_LINES` (10), `SAD_LINES` (10)
  - Новая функция `_maybe_format_reminder(any_success: bool) -> str | None`
  - В `_render_markdown` добавлены 3 строки вызова напоминания перед
    финальным `return`
  - Docstring шапки файла обновлён под v11
- `parallel-web-invoke-mcp/reminder_smoke_test.py` — новый файл,
  **20/20** тестов проверяют: длину банок, default-вероятность 0.3,
  выключение через env=0, prob=1.0/0.0, частоту 30% на 10000 итераций,
  что успех берёт из PRAISE, фейл из SAD, randomness across bank
- `parallel-web-invoke-mcp/README.md` — версия v11, добавлена секция
  «Напоминания про формат tool calls (v11)» с описанием
- `README.md` (корневой) — версия v11, добавлен подраздел
  «Напоминания про формат tool calls (новое в v11)» в общем описании
- `CHANGELOG.md` — этот блок

### Что НЕ менялось

- Архитектура стека (10 режимов, 5 MCP-серверов) — без изменений
- API тула `parallel_web_invoke` — без изменений, контракт
  `{type: 'search', query: '...'} | {type: 'url', url: '...'}` остаётся
- Каскад сжатия — без изменений
- YAML инструкции режимов — без изменений (фича работает на уровне
  тула, не требует обновления HARD RULES)

### Будущие расширения (не сделано в v11)

Замечание из живого прогона: XML-tool-call внутри thinking видели
конкретно на **attempt_completion** в конце подзадачи. Возможно стоит
добавить аналогичные напоминания в выводе других MCP-тулов (`merge_files`,
будущие), но раз они вызываются редко (1 раз за прогон) — пока не имеет
смысла. Если статистика покажет проблемы на других местах — добавим.

## v10 — 2026-05-22 (инкапсуляция parallel_web_invoke + актуализация документации)

Закрытие v9, переход на v10. Архитектурная починка одной конкретной
протечки, поэтому новая мажорная версия.

### Зачем v10 вообще понадобилась

Во время прогона исследования (советские операционные усилители)
произошло следующее: подзадача `research-search-subagent` сделала
`parallel_web_invoke` fetch, получила сжатый результат (потому что
суммарный сырой контент превышал 30К токенов и сработал каскад
сжатия). Подзадаче понадобились **детали** одного из URL, и она в
своём reasoning блоке написала:

> «Let me read the raw cache for more detail on internal schematic and
> correction tables»

И полезла напрямую в `%USERPROFILE%\AppData\Local\Temp\parallel_web_invoke_cache\<hash>.md`
через `read_file`. Roo переспросил доступ (т.к. вне workspace).

### Архитектурный диагноз

Это **leaky abstraction** — потроха тула торчат наружу:

- Тул выставлял путь к кэшу прямо в выдаче через строку `**cache: <path>**`
- В описании тула (`TOOL_DESCRIPTION`) прямо инструктировал модель:
  «Even if the compressor dropped or merged a fetch, you can still
  read_file the cache path for the full raw text.»
- В YAML инструкции `research-search-subagent` (HARD RULES) тоже была
  строка про доступ к кэшу через read_file
- Внутренние маркеры каскада (`DELETED BECAUSE TOO LONG`, `DROPPED BY
  COMPRESSOR`, cache_hint в render_markdown) тоже упоминали кэш и
  read_file

Это всё было заложено мной в v8 как «запасной выход» для модели, если
компрессор слишком агрессивно сжал. Но **архитектурно неверно**:
parallel_web_invoke — **единственный** выход модели в интернет, он
должен **инкапсулировать** интернет целиком. Сжатие, кэш, повторное
использование страниц — всё **внутреннее** дело тула. Для модели
существует только контракт «дала ссылку → получила контент».

### Что починено

**1. parallel_web_invoke_tool.py:**

- Убрана строка `**cache: <path>**` из `_render_markdown` — путь к
  кэшу больше не торчит в выдаче
- Переписан `TOOL_DESCRIPTION`: убраны все упоминания LM Studio как
  компрессора, кэша как файла на диске, read_file как способа доступа.
  Добавлена правильная инструкция «если нужна деталь — повторно
  fetch'ни этот URL один, он влезет под лимит и вернётся целиком,
  возможно из внутреннего кэша»
- Маркер `DELETED BECAUSE TOO LONG` (Фаза 3 каскада) — переписан, нет
  упоминания кэша, есть указание на повторный fetch
- Маркер `DROPPED BY COMPRESSOR` (Фаза 1) — переписан, аналогично
- `cache_hint` в render_markdown для truncated/dropped — переписан,
  упоминание кэша убрано
- Docstring файла актуализирован под v10: явное упоминание принципа
  инкапсуляции в шапке

**2. roo-modes/custom_modes.yaml:**

- В `research-search-subagent` блок про `compressor_status` —
  переписан: убрано «raw content stays in cache», добавлена правильная
  инструкция про повторный fetch
- HARD RULES `research-search-subagent`: убран пункт про чтение
  cache path через read_file, заменён на правильный про повторный fetch

**3. Документация:**

- README корневой: переписан раздел «Кэш всегда на диске» на
  «Инкапсуляция: как достать детали из обрезанного fetch». Раздел
  «Кэш» в технической секции переименован в «Внутренний кэш» с явным
  упоминанием что модель про него ничего не знает
- README parallel-web-invoke-mcp: убраны строки `**cache: <path>**`
  из примеров вывода, переписан абзац про чтение кэша моделью

### Что НЕ менялось

- API тула — `{type: 'search', query: '...'} | {type: 'url', url: '...'}`
  — был и остаётся **чистым**. Никаких новых полей, никаких новых
  типов items не добавлено
- Кэш как механизм — остаётся на диске в `%TEMP%`. Изменился только
  его статус: теперь это **полностью внутренняя** реализация тула,
  никто кроме тула в него не лезет
- Каскад сжатия — работает как в v9, ничего не трогалось
- Все остальные режимы (orchestrator, managers, part-writer и т.д.) —
  без изменений

### Замена документации: 35B → 27B

Также во всей документации заменены упоминания Qwen3.6-35B / Q5_K_XL
на актуальную конфигурацию **Qwen3.6-27B Q4_K_XL** (`unsloth/Qwen3.6-27B-GGUF`,
`Qwen3.6-27B-UD-Q4_K_XL.gguf`, около 17 GB). 35B/Q5 — это была устаревшая
формулировка из шаблона README времён v6-v7; реальный стек давно
работает на 27B Q4 (переход был осознанным из-за нестабильности Q5+8bit
KV-cache на длинной дистанции, см. UPGRADE-PLAN-v8.md).

### Изменённые файлы

- `parallel-web-invoke-mcp/parallel_web_invoke_tool.py` — 6 точечных
  правок (TOOL_DESCRIPTION, render_markdown, маркер DELETED, маркер
  DROPPED, cache_hint, docstring шапки)
- `parallel-web-invoke-mcp/README.md` — версия v9 → v10, переписан
  блок про кэш, убраны cache: строки из примеров
- `roo-modes/custom_modes.yaml` — переписаны 2 блока в
  `research-search-subagent` (compressor_status описание + HARD RULES)
- `README.md` (корневой) — шапка v10, переписан блок про кэш,
  замены 35B → 27B
- `CHANGELOG.md` — этот блок

## v9 — 2026-05-22 (search-manager + report-manager + part-writer + merge-mcp)

Закрытие v8, переход на v9. Большая архитектурная смена, поэтому
новая мажорная версия.

После прогона по фотонным чипам выяснилось две вещи:
1. **Оркестратор накапливал ~95K токенов контекста** (74% от 128K окна)
   при 14 search-subagent'ах. Каждый возврат subtask приносил ~3-5K
   токенов summary + environment_details. Близко к overflow.
2. **Final-writer не успевал** написать большой финальный отчёт за
   5-минутный таймаут Roo (issue #7366 — захардкоженный body timeout в
   OpenAI SDK/undici). Приходилось вручную просить модель сократить ответ,
   чтобы она успела закончить его до таймаута.

Решение — **архитектурный рефактор** с двумя новыми manager-режимами,
одним новым part-writer'ом и новым MCP-сервером для алгоритмической
сборки финала.

### Новый MCP-сервер: merge-mcp

`merge-mcp/merge_files_tool.py` — отдельный MCP с одним tool
`merge_files`. Алгоритмически склеивает текстовые файлы в один. **Без
LLM.** Используется оркестратором для сборки финального отчёта из частей.

Авто-коррекции: невалидные Windows-символы заменяет на `_`, генерит имя
если не задано, добавляет `.md` если расширения нет, пропускает
несуществующие файлы с warning'ом. Возвращает результат + warnings/notes
в JSON. 42 unit-теста.

### Новые режимы

**`research-search-manager`** — изолирующая прослойка между orchestrator
и search-subagent'ами. Собирает все per-subtopic summaries в свой
контекст и возвращает оркестратору ОДИН компактный итог (<1500 токенов:
список файлов + pass/fail counts). Это убирает накопление 50-70K
токенов в контексте оркестратора.

**`research-report-manager`** — заменяет старый `research-final-writer`.
Читает все batch и slice файлы, пишет `_report_plan.md` с N частями
(каждая часть = логическая секция отчёта, 3-5 буллетов описания, не по
токенам, а по теме). Делегирует **N part-writer'ов** последовательно,
каждый пишет ОДНУ часть в `final-parts/part-NN-*.md`. Возвращает
оркестратору список созданных файлов в порядке для merge.

**`research-part-writer`** — новый режим. Пишет одну часть финального
отчёта. **HARD CEILING: 10,000 токенов**, target 7K. Это укладывается в
5-минутный таймаут Roo (на 50 t/s = ~3.5 минут на 10K output). Читает
все batch+slice заново (в каждой подзадаче чистый контекст) + получает
весь report plan чтобы не дублировать соседние части. Полирует inline
как пишет, без отдельного шага полировки.

### Удалены режимы

**`research-final-writer`** и **`research-polish`** удалены. Их работу
теперь делают report-manager + part-writer + сам orchestrator (вызывает
merge_files и move_to_trash в финале).

### Изменения в orchestrator

- **STEP 4** переписан: одна подзадача к search-manager вместо 14
  отдельных search-subagent'ов. Оркестратор теперь имеет в контексте
  только ~15-20K токенов после search-фазы (раньше 95K).
- **STEP 7-9** переписаны под новый поток: report-manager → merge_files
  (tool call) → move_to_trash + report to user.
- **`groups`** оркестратора расширены `mcp` чтобы он мог вызывать
  merge_files и move_to_trash напрямую (раньше эту работу делал polish).

### Новая архитектура

```
orchestrator
  → search-manager
      → search-subagent × N (по одной на subtopic)
  → synthesis-manager
      → synthesizer × M (batches)
      → synthesizer × P (slices)
  → report-manager
      → part-writer × K (по одной на часть финала)
  → merge_files (tool call, без подзадачи)
  → move_to_trash (cleanup, tool call)
```

### Изменённые файлы

- **новое:** `merge-mcp/merge_files_tool.py`, `merge-mcp/smoke_test.py`,
  `merge-mcp/README.md`, `merge-mcp/requirements.txt`
- `roo-modes/custom_modes.yaml` — 10 режимов (было 9): добавлены
  search-manager, report-manager, part-writer; удалены final-writer и
  polish; orchestrator получил mcp group и обновлённые STEP'ы
- `CHANGELOG.md` — этот блок

## v8 — 2026-05-22 (внятная диагностика fetch-ошибок + обновление документации)

После прогона subtopic 6 по теме «photonic chips for LIDAR» вылезла
вторая проблема: 5 URL вернули `fetch returned None` (HTTP 403, paywall,
JS-rendered), а **на повторных fetch'ах в той же подзадаче провайдер
начал отдавать `Неполный ответ модели`** — то есть Qwen залипал в
бесконечный thinking-блок, съедал `max_tokens` на reasoning, наружу
выходил пустой ответ.

**Гипотеза**: невнятное сообщение `fetch returned None` загоняло модель
в спирали анализа («что я делаю не так, может надо параметры поменять?»).
Thinking разрастался, output не успевал начаться.

**Фикс**: внятная классификация HTTP-ошибок в `_do_primp_get` и
`fetch_one_url` с пометками для модели **«это сайт виноват, не ты»**.

### Что классифицируется

В `_do_primp_get` (sync HTTP через primp в executor):
- Таймауты, connection refused, DNS errors, SSL handshake errors,
  too many redirects, connection reset, connection aborted, decoding
  errors — каждый в человекочитаемую строку

В `fetch_one_url` (логика после HTTP-ответа):
- HTTP 4xx/5xx с расшифровкой (`Forbidden — bot detection`,
  `Not Found — page does not exist`, `Too Many Requests`, etc.)
- Пустой парс (kind=html, body вернулся но trafilatura ничего не достала
  → формулировка `JS-rendered page or paywall stub`)

### Маркеры для модели

Каждый fail теперь несёт `note: this is the SITE's fault, not yours —
try a different source`. Чтобы модель **не сомневалась** что нужно
переключаться на другой источник, а не самокопаться.

### Обновление документации

Полностью переписаны:
- **`README.md`** (корневой) — актуальное состояние v8 со всеми
  компонентами, описание каскада, гайд по установке, траблшутинг с
  упоминанием UI-настройки Network Timeout в Roo (3600 sec)
- **`parallel-web-invoke-mcp/README.md`** — детальная спецификация
  тула с диаграммой каскада, формат вывода с примерами,
  env-переменные, жёсткие лимиты

Старый README говорил про v0.2 webfetch, автосаммари жирных страниц
(а не каскад) и установку 2 venv (а у нас 4 MCP).

### Изменённые файлы

- `parallel-web-invoke-mcp/parallel_web_invoke_tool.py` — `_do_primp_get`
  возвращает `dict | str` (на ошибке — текст причины), `fetch_one_url`
  работает с новым форматом и добавляет notes про вину сайта,
  `_flatten_items_for_compressor` пробрасывает notes в body для модели
- `README.md` — полная переработка под v8
- `parallel-web-invoke-mcp/README.md` — полная переработка под v0.3
- `CHANGELOG.md` — этот блок

## v8 — 2026-05-22 (каскадное сжатие + откат жёстких потолков страниц)

После прогона по теме «фотонные чипы 2026-2030» вылез реальный баг:
один subagent, два fetch-вызова, второй — 4 жирных URL (Tom's Hardware,
arXiv с 700 references, Nature, аналитика по PsiQuantum). Суммарно ~80K
токенов в один tool_result. Наш компрессор **не сработал** (либо
недооценил размер, либо упал на JSON), вернул сырьё. Roo получил 80K
накопленных tool_results + history + system → попытался Auto-Compress
History через тот же LM Studio → история не влезла в 128K → ошибка
**Context length exceeded**. Subagent умер.

### Главный фикс — каскадное сжатие (4 фазы)

Полная переделка логики компрессии в `parallel_web_invoke_tool.py`.
Вместо одного вызова LM Studio — **каскад из 4 фаз** с гарантией что
выход тула никогда не превысит `OUTPUT_HARD_LIMIT = 30_000` токенов.

**Фаза 1 (батч-сжатие с retry и эскалацией):**
- До `COMPRESSOR_MAX_ITERATIONS = 5` попыток
- Базовый промпт `COMPRESSOR_BASE_PROMPT` + суффиксы `AGGRESSION_SUFFIXES`
  (MODERATE / AGGRESSIVE / HARD / EXTREME) накапливаются по мере неудач
- `ERROR_TO_PATCH` маппинг — после каждой конкретной ошибки JSON/схемы
  в промпт добавляется точечное правило
- `_heal_json` — автопочинка trailing commas и незакрытых скобок
  без потерь попыток
- Новый `CompressorState` dataclass держит уровень агрессии и накопленные
  patches между попытками

**Фаза 1.5 (per-item):**
- Если батч-сжатие не уложилось, частичный результат применяется к flat
  как baseline (через `apply_batch_compression`), и каскад продолжается
- `compress_single_item` — отдельный вызов LM Studio для одного жирного
  item'а с целевым размером `OUTPUT_HARD_LIMIT / N_items`
- Идёт от самого жирного к мелким, останавливается при достижении лимита

**Фаза 2 (truncate 30/30):**
- Детерминированная обрезка: 30% от начала + маркер `**CONTENT CUT
  BECAUSE TOO LONG**` + 30% от конца
- До `MAX_TRUNCATE_PASSES = 2` проходов
- Только успешные fetch-items, search-листинги не трогаются

**Фаза 3 (delete):**
- Удаляет items целиком (заменяя body на маркер `**DELETED BECAUSE TOO
  LONG**` с указанием на кэш) от самого жирного к мелким
- Гарантирует выход в `OUTPUT_HARD_LIMIT` даже в самом плохом случае

### Откат жёстких потолков страниц в `custom_modes.yaml`

В прошлой итерации (тоже v8, после прогона про фотонные чипы) я **без
согласования** напихал жёсткие потолки страниц: 8 для "one pass",
16 для "dig deep" + жёсткие лимиты вызовов. Это была отсебятина и
лечила симптом, а не корень.

Теперь, когда каскад **гарантирует** ≤30K на один вызов, лимиты страниц
вернулись к роли **мягких рекомендаций**:
- "one pass" — целиться в ~5-8 страниц
- "dig deep" — целиться в ~10-15 страниц
- Это soft targets, не hard caps; стоп по качеству, не по числу

**FINDING-IMMEDIATELY** оставлено как было — правило «после каждого
успешного fetch'а сразу пиши FINDING, до любого следующего tool-вызова»
полезно само по себе, не зависит от каскада.

### Изменённые файлы

- `parallel-web-invoke-mcp/parallel_web_invoke_tool.py` — основная
  переделка: каскад, retry, `_heal_json`, новые dataclass'ы,
  `apply_batch_compression`, `truncate_at_gills_30_30`,
  `phase_2_truncate_items`, `phase_3_delete_items`
- `roo-modes/custom_modes.yaml` — откат жёстких потолков страниц,
  упоминание гарантий каскада в HARD RULES
- `CHANGELOG.md` — этот блок

## v8 — 2026-05-21 (вторая часть: batch compressor + правка search-пункта)

После первого прогона `parallel_web_invoke` в LM Studio выявились две проблемы:

1. **`search`-пункт автоматически фетчил top-10 URL** — модель попросив 2
   search-пункта получала 20 параллельных HTTP-фетчей с 50-150K токенов
   сырья. Перебор по объёму, потеря агентности модели (она не выбирала,
   получала что дали).
2. **Per-page саммари × N жирных страниц** — N последовательных LM Studio
   вызовов на одном GPU с concurrency=1 = таймаут MCP в LM Studio
   (`MCP error -32001`).

Полная переделка:

**`search`-пункт больше НЕ фетчит автоматически.** Возвращает только
список ссылок с title + url + snippet (как старый `web_search`). Модель
сама смотрит и решает что читать отдельным `fetch`-пунктом.

**Per-page саммари заменён на batch compressor.** Если суммарный объём
всех N результатов превышает 30K токенов — тул отправляет **весь пакет
одним запросом** в LM Studio. Системный промпт-компрессор может:
- оставить пункт как есть (`status: ok`)
- выкинуть SEO-мусор (`status: dropped`, с reason)
- слить дубликаты (`status: merged_into` / `merged_with`)

Компрессор возвращает **строгий JSON** со schema-валидацией. Битый JSON
или несоответствие схеме → fallback на сырьё без сжатия с пометкой в
`# pre` блоке. На маленьких пакетах (≤30K) компрессор не зовётся вообще.

**Системный промпт компрессора на английском** (экономия токенов), описывает
формат JSON и признаки SEO-мусора (платитуды, «топ 10», листиклы без
аргументации, affiliate-ссылки).

**Поле `context` теперь опциональное.** Если передано — компрессор учитывает
при сжатии. Если нет — работает по общему смыслу.

**Таймаут LM Studio с нашей стороны поднят до 1 часа** (`LMSTUDIO_TIMEOUT_SECONDS = 3600.0`)
— компрессия большого пакета с thinking может занять 5-15 минут.

**Важно для пользователя LM Studio как MCP-host**: в `mcp.json` блок
parallel_web_invoke должен содержать `"timeout": 3600000` (мс). Дефолт
LM Studio ~60 сек, без этого поля получишь `MCP error -32001` на первом
же сжатии. Для Roo это не нужно — Roo не таймаутит MCP.

**`research-search-subagent` промпт обновлён** под новую логику:
- описание search-пункта переписано (возвращает список, не фетчит)
- паттерн «снипеты → выбор → batch fetch»
- упоминание `compressor_status` для понимания компрессии
- контекст всё ещё рекомендуется передавать, но не обязателен

### Изменённые / новые файлы

- `parallel-web-invoke-mcp/parallel_web_invoke_tool.py` — компрессор, новый
  search, новый рендер, обновлённые таймауты
- `parallel-web-invoke-mcp/README.md` — переписан под v0.2 логики
- `roo-modes/custom_modes.yaml` — search-subagent под новый формат
- `roo-modes/custom_modes_old.yaml` — без изменений (старая v7.2)

## v8 — 2026-05-21 (первая часть: parallel_web_invoke + новый search-subagent)

Большой апгрейд: добавлен **четвёртый MCP-сервер** `parallel_web_invoke` —
универсальный параллельный fetch+search с автосаммари жирных результатов через
LM Studio. Search-subagent переписан под новый тул. Старые `web_search` и
`fetch_url` остаются — используются одиночными режимами (quick/medium/deep).

**Что ОТЛОЖЕНО на следующую итерацию (всё ещё в плане UPGRADE-PLAN-v8.md):**
- Подсистема чтения больших файлов: `research-large-file-reader` (L2) +
  `research-file-scanner` (L3) с TOC-навигацией и sampling.
- PDF→MD конвертер с page-маркерами.
- Authority-tier classifier, URL-health validator, chat-template fix.

### Новое: parallel-web-invoke-mcp

MCP-сервер с одним инструментом `fetch`. Принимает массив **типизированных
пунктов** (`{type: "search", query: "..."}` или `{type: "url", url: "..."}`),
обрабатывает их **параллельно** через asyncio, возвращает один markdown с
блоками `# fetch N` / `# search N`.

Ключевые свойства:
- **До 5 пунктов на вызов**, до 10 URL на каждый search-пункт (конструктивные
  потолки в коде).
- **Глобальный семафор** на одновременные HTTP — 10 запросов в полёте максимум,
  модель про это не знает и про это не думает.
- **Автосаммари**: если суммарный инлайн-ответ > 30K токенов (порог
  настраивается через env), самые большие пункты саммаризируются отдельным
  вызовом к LM Studio. Тул сам определяет активную модель через `GET /v1/models`.
  Thinking ВСЕГДА включён (без него Qwen 27B плывёт). Параметры: `temp 0.6`,
  `top_p 0.95`, `top_k 20`, `presence_penalty 1.5`, `max_tokens 2500`.
- **Контекст саммари** — короткая строка от субагента (вид
  `"sub-topic: X, looking for: Y"`), передаётся в каждом вызове.
- **Сырьё всегда на диске** в `%TEMP%/parallel_web_invoke_cache/<hash>.md`
  плюс `.meta.json` с временем фетча. В tool-результате — указатель на файл.
- **Дедупликация по URL хешу** + TTL 1 час: повторный fetch свежего URL
  отдаёт кэш без сетевого запроса.
- **Обрезка у гланд**: если контент > 110K токенов (не помещается в 128K окно
  Qwen с учётом thinking + ответа), середина выкидывается с явным маркером.
- **DDG-гигиена**: автоматически фильтрует ad-redirect ссылки и пустые
  результаты, рекурсивно раскрывает `duckduckgo.com/l/?uddg=...` (до 3
  уровней), помечает low-value хосты (pinterest, tiktok, ...).
- **Парсеры**: HTML (trafilatura), PDF (pypdfium2), DOCX (python-docx),
  XLSX (openpyxl), text/json/markdown как есть.
- **Beep-индикатор** на Windows (`winsound.Beep`): разные тональности на
  старт большого саммари (600 Hz), завершение пункта (1000 Hz), завершение
  всего вызова (1200 Hz), ошибку (300 Hz × 2). Отключается через
  `PARALLEL_WEB_INVOKE_SOUNDS=0`.
- **Fallback при недоступности LM Studio**: сырьё уже в кэше, в tool-результате
  пометка `summary unavailable`, модель может прочитать файл напрямую.

Конфигурация (env, все опциональные):
- `PARALLEL_WEB_SUMMARY_THRESHOLD_TOKENS` — порог суммарного ответа (30000)
- `PARALLEL_WEB_MAX_HTTP_CONCURRENCY` — глобальный семафор (10)
- `PARALLEL_WEB_LMSTUDIO_ENDPOINT` — где LM Studio (http://localhost:1234/v1)
- `PARALLEL_WEB_CACHE_TTL_SECONDS` — TTL кэша (3600)
- `PARALLEL_WEB_INVOKE_SOUNDS` — beep on/off (1)

### Изменён: research-search-subagent

Промпт переписан под `parallel_web_invoke`:
- Описан новый формат вызова (массив items + обязательный context).
- Добавлен раздел **WHEN TO PARALLELIZE vs WHEN TO GO STEP-BY-STEP**: явные
  правила когда модель должна паковать N URL в один вызов, а когда идти
  по одному (зависит ли следующий от предыдущего).
- Лимиты переформулированы: 5 пунктов / 10 URL на search / 8-15 fetch-вызовов
  на субагент (вместо «20-40 tool calls» в старой версии — за счёт
  параллельности достаточно меньше).
- FINDING-дисциплина и SPECIFIC FACT TRACEABILITY — без изменений, ключевая
  часть стека.
- Упоминания `web_search` / `fetch_url` убраны из промпта search-subagent.
  Эти тулы остаются в стеке (для quick/medium/deep), но search-subagent
  их больше не использует.

### Сохранён старый custom_modes.yaml

Прошлая версия (где search-subagent использовал web_search + fetch_url) —
в файле `roo-modes/custom_modes_old.yaml` для отката, если новый тул где-то
не подойдёт.

### Не изменилось

- `recyclebin_tool.py` — без изменений с v7.2 (whitelist разрешённых
  паттернов уже включает `fetch-cache/`).
- `websearch_tool.py`, `webfetch_tool.py` — без изменений.
- `research-orchestrator`, `research-synthesis-manager`, `research-synthesizer`,
  `research-final-writer`, `research-polish` — без изменений с v7.2.
- Quick / Medium / Deep — без изменений с v4, используют старые
  `web_search` + `fetch_url`.

### Установка / обновление с v7.2

1. Развернуть новую папку MCP:
   ```
   cd <INSTALL_DIR>
   # скопировать parallel-web-invoke-mcp/ из пакета в эту папку
   cd parallel-web-invoke-mcp
   python -m venv .venv
   .\.venv\Scripts\pip install -r requirements.txt
   ```
   (Папка в пакете называется `parallel-web-invoke-mcp/`; после копирования
   оставь имя папки как есть — главное, чтобы пути в `mcp_settings.json`
   указывали туда же.)

2. В `mcp_settings.json` добавить блок:
   ```json
   "parallel_web_invoke": {
     "command": "<INSTALL_DIR>\\parallel-web-invoke-mcp\\.venv\\Scripts\\python.exe",
     "args": ["<INSTALL_DIR>\\parallel-web-invoke-mcp\\parallel_web_invoke_tool.py"],
     "alwaysAllow": ["fetch"],
     "disabled": false
   }
   ```

3. Заменить `custom_modes.yaml`. Старый автоматически сохранён рядом как
   `custom_modes_old.yaml`.

4. Reload Window в VS Code.

`install.ps1` обновлён — поднимает все 4 MCP-сервера и генерирует
полный `mcp_settings_template.json` с блоком `parallel_web_invoke`.

## v7.2 — 2026-05-20

Доводка после первого реального прогона v7:
- `recyclebin_tool.py` whitelist: `move_to_trash` отказывает на директории
  с лишними файлами (защита финального отчёта от случайного попадания в
  корзину).
- `research-final-writer` промпт усилен: критический блок про путь в начале,
  sanity-check после `write_to_file`, тройное повторение правила про
  workspace root.
- `research-synthesizer` + `research-final-writer`: анти-truncated страховка
  (читать файлы целиком, при `Showing lines X of Y` дочитывать через offset).

## v7 — 2026-05-19

Трёхуровневое дерево синтеза: orchestrator → search-subagents → synthesis-manager
→ synthesizer (BATCH/SLICE) → final-writer → polish. Real-run на 15 субтопиках
доехал. Иконка 🔥 у оркестратора.

## v6 — 2026-05-19

Иерархический синтез внутри writer (кластеры → срезы → финал), apply_diff
запрещён, английская внутренняя кухня, FINDING возвращён в субагента.

## v5 — 2026-05-16

Sub-agent архитектура: orchestrator → subagent (xN) → writer. Recyclebin MCP.

## v4 — 2026-05-13

4 меры компенсации «тупости» 27B в quick/medium/deep: ambiguity check,
Wikipedia first, SPECIFIC FACT TRACEABILITY, verification.

## v3 — 2026-05-11

websearch v0.2 (детект пустых результатов, anti-cycle), webfetch v0.3
(include_links, navigation).

## v2 — 2026-05-11

PDF/DOCX/XLSX парсинг в webfetch, детект content_type, binary handling.

## v1 — 2026-05-10

Базовый стек: websearch (DDG) + webfetch + 3 Roo research-режима.
