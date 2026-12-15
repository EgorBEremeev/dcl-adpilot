---
name: adpilot-listing-write
description: Генерация и обновление рыночно- и канально-адаптированных объявлений (`channel_listings` / `Channel_Listing`, DCL-операция `WRITE`) строго read-only к товарным атрибутам и `base_content` — в одиночном и пакетном (`adpilot-inventory-cli batch plan` + `run_workflow`) режимах.
metadata:
  short-description: Канальные объявления Channel_Listing (WRITE)
---

# Канальные объявления (`WRITE Entity('Channel_Listing')`)

Навык реализует DCL-операцию `WRITE Entity('Channel_Listing')` (`ad-pilot/operations/write/1.0`): переводит факты из `Item_Record` в продающий текст объявления под конкретный язык, регион и площадку (или перечень площадок) в секции `channel_listings.<listing_key>`.

---

## Жёсткие правила исполнения (обязательно!)

1. **Строго Read-Only к товарным атрибутам, `draft_record` и `base_content`:** ЗАПРЕЩЕНО менять товарные атрибуты карточки, `draft_record` и канонический `base_content`.
2. **Приоритет параметров пользователя и агентская память (`config.default_listing`):**
   - Явные параметры из запроса пользователя (`lang`, `region`, `channel_context`, `listing_key`, условия доставки/передачи) **всегда имеют безусловный приоритет**.
   - Если пользователь не указал параметры рынка/площадок в текущем запросе, проверь `<catalog_root>/attributes.listing.yaml::config.default_listing` и используй эти значения по умолчанию.
   - Если пользователь просит запомнить новые настройки по умолчанию для этого каталога — обнови `config.default_listing` через `adpilot-inventory-cli config set-default-listing ...`.
   - Если `listing_key` не задан явно, формируй детерминированный слаг из языка и площадок (например, `bg_olx_bazar_alo` для `lang="bg"`, `channel_context="OLX.bg, Bazar.bg, ALO.bg"`).
3. **Только глобальная CLI-команда `adpilot-inventory-cli`:** используй `batch plan`, `item patch-section`, `config set-default-listing`.
4. **Временный план батча — только в `$env:TEMP`:** передавай `--out "$env:TEMP\adpilot_write_plan.json"` и удаляй файл после завершения.
5. **Без поллинга `run_workflow`:** после вызова `run_workflow` НЕ вызывай `manage_task` в цикле — заверши ход и дождись системного уведомления.
6. **Форматирование под канал и закрытый мир:** не выдумывай факты; для OLX.bg, bazar.bg и ALO.bg полностью опускай теги `<br>` (используй физические переносы строк YAML в блоке `|`).

---

## Источники данных

1. `<part_id>.yaml` — `base_content` (если есть), заполненные товарные атрибуты и `draft_record`.
2. `<catalog_root>/attributes.listing.yaml` — описание структуры `channel_listings` и опциональный `config.default_listing`.
3. `<category_dir>/category_fingerprint.md` (если существует) — рыночный контекст категории.
4. Памятка методики и примеры: [references/channel-listing-guide.md](references/channel-listing-guide.md).

---

## Режим 1: Одиночный товар

