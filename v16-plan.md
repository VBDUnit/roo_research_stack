# План доработки Roo Research Stack v16 — итог реализации

**Статус:** РЕАЛИЗОВАНО (v16 выпущен 2026-06-19).
**База:** v15 финальная.

---

## Зачем v16

Два независимых драйвера:

1. **Фикс архитектурного бага v15.** В v15 я заложил map-reduce slice-фазу но с критической ошибкой — все экстракторы для одного slice'а писали в **один** общий extracts-файл через read+append+rewrite. К 12-му экстрактору файл вырастал до 22K+ токенов и каждый следующий тратил контекст на чтение всего файла. Антипаттерн, противоречащий идее map-reduce. Этот пункт был открыт пользователем после первого живого прогона v15:

   > «Просто у нас смысл был не перегружать контекст. Оно щас на каждый чих *** 20к токенов из за этого.»

2. **Эмпирика v14-прогона.** В первом полноценном прогоне на тестовой теме (советские ОУ) выявилось три категории проблем которые архитектура не покрывала:
   - Зависание gpm-detector на пограничных классификациях (15+ повторений одной мысли без выхода)
   - Нестабильность `formalised:` блоков в search-subagent (на одних subtopic'ах пишет, на других забывает)
   - Uncontested errors через citogenesis (К140УД9 BIFET) и plausibility violations (К140УД7 Iвх=10 пА)

Решение — объединить в один релиз v16.

---

## Четыре блока — что v16 содержит

### Блок A — Микрофайлы slice'ов

**slice-extractor** переписан:
- НЕ читает существующий extracts-файл
- Сам формирует свой путь `<extracts_folder>/from-subtopic-NN.md`
- Пишет ТОЛЬКО свой микрофайл (~500-2000 токенов)
- Контекст extractor'а стабильно ~10K независимо от позиции в очереди

**slice-writer** переписан:
- Получает путь к **папке** extracts
- Делает `list_files` на папку, читает каждый микрофайл
- Синтезирует slice essay 400-700 слов

**synthesis-manager** обновлён — передаёт extractor'ам и writer'у путь к **папке** `slice-extracts-<NN>-<theme_slug>/`. Папка создаётся implicitly первым extractor'ом.

### Блок B — Decision Forcing в детекторах

В HARD RULES `collision-finder` и `gpm-detector`:

1. **DECISION FORCING:** для каждой пары обязателен verdict в ОДНОЙ оценке. «Pattern-noting without verdict» запрещён
2. **NO PATTERN OBSERVATIONS without classification:** «это интересно но не подходит» → стоп, разрешить как NONE/OK, идти дальше
3. **THINKING BUDGET per pair: 3 reasoning passes maximum:** не определился → выход с NONE

Это **в добавок** к v13 hardening (SINGLE PASS ONLY).

### Блок C — Stability formalised в search-subagent

**Upstream:**
- Секция `## CRITICAL — read this first (v16)` в начале customInstructions с явным требованием + примером
- HARD RULES вторым пунктом: `**FORMALISED BLOCK MANDATORY**`
- В STEP 4 — финальный самоконтроль перед `write_to_file`

**Downstream:**
- В collision-finder методичку добавлен **Step A2 — Implicit Extraction**: если formalised блоков нет — детектор сам извлекает (subject, property, value) тройки из datasheet-таблиц и прозы
- Симметрично упомянуто в gpm-detector

### Блок D — Plausibility + Citogenesis check

**В search-subagent — новый STEP 3.5 Plausibility & Citogenesis self-check:**

1. **Order of magnitude check** — разумен ли порядок величины? Универсальный механизм
2. **Category consistency check** — согласуется ли категориальное утверждение с другими индикаторами в источнике?
3. **Single-source critical claim check** → флаг `single_source_critical` + один verification fetch

**В collision-finder методичку — Step F-prime Standalone citogenesis check:** даже без противоречия, если ВСЕ источники согласны но показывают признаки копирования — флаг `single_origin_chain`.

**В part-writer — обработка флагов:** `*` для single-source critical, `**` для single-origin-chain, legend внизу части.

---

## Принцип универсальности (соблюдён)

Все правки v16 **доменно-агностичны**. Принцип: «если бы меня попросили исследовать тему о которой я ничего не знаю — это применимо?»

- Order-of-magnitude reasoning работает для финансов, истории, биологии, не только электроники
- Citogenesis detection работает для любых фактов в любых темах
- Decision Forcing — фундаментальный механизм классификации
- Formalised stability — структурная архитектура pipeline

Тестовая тема (советские ОУ) — это **тест**, не **спецификация**.

---

## Архитектура — 17 режимов (без изменений количества)

| Уровень | Режимы |
|---|---|
| 0 | research-orchestrator |
| 1 | glossary-builder, search-manager, synthesis-manager, report-manager |
| 2 | search-subagent, synthesizer (BATCH only), slice-extractor, slice-writer, part-writer |
| 3 | collision-finder |
| 3b | gpm-detector |
| 4 | conflict-resolver, light-resolver |

Плюс верхнего уровня: research-quick, research-medium, research-deep.

Все изменения v16 — в `customInstructions` существующих режимов.

---

## Стоимость

- Блок A: **уменьшает** контекст экстрактора на ~10-20K на поздних позициях
- Блок B: 0 fetch'ей, **уменьшает** время за счёт не-залипаний
- Блок C: 0 fetch'ей
- Блок D: +0-2 fetch'ей на subtopic в редких случаях

Чистый эффект — **стабильнее и качественнее** при том же или меньшем времени прогона.

---

## Замечание про реализм для 27B (от пользователя)

> «Мне кажется это [Plausibility self-check] не сработает для табуретки в 27 млрд параметров. Это ты так можешь, а оно нет. С другой стороны, чем богаты как говорится, другого варианта нет. Так что го, пробуем»

Принимается. Лечение operational через инструкции — других вариантов с маленькой моделью нет. Принципиально: модель **попытается** применить background knowledge к sanity check'у; может не справиться идеально, но **попробует**. Лучше чем сейчас.

---

## Метрики успеха

После live-прогона v16:

1. Slice-фаза стабильна — каждый extractor ~1-2 минуты независимо от позиции
2. gpm-detector не залипает — каждая подзадача ≤ 5 минут
3. formalised блоки во всех subtopic'ах стабильно
4. Citogenesis-чувствительные кейсы (К140УД9 BIFET) либо опровергаются через verification, либо помечаются флагом
5. Финальный отчёт содержит `*` и `**` маркеры с legend на OUTPUT LANGUAGE

---

## История версий

- **v8** — каскадное сжатие parallel_web_invoke
- **v9** — managers
- **v10** — improved error handling
- **v11** — напоминания про формат tool calls
- **v12** — collision-finder + gpm-detector + resolvers
- **v12.1** — hotfix orchestrator fileRegex
- **v13** — STEP 0 в resolver'ах + hardening loop'ов + debug-логирование
- **v14** — glossary-builder отдельная подзадача
- **v15** — map-reduce slice фаза
- **v16** — микрофайлы slice'ов + Decision Forcing + Stability formalised + Plausibility/Citogenesis
