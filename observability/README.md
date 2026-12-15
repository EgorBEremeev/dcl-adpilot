# Контур наблюдаемости навыков AdPilot (`dcl-adpilot/observability`)

Архив Design-Time телеметрии и ресурсных метрик пакетных прогонов агентских навыков (`adpilot-catalog-*`, `adpilot-item-*`, `adpilot-listing-*`). Симметричен Runtime-архиву [C:/git/ad-pilot/gcp/observability](C:/git/ad-pilot/gcp/observability).

## Структура

```text
observability/
├── manifest.yaml                       # Единый индекс всех прогонов (version: 1, runs: [...])
├── record_run.py                       # Stdlib-совместимый модуль автозаписи из batch-скриптов
├── README.md
├── adpilot-catalog-fingerprint/        # RECONSTRUCT (category_fingerprint.md)
├── adpilot-catalog-define/             # DEFINE (attributes.yaml -> attributes.effective.yaml)
├── adpilot-item-describe/              # DESCRIBE (base_content)
└── adpilot-listing-write/              # WRITE (channel_listings)
```

## Форматы артефактов

### 1. `manifest.yaml` (индекс)
Корневые поля: `version: 1`, `runs: [...]` (сортировка от новых к старым по `captured_at`).
Каждая запись содержит сводку прогона:
- `run_id`, `skill`, `dcl_operation` (`reconstruct_v2.3`, `define_v5.0`, `describe_v1.0`, `write_v1.0`);
- `catalog_id`, `branch_id`, `include_ancestors`;
- `executor` (`codex` / `agy_workflow`), `model`, `model_tier`, `effort`, `concurrency`;
- `captured_at` (UTC ISO-8601), `duration_ms`, `outcome` (`ok` / `partial` / `failed`);
- `items_total`, `items_succeeded`, `items_failed`;
- `tokens`: `{input, cached_input, output, reasoning, total}` (или `null`, если исполнитель не отдавал токены);
- `catalog_commit`, `tags`, `file`, `notes`.

### 2. `<skill>/Run_<YYYYMMDD>_<HHMM>_<catalog_id>_<branch>_<executor>-<model>[-<effort>].json` (`skill-run.v1`)
Полный отчёт по прогону с дополнительными полями `worker_wall_ms`, `worker_cpu_ms`, `speedup`, `extra` и массивом `items[]` (подетально по каждой категории или карточке товара, **без** дублирования сырых промптов и полных текстов описаний).

## Автоматическая запись из навыков

Пакетные скрипты (`run_fingerprint_batch.py`, `run_define_batch.py`, `run_describe_batch.py`, `run_write_listing_batch.py`) после завершения батча автоматически вызывают [record_run.py](record_run.py) через общий модуль [.agents/lib/workflow_runtime.py](../.agents/lib/workflow_runtime.py) и сохраняют прогон в `observability/` (отключается аргументом `"record_observability": False`, каталог переопределяется через `"observability_dir"`).
