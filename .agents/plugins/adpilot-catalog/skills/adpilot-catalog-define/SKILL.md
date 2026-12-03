---
name: adpilot-catalog-define
description: >-
  Атомарный Design-Time навык однопроходной генерации канонических ядер схем атрибутов (`attributes.yaml`, DCL Entity `Attribute_Schema`, контракт `define_v4.3`) сверху вниз для всех узлов ветки или листовых категорий каталога AdPilot поверх готовых `category_fingerprint.md`.
---

# Генерация `Attribute_Schema` (`attributes.yaml`)

Навык реализует Design-Time операцию `DEFINE Entity('Attribute_Schema') FROM Entity('Market_Context_Fingerprint') USING AXES_MODEL` сверху вниз по уровням иерархии (промежуточные узлы + листья по умолчанию, закладывая базу под композицию `ADPS-2.3`) на сильной модели (`pro` / `Hydrogen High`) без давления синхронного `60s` webhook SLA.

---

## Жёсткие правила исполнения (обязательно!)

1. **Только глобальная CLI-команда `adpilot-catalog-cli`:** вызывай установленную команду `adpilot-catalog-cli` напрямую. **ЗАПРЕЩЕНО** запускать `cli/adpilot_catalog_cli_v2.py` через `py -3`/`python` и пересоздавать/трогать `.venv` в `cli/`.
2. **Временный файл плана — только в `$env:TEMP`:** передавай `--out "$env:TEMP\adpilot_define_plan.json"` (никогда не сохраняй `plan.json` внутри директории каталога) и удаляй его после завершения.
3. **Целевой `model_tier` — `"pro"` (`Hydrogen High`):** по умолчанию передавай в `Args` значение `"model_tier": "pro"`, если пользователь явно не попросил более лёгкую модель.
4. **Без поллинга `run_workflow`:** после вызова `run_workflow` **НЕ** вызывай `manage_task` в цикле — заверши ход (не вызывая больше инструментов) и дождись системного уведомления о завершении.

---

## Предусловия

1. В корне каталога (например, `C:\GoogleDriveCommerce\foto-inventory\catalog_family_household`) присутствуют актуальные `.adpilot_catalog.state` и `.adpilot_catalog.tree.json`.
   - При изменениях `.definitions/*.yaml` сначала выполни `adpilot-catalog-cli update`.
2. Для всех целевых узлов ветки (и промежуточных, и листовых) уже сгенерированы `category_fingerprint.md` (через навык `adpilot-catalog-fingerprint`).
   - Если у части узлов отпечаток отсутствует, `plan-batch` предупредит о `missing_fingerprint > 0`, а `run_define_batch.py` остановится до старта воркеров с перечнем недостающих категорий.
3. Прочитана памятка регламента синтеза: [references/attribute-schema-define.md](references/attribute-schema-define.md) (соответствует `ad-pilot/operations/define/4.3` и `ad-pilot/entities/attribute_schema/1.0`).

---

## Пошаговый регламент

### Шаг 1. Нарезка батча через CLI (`plan-batch`)

Перейди в корень каталога и сформируй поуровневый план (по умолчанию `--artifact attributes` включает **все** узлы ветки — как промежуточные, так и листовые, от верхних уровней к нижним; если нужны только листья, добавь `--leaves-only`):

```powershell
Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
adpilot-catalog-cli plan-batch --branch <CATEGORY_ID|__ROOT__> --artifact attributes --mode missing --out "$env:TEMP\adpilot_define_plan.json"
# Для перегенерации всех существующих и новых узлов ветки:
# adpilot-catalog-cli plan-batch --branch <CATEGORY_ID> --artifact attributes --mode all --out "$env:TEMP\adpilot_define_plan.json"
# Для ограничения только листовыми категориями:
# adpilot-catalog-cli plan-batch --branch <CATEGORY_ID> --artifact attributes --mode missing --leaves-only --out "$env:TEMP\adpilot_define_plan.json"
Pop-Location
```

Проверь в `$env:TEMP\adpilot_define_plan.json` блок `summary` (`total_in_branch`, `existing`, `to_generate`, `missing_fingerprint`).
- Если `summary.to_generate == 0`, генерация не требуется (удали временный план и сообщи пользователю).
- Если `summary.missing_fingerprint > 0`, сначала сгенерируй недостающие `category_fingerprint.md` через `adpilot-catalog-fingerprint`.

### Шаг 2. Запуск готового `run_workflow`

Вызови готовый скрипт [scripts/run_define_batch.py](scripts/run_define_batch.py) через `run_workflow` с `ScriptPath` (не пиши одноразовый скрипт с нуля и **не полли** задачу после старта):

```python
run_workflow(
    ScriptPath="c:/git/dcl-adpilot/.agents/plugins/adpilot-catalog/skills/adpilot-catalog-define/scripts/run_define_batch.py",
    Description="Generate attributes.yaml for branch <CATEGORY_ID>",
    Args={
        "plan_path": "<ПОЛНЫЙ_ПУТЬ_К_%TEMP%/adpilot_define_plan.json>",
        "reference_path": "c:/git/dcl-adpilot/.agents/plugins/adpilot-catalog/skills/adpilot-catalog-define/references/attribute-schema-define.md",
        "model_tier": "pro",
        "concurrency": 4,
    },
)
```

Скрипт:
1. Валидирует `schema_version == "catalog-batch-plan.v1"`, `artifact == "attributes"` и наличие непустых `category_fingerprint.md` у всех узлов плана (fail-fast).
2. Запускает воркеров параллельными чанками по `concurrency`, строго соблюдая JSON Schema `AttributeDefL1/L2/L3` + `DclMeta`.
3. Детерминированно разворачивает измеримые поля с `unit_enum` в `{value, unit}` (эквивалентно `catalog-model-srv`), валидирует `x-dcl-meta` и сохраняет `attributes.yaml` в UTF-8 без BOM.

### Шаг 3. Очистка и выборочная проверка

1. Удали временный файл плана: `Remove-Item "$env:TEMP\adpilot_define_plan.json" -Force`.
2. Убедись по выводу `run_workflow`, что `total_generated` совпадает с `summary.to_generate`.
3. Выборочно проверь `1–2` сгенерированных `attributes.yaml` на наличие `x-dcl-meta`, развёрнутых `{value, unit}` (включая разделение собственного веса изделия и допустимой нагрузки `max_load`) и отсутствие мусора в каталоге.

---

## Композиционность

- Замыкает Design-Time конвейер моделирования каталога: `adpilot-catalog-hierarchy` → `adpilot-catalog-fingerprint` → `adpilot-catalog-define`.
- Сохраняемые `attributes.yaml` напрямую читаются через Google Drive (`catalog-model-das`) и преобразуются `catalog-model-srv` в `json_schema.v1` для `EXTRACT` без вызовов `RECONSTRUCT` и `DEFINE` в runtime.
