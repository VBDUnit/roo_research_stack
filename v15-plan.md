# План доработки Roo Research Stack v15 — slice fidelity через map-reduce

**Статус:** РЕАЛИЗОВАНО (v15 выпущен 2026-05-24).
**База:** v14 финальная.

---

## Зачем v15 нужна была

В v14 фаза синтеза работала так:

1. **Batch фаза:** synthesizer сжимает группу subtopic'ов в batch-файл (≤14K). Это **агрессивное** сжатие — теряются конкретные числа/факты ради вместимости.
2. **Slice фаза:** synthesizer в SLICE mode читает **batch-файлы** (не raw subtopic'и) и пишет cross-cutting essay.

Проблема: к моменту slice'а информация уже **дважды** сжата (subtopic → batch → slice). Конкретные доменные нюансы (типа «К140УД8Б Uсм<2 мВ для прецизионной модификации») становятся общими фразами.

Это **видно прямо в инструкции v14 synthesizer**:
> «Read the batch-*.md files in the working folder (the compact batch files — NOT the raw subtopic files).»

Пользователь правильно заметил — slice'ы должны опираться на raw subtopic'и, не на batches.

---

## Что v15 сделал

Slice фаза переписана на **map-reduce** архитектуру с двумя новыми режимами.

### Новый режим 1: research-slice-extractor

**Уровень 2** (рядом с synthesizer).

**Получает:**
- slice theme
- путь к ОДНОМУ subtopic-файлу
- путь к общему extracts-файлу `slice-extracts-<theme>.md`

**Делает:**
1. Читает subtopic-файл в FULL
2. Читает существующий extracts-файл (если есть)
3. Извлекает ИЗ subtopic'а только релевантное теме (числа, факты, [URL] цитаты, Cross-source Notes если касаются)
4. Если ничего релевантного — пишет однострочную метку
5. Дописывает свой блок к extracts (старое + новое = write_to_file полным файлом)

**Чистый контекст:** ОДИН subtopic + slice theme, без других subtopic'ов. Локально, без шансов залипания.

### Новый режим 2: research-slice-writer

**Уровень 2**.

**Получает:**
- slice theme
- путь к pre-filtered extracts-файлу
- путь к финальному slice-файлу

**Делает:**
1. Читает только extracts (не raw subtopic'и)
2. Пишет slice essay 400-700 слов (hard ceiling 1000)
3. Сохраняет [URL] цитаты из extracts
4. Обрабатывает Cross-source Notes явно (контрадикции/GPM/ВАЖНО)

**Чистый контекст:** только pre-filtered extracts. Меньше шума, проще писать.

### Обновлённый synthesis-manager

Был два STEP'а (batches, slices). Стал три STEP'а:

```
STEP 1 — BATCH FOLDS (M synthesizer BATCH подзадач, как раньше)
STEP 2 — SLICE EXTRACTS (P × N slice-extractor подзадач)
STEP 3 — SLICE WRITES (P slice-writer подзадач)
STEP 4 — RETURN
```

**Важно:** STEP 2 и STEP 3 **interleaved** — для каждого slice сначала ВСЕ N extractor'ов, потом writer для этого slice, потом следующий slice. Это локализует работу по slice.

### Обновлённый synthesizer

SLICE mode **удалён**. Synthesizer теперь делает только BATCH. При получении SLICE сообщения возвращает аккуратную ошибку «mode removed in v15+, use research-slice-writer».

### Обновлённый orchestrator

Дерево делегации обновлено до v15 с упоминанием slice-extractor/slice-writer.

---

## Стоимость

**v14 slice phase:** P подзадач (P = число slice'ов).
**v15 slice phase:** P × (N+1) подзадач (N = число subtopic'ов).

Для типичной темы 12 subtopic'ов × 4 slice'а: было 4 подзадачи, стало **52 подзадачи**. Каждая короткая:
- extractor: 1-2 минуты (читает один subtopic, append'ит в extracts)
- writer: 2-3 минуты (читает extracts, пишет slice)

Полная slice-фаза: **~50-80 минут** вместо ~10-15 в v14. Дороже по времени, но качество **существенно** выше.

---

## Что v15 НЕ делает

**Не трогает batches.** Они остаются как промежуточный слой агрегации Cross-source Notes от collision-finder/gpm-detector. Доступны report-manager'у при необходимости. Просто **не используются** напрямую slice'ами.

**Не вносит другие правки.** Decision Forcing для детекторов, Stability formalised блоков, Plausibility/Citogenesis check — это **v16** (отдельный план в `v16-plan.md`). v15 — только slice fidelity, чистая архитектурная правка одной фазы.

---

## Архитектура v15 — 17 режимов

| Уровень | Режимы |
|---|---|
| 0 | research-orchestrator |
| 1 | glossary-builder, search-manager, synthesis-manager, report-manager |
| 2 | search-subagent, synthesizer (BATCH only), **slice-extractor**, **slice-writer**, part-writer |
| 3 | collision-finder |
| 3b | gpm-detector |
| 4 | conflict-resolver, light-resolver |

Также: research-quick, research-medium, research-deep.

---

## Метрики успеха

После первого live-прогона v15 на любой research-теме:

1. **Slice'ы богаче деталями.** Можно сравнить slice'ы v14 и v15 по той же теме — v15 должны содержать конкретные числа/факты вместо общих фраз
2. **Все extractor'ы и writer'ы завершаются без залипаний.** Каждая подзадача в чистом локальном контексте — нет шансов reasoning loop'ов
3. **Cross-source Notes доезжают до slice'ов** — extractor копирует их verbatim, writer обрабатывает явно
4. **Финальный отчёт** в slice-секциях содержит специфические факты с [URL] цитатами

---

## Связанные планы

- `v16-plan.md` — следующий план, поведенческие правки (Decision Forcing в детекторах, Stability formalised блоков в search-subagent, Plausibility self-check, Citogenesis check для uncontested errors)
