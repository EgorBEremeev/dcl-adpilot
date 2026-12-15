---
name: adpilot-catalog-fingerprint
description: >-
  Атомарный Design-Time навык однопроходной (one-shot) генерации рыночных отпечатков категорий (`category_fingerprint.md`, DCL Entity `Market_Context_Fingerprint`) сверху вниз по ветке или всему каталогу AdPilot с использованием `adpilot-catalog-cli batch plan` и готового `run_workflow`-скрипта.
---

# Генерация `Market_Context_Fingerprint` (`category_fingerprint.md`)

Навык реализует операцию `RECONSTRUCT Entity('Market_Context_Fingerprint')` в Design-Time как атомарный шаг моделирования каталога перед синтезом схем атрибутов (`DEFINE Entity('Attribute_Schema')` / навык `adpilot-catalog-define`).

- **Модель исполнения:** однопроходная (one-shot / single-pass) генерация без цикла ревью-контроля качества; контроль качества остаётся на стороне менеджера каталога и последующего этапа проектирования схем.
- **Порядок обхода:** строго **сверху вниз (`L1 -> L2 -> ... -> Ln`)** — отпечаток родительского узла подаётся на вход всем его дочерним узлам на следующем уровне.

---

## Жёсткие правила исполнения (обязательно!)

1. **Только глобальная CLI-команда `adpilot-catalog-cli`:** вызывай установленную команду `adpilot-catalog-cli` напрямую. **ЗАПРЕЩЕНО** запускать `cli/adpilot_catalog_cli_v2.py` через `py -3`/`python` и пересоздавать `.venv` в `cli/`.
2. **Временный файл плана — только в `$env:TEMP`:** передавай `--out "$env:TEMP\adpilot_fingerprint_plan.json"` (не оставляй `plan.json` в корне каталога) и удаляй его после завершения.
3. **Сохранение `model_tier`:** передавай `"model_tier": "inherit"`, если пользователь явно не попросил другой уровень модели.
4. **Без поллинга `run_workflow`:** после вызова `run_workflow` **НЕ** вызывай `manage_task` в цикле — заверши ход и дождись системного уведомления о завершении.

---

## Предусловия

1. В корне каталога (например, `C:\GoogleDriveCommerce\foto-inventory\catalog_family_household`) присутствуют актуальные `.adpilot_catalog.state` и предкомпилированное дерево `.adpilot_catalog.tree.json`.
   - Если `.adpilot_catalog.tree.json` отсутствует или менялись `.definitions/*.yaml`, сначала выполни синхронизацию через навык `adpilot-catalog-hierarchy` (`adpilot-catalog-cli catalog update`).
2. Прочитана памятка контракта сущности: [references/market-context-fingerprint.md](references/market-context-fingerprint.md) (соответствует `adpilot-core/entities/market_context_fingerprint_v1.0.yaml`).

---

## Пошаговый регламент

### Шаг 1. Нарезка батча через CLI (`batch plan`)

Сформируй детерминированный уровневый план генерации (`catalog-batch-plan.v1`) в PowerShell из корня каталога с выводом во временный файл `$env:TEMP\adpilot_fingerprint_plan.json`:

```powershell
Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
# Только отсутствующие файлы в выбранной ветке (по умолчанию --mode missing):
adpilot-catalog-cli batch plan --branch <CATEGORY_ID|__ROOT__|ALL> --artifact fingerprint --mode missing --out "$env:TEMP\adpilot_fingerprint_plan.json"

# С недостающими вертикальными предками от L0 до целевой ветки:
# adpilot-catalog-cli batch plan --branch <CATEGORY_ID> --artifact fingerprint --mode missing --include-ancestors --out "$env:TEMP\adpilot_fingerprint_plan.json"

# Полная перегенерация ветки:
# adpilot-catalog-cli batch plan --branch <CATEGORY_ID> --artifact fingerprint --mode all --out "$env:TEMP\adpilot_fingerprint_plan.json"
Pop-Location
```

Проверь в `$env:TEMP\adpilot_fingerprint_plan.json` блок `summary` (`total_in_branch`, `existing`, `to_generate`) и список уровней `levels[]`.

