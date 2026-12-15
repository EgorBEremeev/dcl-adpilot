---
name: adpilot-catalog-define
description: >-
  Атомарный Design-Time навык однопроходной композиционной генерации дифференциальных схем атрибутов (`attributes.yaml` в формате `attribute-overlay.v1`, DCL Entity `Attribute_Schema`, контракт `define_v5.0`) сверху вниз и компиляции эффективных листовых схем (`attributes.effective.yaml`) по ветке или всему каталогу AdPilot поверх готовых `category_fingerprint.md`.
---

# Композиционная генерация `Attribute_Schema` (`attributes.yaml` → `attributes.effective.yaml`)

Навык реализует Design-Time операцию `DEFINE Entity('Attribute_Schema') FROM Entity('Market_Context_Fingerprint'), Parent_Effective_Schema USING AXES_MODEL` (контракт `define_v5.0`) сверху вниз по уровням иерархии на сильной модели (`pro`) с последующей детерминированной компиляцией эффективных схем на листьях (`adpilot-catalog-cli schemas compile`) и проверкой качества (`adpilot-catalog-cli schemas audit`).

---

## Жёсткие правила исполнения (обязательно!)

1. **Только глобальная CLI-команда `adpilot-catalog-cli`:** вызывай установленную команду `adpilot-catalog-cli` напрямую (`batch plan`, `schemas compile`, `schemas audit`, `schemas resolve`, `catalog update`). **ЗАПРЕЩЕНО** запускать `cli/adpilot_catalog_cli_v2.py` через `py -3`/`python` и трогать `.venv` в `cli/`.
2. **Временный файл плана — только в `$env:TEMP`:** передавай `--out "$env:TEMP\adpilot_define_plan.json"` (никогда не сохраняй `plan.json` внутри директории каталога) и удаляй его после завершения.
3. **Целевой `model_tier` — `"pro"`:** по умолчанию передавай в `Args` значение `"model_tier": "pro"`, если пользователь явно не попросил более лёгкую модель.
4. **Без поллинга `run_workflow`:** после вызова `run_workflow` **НЕ** вызывай `manage_task` в цикле — заверши ход (не вызывая больше инструментов) и дождись системного уведомления о завершении.

---

## Предусловия

1. В корне каталога (например, `C:\GoogleDriveCommerce\foto-inventory\catalog_family_household`) присутствуют актуальные `.adpilot_catalog.state` и `.adpilot_catalog.tree.json`.
   - При изменениях `.definitions/*.yaml` сначала выполни `adpilot-catalog-cli catalog update`.
2. Рекомендуется наличие конституции корня каталога (`<root>/category_fingerprint.md` и `<root>/attributes.yaml` в формате `attribute-overlay.v1`).
3. Для всех целевых узлов ветки (и предков при `--include-ancestors`) уже сгенерированы `category_fingerprint.md` (через `adpilot-catalog-fingerprint`).
   - Если у части узлов отпечаток отсутствует, `batch plan` предупредит о `missing_fingerprint > 0`, а `run_define_batch.py` остановится до старта воркеров с перечнем недостающих категорий.
4. Прочитана памятка регламента синтеза: [references/attribute-schema-define.md](references/attribute-schema-define.md) (соответствует `ad-pilot/operations/define/5.0` и `ad-pilot/entities/attribute_schema/1.0`).

---

## Пошаговый регламент

### Шаг 1. Нарезка батча через CLI (`batch plan`)

Перейди в корень каталога и сформируй поуровневый план сверху вниз (`--include-ancestors` добавляет недостающую вертикальную цепочку `L0 -> L1 -> ...` перед целевой веткой):

```powershell
Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
# Только отсутствующие дельты в ветке и её вертикальной цепочке предков:
adpilot-catalog-cli batch plan --branch <CATEGORY_ID|__ROOT__|ALL> --artifact attributes --mode missing --include-ancestors --out "$env:TEMP\adpilot_define_plan.json"

# Полная перегенерация выбранной ветки (при готовых предках):
# adpilot-catalog-cli batch plan --branch <CATEGORY_ID> --artifact attributes --mode all --out "$env:TEMP\adpilot_define_plan.json"

# Полная перегенерация вместе с вертикальной цепочкой предков от L0:
# adpilot-catalog-cli batch plan --branch <CATEGORY_ID> --artifact attributes --mode all --include-ancestors --out "$env:TEMP\adpilot_define_plan.json"
Pop-Location
```