1. Определи эффективные параметры: `(lang, region, channel_context, listing_key, deal_terms)` из запроса пользователя; недостающие возьми из `<catalog_root>/attributes.listing.yaml::config.default_listing` (при отсутствии `listing_key` вычисли слаг `<lang>_<channel_slug>`).
2. Прочитай памятку [references/channel-listing-guide.md](references/channel-listing-guide.md), `<part_id>.yaml` и `<category_dir>/category_fingerprint.md`.
3. Сформируй `{title, description}` строго по подтверждённым фактам карточки и правилам канала из памятки. В `x-content-meta` укажи `{lang, region, channel_context, updated_at}`; **НЕ записывай** тир-алиасы (`"inherit"`, `"flash"`, `"flash_lite"`, `"pro"`) в `model_id` — просто опусти `model_id` (или передай конкретный ID через `--model-id` при запуске вне Antigravity/Codex), а `adpilot-inventory-cli item patch-section` подставит фактический `model_id` из телеметрии сессии.
4. Запиши запись в `channel_listings.<listing_key>` безопасно через `adpilot-inventory-cli item patch-section` (включая `x-content-meta` и заглушки `platform_category_id: null`, `ad_id: null`, `listing_status: "draft"`, `published_at: null`):
   ```powershell
   $payload | Set-Content "$env:TEMP\listing_entry.json" -Encoding UTF8
   adpilot-inventory-cli item patch-section --file "<ПУТЬ_К_ITEM_YAML>" --section channel_listings --entry-key "<listing_key>" --payload-file "$env:TEMP\listing_entry.json"
   Remove-Item "$env:TEMP\listing_entry.json" -Force
   ```

---

## Режим 2: Пакетный прогон (`adpilot-inventory-cli batch plan` + `run_workflow`)

### Шаг 1. Нарезка батча из корня каталога
```powershell
Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
adpilot-inventory-cli batch plan --branch <CATEGORY_ID|ALL> --operation write --mode <missing|all> [--listing-key "<listing_key>"] [--filter "<GLOB>"] --out "$env:TEMP\adpilot_write_plan.json"
Pop-Location
```

### Шаг 2. Запуск `run_workflow`
Вызови готовый скрипт [scripts/run_write_listing_batch.py](scripts/run_write_listing_batch.py):
```python
run_workflow(
    ScriptPath="c:/git/dcl-adpilot/.agents/skills/adpilot-listing-write/scripts/run_write_listing_batch.py",
    Description="Batch WRITE channel_listings for <CATEGORY_ID>",
    Args={
        "plan_path": "<ПОЛНЫЙ_ПУТЬ_К_%TEMP%/adpilot_write_plan.json>",
        "reference_path": "c:/git/dcl-adpilot/.agents/skills/adpilot-listing-write/references/channel-listing-guide.md",
        "model_tier": "inherit",  # или явно запрошенный тир: flash / flash_lite / pro
        "concurrency": 4,
        # Опциональная композиция с навыком /codex (OpenAI Codex):
        # "backend": "codex",      # по умолчанию "antigravity"
        # "codex_model": "<model_id>",   # опционально; иначе модель по умолчанию из /codex
        # "codex_effort": "<effort>",    # опционально; иначе defaultEffort из /codex (policy.json)
        # "codex_ws_url": "<wsUrl>",     # общий WS-сервер, запущенный средствами /codex
        # Опциональные overrides (перекрывают config.default_listing):
        # "lang": "bg",
        # "region": "Bulgaria",
        # "channel_context": "OLX.bg, Bazar.bg, ALO.bg",
        # "listing_key": "bg_olx_bazar_alo",
        # "deal_terms": "Само лично предаване",
    },
)
```
Фактический `model_id` (и опционально `model_tier` / `reasoning_effort`) определяется скриптом детерминированно из телеметрии воркера (для Codex — из JSON-ответа `codex-companion.mjs`). При `backend="codex"` и `concurrency > 1` агент предварительно поднимает общий `server-serve` daemon (`IsDaemon: true`) средствами `/codex` (`codex-plugin-agy/skills/codex/SKILL.md`, раздел 4), передаёт его `wsUrl` в `codex_ws_url`, а по завершении `run_workflow` останавливает сервер через `server-stop` + `manage_task(Action="kill")`. По завершении батча статистика (длительность, модели, токены по карточкам) автоматически записывается в `c:/git/dcl-adpilot/observability/` (отключается аргументом `"record_observability": False`).

### Шаг 3. Очистка и отчёт
Удали `$env:TEMP\adpilot_write_plan.json` и выведи сводку из `run_workflow`.