- Если `summary.to_generate == 0`, генерация не требуется (удали временный план).
- Если `summary.to_generate == 1`, допускается как запуск workflow-скрипта, так и прямая однопроходная запись одного `category_fingerprint.md` по правилам [references/market-context-fingerprint.md](references/market-context-fingerprint.md).

### Шаг 2. Оркестрация батча через готовый `run_workflow`

Используй готовый скрипт [scripts/run_fingerprint_batch.py](scripts/run_fingerprint_batch.py) через инструмент `run_workflow` с параметром `ScriptPath` (не пиши одноразовый оркестратор с нуля и **не полли** задачу после старта):

```python
run_workflow(
    ScriptPath="c:/git/dcl-adpilot/.agents/plugins/adpilot-catalog/skills/adpilot-catalog-fingerprint/scripts/run_fingerprint_batch.py",
    Description="Generate category_fingerprint.md top-down for branch <CATEGORY_ID>",
    Args={
        "plan_path": "<полный_путь_к_%TEMP%/adpilot_fingerprint_plan.json>",
        "reference_path": "c:/git/dcl-adpilot/.agents/plugins/adpilot-catalog/skills/adpilot-catalog-fingerprint/references/market-context-fingerprint.md",
        "model_tier": "inherit",
        "concurrency": 4,
        # Опциональная композиция с навыком /codex (OpenAI Codex):
        # "backend": "codex",      # по умолчанию "antigravity"
        # "codex_model": "<model_id>",   # опционально; иначе модель по умолчанию из /codex
        # "codex_effort": "<effort>",    # опционально; иначе defaultEffort из /codex (policy.json)
        # "codex_ws_url": "<wsUrl>",     # общий WS-сервер, запущенный средствами /codex
    },
)
```

Скрипт:
1. Валидирует `schema_version == "catalog-batch-plan.v1"`.
2. Выполняет уровни `levels[]` последовательно через `pipeline` (`L1`, затем `L2`, ...), чтобы родительский `category_fingerprint.md` гарантированно существовал на диске до старта дочернего уровня.
3. Внутри каждого уровня запускает чанки по `concurrency` воркеров через `parallel(...)` (или через `codex-companion.mjs` при `backend="codex"`), передавая каждому воркеру метаданные узла (`ancestors`, `siblings`, `name_ru`, `name_en`, `description_ru`) и содержимое `category_fingerprint.md` прямого родителя. При `backend="codex"` и `concurrency > 1` вызывающий агент предварительно активирует `/codex` (`codex-plugin-agy/skills/codex/SKILL.md`, раздел 4), запускает `server-serve` в daemon-режиме (`IsDaemon: true`), передаёт его `wsUrl` в `codex_ws_url`, а по завершении `run_workflow` останавливает сервер через `server-stop` + `manage_task(Action="kill")`.
4. Сохраняет каждый результат в `target_file` в кодировке UTF-8 без BOM (предварительно снимая случайные внешние ```markdown-обёртки).
5. Автоматически записывает статистику прогона (длительность, модели, токены по узлам) в `c:/git/dcl-adpilot/observability/` (отключается аргументом `"record_observability": False`).

### Шаг 3. Завершение и гигиена

1. Удали временный файл плана (`Remove-Item "$env:TEMP\adpilot_fingerprint_plan.json" -Force`) и убедись, что в корне каталога не осталось `fingerprint_plan.json`.
2. Убедись по логу и выводу `run_workflow`, что `total_generated` совпадает с `summary.to_generate`.
3. Проверь выборочно созданные `category_fingerprint.md` на отсутствие запрещённых терминов («Атрибут», «Схема», «Поле») и передай ветку в навык `adpilot-catalog-define` для генерации `attributes.yaml`.

---

## Композиционность и режимы агента

- Навык комбинируется в конвейер `adpilot-catalog-hierarchy` → `adpilot-catalog-fingerprint` → `adpilot-catalog-define` (`DEFINE Entity('Attribute_Schema')`).
- При работе в мультиагентных сессиях (`/swarm` или `/teamwork`) координатор может использовать этот же `fingerprint_plan.json` от `adpilot-catalog-cli batch plan` для распределения подузлов уровня между воркерами с сохранением барьера синхронизации между уровнями.