Проверь в `$env:TEMP\adpilot_define_plan.json` блок `summary` (`total_in_branch`, `existing`, `to_generate`, `missing_fingerprint`).
- Если `summary.to_generate == 0`, генерация дельт не требуется — при необходимости запусти только `adpilot-catalog-cli schemas compile --branch <CATEGORY_ID>` и удали временный план.
- Если `summary.missing_fingerprint > 0`, сначала сгенерируй недостающие `category_fingerprint.md` через `adpilot-catalog-fingerprint`.

### Шаг 2. Запуск готового `run_workflow`

Вызови готовый скрипт [scripts/run_define_batch.py](scripts/run_define_batch.py) через `run_workflow` с `ScriptPath` (не пиши одноразовый скрипт с нуля и **не полли** задачу после старта):

```python
run_workflow(
    ScriptPath="c:/git/dcl-adpilot/.agents/plugins/adpilot-catalog/skills/adpilot-catalog-define/scripts/run_define_batch.py",
    Description="Generate overlay attributes.yaml top-down and compile effective schemas for <CATEGORY_ID>",
    Args={
        "plan_path": "<ПОЛНЫЙ_ПУТЬ_К_%TEMP%/adpilot_define_plan.json>",
        "reference_path": "c:/git/dcl-adpilot/.agents/plugins/adpilot-catalog/skills/adpilot-catalog-define/references/attribute-schema-define.md",
        "model_tier": "pro",
        "concurrency": 4,
        # Опциональная композиция с навыком /codex (OpenAI Codex):
        # "backend": "codex",      # по умолчанию "antigravity"
        # "codex_model": "<model_id>",   # опционально; иначе модель по умолчанию из /codex
        # "codex_effort": "<effort>",    # опционально; иначе defaultEffort из /codex (policy.json)
        # "codex_ws_url": "<wsUrl>",     # общий WS-сервер, запущенный средствами /codex
    },
)
```

Что делает скрипт автоматически:
1. Валидирует `schema_version == "catalog-batch-plan.v1"`, `artifact == "attributes"` и непустые `category_fingerprint.md` (fail-fast).
2. Последовательно по уровням `L0 -> L1 -> ... -> Ln` для каждого узла вызывает `adpilot-catalog-cli schemas resolve --category <ID> --parents-only --format json`, передаёт эффективную схему предков воркеру `define_v5.0` (через Antigravity или `codex-companion.mjs` со схемой вывода при `backend="codex"`), записывает компактную дельту `<node>/attributes.yaml` (`attribute-overlay.v1` с `unit_enum`, без ручного `{value, unit}`), и **сразу** проверяет композицию через `adpilot-catalog-cli schemas resolve --category <ID>` (при ошибке — 1 адресный retry). При `backend="codex"` и `concurrency > 1` агент предварительно поднимает общий `server-serve` daemon (`IsDaemon: true`) средствами `/codex` (`codex-plugin-agy/skills/codex/SKILL.md`, раздел 4), передаёт `wsUrl` через `codex_ws_url`, а по окончании `run_workflow` останавливает его (`server-stop` + `manage_task(Action="kill")`).
3. После прохождения всех уровней запускает `adpilot-catalog-cli schemas compile --branch <CATEGORY_ID>` для сборки `<leaf>/attributes.effective.yaml` (с развёрнутым `{value, unit}` и блоком `x-effective-meta`).
4. Автоматически записывает статистику прогона (длительность, модели, токены по узлам) в `c:/git/dcl-adpilot/observability/` (отключается аргументом `"record_observability": False`).

### Шаг 3. Аудит качества, очистка и контроль

1. Удали временный файл плана: `Remove-Item "$env:TEMP\adpilot_define_plan.json" -Force`.
2. Выполни финальный аудит ветки из корня каталога:
   ```powershell
   Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
   adpilot-catalog-cli schemas audit --branch <CATEGORY_ID|ALL>
   Pop-Location
   ```
   Убедись в отсутствии ошибок, устаревших `attributes.effective.yaml`, предупреждений о пропущенных промежуточных уровнях и немотивированных `3σ`-выбросов объёма (при `N >= 11`).
3. Выборочно проверь:
   - отсутствие дублирования унаследованных осей между предками и потомками;
   - пустые дельты (`∅`) на однородных листьях и `inherit: false` на нетаксономических ветках (запчасти/чехлы/химия);
   - корректные `attributes.effective.yaml` (с `x-effective-meta` и развёрнутыми `{value, unit}`) на листовых узлах.

---

## Композиционность

- Замыкает Design-Time конвейер моделирования каталога: `adpilot-catalog-hierarchy` → `adpilot-catalog-fingerprint` → `adpilot-catalog-define`.
- В runtime (`catalog-model-das` → `catalog-model-srv /schema` → `EXTRACT`) читаются готовые `attributes.effective.yaml` с листа (с автоматическим пропуском корневых ключей `x-*`); синхронная runtime-генерация отключена.
