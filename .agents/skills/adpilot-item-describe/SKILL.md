---
name: adpilot-item-describe
description: Генерация и обновление канонических базовых заголовков и описаний мастер-карточек товаров (`base_content` в `Item_Record`, DCL-операция `DESCRIBE`) строго read-only к товарным атрибутам — в одиночном и пакетном (`adpilot-inventory-cli batch plan` + `run_workflow`) режимах.
metadata:
  short-description: Базовые описания Item_Record (DESCRIBE)
---

# Мастер-описания карточки товара (`DESCRIBE Entity('Item_Record')`)

Навык реализует DCL-операцию `DESCRIBE Entity('Item_Record')` (`ad-pilot/operations/describe/1.0`): формирует нейтральные фактологичные заголовки и описания мастер-карточки в `base_content.<lang>` на всех базовых языках каталога строго без изменения товарных атрибутов.

---

## Жёсткие правила исполнения (обязательно!)

1. **Строго Read-Only к товарным атрибутам и `draft_record`:** ЗАПРЕЩЕНО добавлять, удалять, переименовывать или изменять товарные атрибуты карточки и `draft_record`. Если в `draft_record` есть подтверждённые факты, отсутствующие в полях схемы, включи их в текст `base_content`, но не редактируй атрибуты (для дозаполнения полей схемы есть отдельный опциональный навык `adpilot-item-audit`).
2. **Только глобальная CLI-команда `adpilot-inventory-cli`:** для планирования батчей и безопасной записи `base_content` используй установленную команду `adpilot-inventory-cli` (`batch plan`, `item patch-section`).
3. **Временный план батча — только в `$env:TEMP`:** передавай `--out "$env:TEMP\adpilot_describe_plan.json"` и удаляй файл после завершения.
4. **Без поллинга `run_workflow`:** после вызова `run_workflow` НЕ вызывай `manage_task` в цикле — заверши ход и дождись системного уведомления.
5. **Закрытый мир и нейтральность канала:** опирайся только на факты карточки (`<part_id>.yaml`, `draft_record`) и терминологию `category_fingerprint.md`; не используй HTML (`<strong>`, `<br>`) и рыночные строки доставки/торга.

---

## Источники данных

1. `<part_id>.yaml` — заполненные товарные атрибуты и `draft_record` (включая детали вне схемы: реставрация, комплектность, особенности состояния).
2. `<catalog_root>/attributes.inventory.yaml` — декларативный список базовых языков каталога `config.base_languages` (например, `[ru, en]`).
3. `<category_dir>/attributes.effective.yaml` (fallback `attributes.yaml`) — схема для точного понимания смысла и единиц измерения полей.
4. `<category_dir>/category_fingerprint.md` (если существует) — терминология категории.
5. Памятка методики составления: [references/item-describe-guide.md](references/item-describe-guide.md).

---

## Режим 1: Одиночный товар

Используй, когда пользователь указал конкретный `<part_id>.yaml` или файл карточки:

1. Прочитай памятку [references/item-describe-guide.md](references/item-describe-guide.md), `<catalog_root>/attributes.inventory.yaml` (возьми `config.base_languages`), `<part_id>.yaml` и файлы категории (`attributes.effective.yaml`, `category_fingerprint.md`).
2. Если пользователь явно не ограничил языки, генерируй `base_content` для **каждого** языка из `config.base_languages`.
3. Для каждого языка сформируй `{title, description, x-content-meta}` (`x-content-meta`: `lang`, `updated_at`, `source_stage: "describe"`). **НЕ указывай и НЕ выдумывай** в `model_id` тир-алиасы (`"inherit"`, `"flash"`, `"flash_lite"`, `"pro"`) — просто опусти `model_id` (или передай реальный ID через `--model-id` только вне Antigravity/Codex): `adpilot-inventory-cli item patch-section` детерминированно определит фактический `model_id` по телеметрии активной сессии.
4. Запиши каждую языковую запись безопасно через `adpilot-inventory-cli item patch-section` (передавая JSON через временный файл в `$env:TEMP` и удаляя его после записи), чтобы сохранить все остальные поля карточки и многострочный YAML `|`:
   ```powershell
   $payload | Set-Content "$env:TEMP\desc_entry.json" -Encoding UTF8
   adpilot-inventory-cli item patch-section --file "<ПУТЬ_К_ITEM_YAML>" --section base_content --entry-key "<lang>" --payload-file "$env:TEMP\desc_entry.json"
   Remove-Item "$env:TEMP\desc_entry.json" -Force
   ```

---

## Режим 2: Пакетный прогон (`adpilot-inventory-cli batch plan` + `run_workflow`)

Используй, когда нужно описать ветку, весь каталог или отфильтрованную выборку товаров:

### Шаг 1. Нарезка батча из корня каталога
```powershell
Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
adpilot-inventory-cli batch plan --branch <CATEGORY_ID|ALL> --operation describe --mode <missing|all> [--filter "<GLOB>"] --out "$env:TEMP\adpilot_describe_plan.json"
Pop-Location
```
Проверь `summary.selected` в `$env:TEMP\adpilot_describe_plan.json`. Если `selected == 0`, удали временный план и сообщи пользователю.

### Шаг 2. Запуск `run_workflow`
Вызови готовый скрипт [scripts/run_describe_batch.py](scripts/run_describe_batch.py):
```python
run_workflow(
    ScriptPath="c:/git/dcl-adpilot/.agents/skills/adpilot-item-describe/scripts/run_describe_batch.py",
    Description="Batch DESCRIBE base_content for <CATEGORY_ID>",
    Args={
        "plan_path": "<ПОЛНЫЙ_ПУТЬ_К_%TEMP%/adpilot_describe_plan.json>",
        "reference_path": "c:/git/dcl-adpilot/.agents/skills/adpilot-item-describe/references/item-describe-guide.md",
        "model_tier": "inherit",  # или явно запрошенный тир: flash / flash_lite / pro
        "concurrency": 4,
        # Опциональная композиция с навыком /codex (OpenAI Codex):
        # "backend": "codex",      # по умолчанию "antigravity"
        # "codex_model": "<model_id>",   # опционально; иначе модель по умолчанию из /codex
        # "codex_effort": "<effort>",    # опционально; иначе defaultEffort из /codex (policy.json)
        # "codex_ws_url": "<wsUrl>",     # общий WS-сервер, запущенный средствами /codex
    },
)
```
Фактический `model_id` (и опционально `model_tier` / `reasoning_effort`) определяется скриптом детерминированно из телеметрии воркера (для Codex — из JSON-ответа `codex-companion.mjs`). При `backend="codex"` и `concurrency > 1` агент предварительно поднимает общий `server-serve` daemon (`IsDaemon: true`) средствами `/codex` (`codex-plugin-agy/skills/codex/SKILL.md`, раздел 4), передаёт его `wsUrl` в `codex_ws_url`, а по завершении `run_workflow` останавливает сервер через `server-stop` + `manage_task(Action="kill")`. По завершении батча статистика (длительность, модели, токены по карточкам) автоматически записывается в `c:/git/dcl-adpilot/observability/` (отключается аргументом `"record_observability": False`).

### Шаг 3. Очистка и отчёт
Удали `$env:TEMP\adpilot_describe_plan.json` и выведи сводку из `run_workflow` (`total_items`, `succeeded`, `failed`, время выполнения, путь в `observability`).
