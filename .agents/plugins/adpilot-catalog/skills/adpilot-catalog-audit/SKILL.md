---
name: adpilot-catalog-audit
description: >-
  Регламент сквозного конфигурационного аудита каталога AdPilot и приведения его
  артефактов к актуальному стандарту платформы (версионированный контракт v2.0,
  манифест .adpilot_catalog.yaml, CDF, .state, .tree.json, процессные оверлеи
  Process Plane, отчёт и итоговый TODO в audit/). Не включает генерацию
  category_fingerprint.md, товарных attributes.yaml и ревизию карточек.
---

# Конфигурационный аудит и актуализация каталога AdPilot

Навык задаёт процедуру аудита конфигурационной составляющей каталога по контракту [catalog-config-contract.md](../../references/catalog-config-contract.md), согласования плана исправлений с администратором, применения изменений через `adpilot-catalog-cli` и фиксации отчёта с итоговым TODO.

**Вне скоупа по умолчанию:** генерация `category_fingerprint.md` (`adpilot-catalog-fingerprint`), генерация/компиляция товарных схем `attributes.yaml` / `attributes.effective.yaml` (`adpilot-catalog-define`) и ревизия товарных карточек `<part_id>.yaml`.

---

## Правила исполнения

1. **Только глобальный `adpilot-catalog-cli`:** вызывай установленную команду `adpilot-catalog-cli` (`catalog audit`, `schemas audit`, `catalog init-manifest`, `catalog update`). **ЗАПРЕЩЕНО** писать самописные Python-парсеры CDF или запускать `cli/adpilot_catalog_cli_v2.py` напрямую.
2. **Не мутировать каталог до ревью:** диагностика на Этапе 1 (включая `catalog audit` и `schemas audit`) не меняет CDF и структуру каталога; для сухих проверок без записи лога можно передавать `--no-log`, а для машинного анализа — `--format json`. Все изменения файлов выполняются только на Этапе 3 после утверждения отчёта пользователем.
3. **Кодировка UTF-8 без BOM:** все создаваемые и редактируемые файлы конфигурации и отчётов записывать в UTF-8 без BOM.
4. **Относительные ссылки в отчётах репозитория:** внутри `audit/audit-report-*.md` ссылки на файлы каталога оформляй относительными путями **без** `file:///`.

---

## Этап 1. Диагностика конфигурации

1. Изучи актуальный контракт [catalog-config-contract.md](../../references/catalog-config-contract.md).
2. Выполни штатные команды аудита из корня каталога (при необходимости в JSON-формате для точного разбора):
   ```powershell
   Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
   adpilot-catalog-cli catalog audit --format json
   adpilot-catalog-cli schemas audit --format json
   Pop-Location
   ```
   *(Если требуется проверка без создания новых файлов в `audit/`, добавь `--no-log`.)*
3. Проанализируй вывод `catalog audit` и `schemas audit` по всем секциям:
   - `manifest_status` — наличие и валидность `.adpilot_catalog.yaml` (`catalog-manifest.v1`, `catalog_config_version: "2.0"`, совпадение `base_path`);
   - `duplicate_category_ids` / `duplicate_paths` (`[DUPLICATE]`) — коллизии кодов и путей в CDF;
   - `tree_issues` (`[TREE]`) — наличие, версия и актуальность `.adpilot_catalog.tree.json`;
   - `missing_process_overlays` (`[PROCESS_MISSING]`), `process_overlay_errors`, `key_collisions` — комплектность и валидность 4 корневых оверлеев `Process Plane`;
   - `sync_diff` (`[SYNC_DIFF]`) — ожидаемые переименования/удаления с оценкой риска (`safe_empty_leaf`, `non_leaf`, `has_items`);
   - `orphaned_paths` (`[ORPHAN]`), `missing_paths` (`[MISSING]`), `pending_items` (`[PENDING]`);
   - `cdf_warnings` (`[CDF_WARN]`) — `NON_SNAKE_CASE_NAME_EN`, непривязанные файлы в `.definitions/`, UTF-8 BOM.
4. Дополни машинный аудит семантической проверкой содержимого:
   - соответствие `.definitions/*.yaml` формату [cdf-format.md](../adpilot-catalog-hierarchy/references/cdf-format.md) (шапки, полнота цепочки `context:`, наличие и качество блоков `ARD`, заполненность `description_ru`);
   - классификация `[ORPHAN]` (служебные директории vs legacy-папки товаров) и наличие в ветках устаревших неконфигурационных/до-миграционных файлов;
   - актуальность `.gitignore` (исключения медиа, системных файлов, локальных инструментов/бэкапов, корректный синтаксис комментариев);
   - опечатки в `name_en` / `name_ru` (отдельно по пустым листьям и по категориям с товарами/подкатегориями) и структурные аномалии иерархии;
   - фиксация необходимости проверки регистрации `catalogs/<catalog_id>` в Firestore.

---

## Этап 2. Отчёт аудита и согласование

1. Представь администратору отчёт с чётким разделением:
   - **Сводка состояния:** версия контракта, число узлов/листьев, `.state`, `.tree.json`, процессные оверлеи, сводка по `[ORPHAN]`/`[MISSING]`/`[PENDING]`/`[CDF_WARN]`.
   - **Критичные расхождения и пробелы относительно контракта `v2.0`:** коллизии кодов (с вариантами разведения), отсутствующий манифест или `.tree.json`, отсутствующие процессные оверлеи, потерянные `description_ru`.
   - **Предлагаемые исправления сейчас:** только безопасные конфигурационные правки (инициализация/обновление `.adpilot_catalog.yaml`, выравнивание CDF и `ARD`, добавление процессных оверлеев, очистка устаревших файлов с переносом метаданных, правки `.gitignore`, переименование только пустых листовых категорий).
   - **Откладываемые находки (в итоговый TODO):** legacy-товары в `[ORPHAN]`, опечатки/переименования в категориях с товарами или подкатегориями (`has_items` / `non_leaf`), структурные вопросы декомпозиции, проверка Firestore и будущие этапы генерации отпечатков/схем/карточек.
   - **Вопросы на утверждение:** выбор `catalog_id`, разрешение коллизий, параметры процессных оверлеев (`config.base_languages`, `config.default_listing`), подтверждение безопасных переименований и удалений.
2. **Не вноси изменений в файлы каталога до явного утверждения отчёта администратором.**

---

## Этап 3. Применение изменений и контрольная валидация

После согласования выполни изменения по утверждённому списку:

1. При наличии переименований пустых листовых категорий убедись, что их директории действительно пусты.
2. При удалении устаревших до-миграционных файлов определений предварительно перенеси все недостающие `description_ru` и метаданные в `.definitions/*.yaml`.
3. Обнови `.definitions/*.yaml`, `.gitignore` и служебные логи (перенеси исторические логи в `audit/`, если согласовано).
4. Инициализируй или обнови корневой манифест и создай недостающие процессные оверлеи по шаблонам [process-overlays-templates.md](references/process-overlays-templates.md):
   ```powershell
   Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
   adpilot-catalog-cli catalog init-manifest --catalog-id <CATALOG_ID>
   Pop-Location
   ```
5. Синхронизируй каталог и выполни контрольные аудиты (с записью финальных логов в `audit/`):
   ```powershell
   Push-Location "<ПУТЬ_К_КАТАЛОГУ>"
   adpilot-catalog-cli catalog update --rename --silent
   adpilot-catalog-cli catalog audit
   adpilot-catalog-cli schemas audit
   Pop-Location
   ```
   Убедись в отсутствии `[DUPLICATE]`, `[MANIFEST ERROR]`, `[TREE]`, `[PROCESS_MISSING]`, `[PENDING]`, `[MISSING]`, ошибок/коллизий схем и неожиданных `[CDF_WARN]`.

---

## Этап 4. Сохранение итогового отчёта и TODO

Сохрани в `<ПУТЬ_К_КАТАЛОГУ>/audit/audit-report-YYYYMMDD.md` (UTF-8 без BOM, ссылки относительные без `file:///`):
1. Таблица «До / После» и ссылки на контрольные `audit-*.log` и `schemas-audit-*.log`.
2. Детальный перечень применённых изменений.
3. **Итоговый TODO** с чекбоксами по всем отложенным находкам (legacy `[ORPHAN]`, переименования `non_leaf` / `has_items`, структурная декомпозиция, проверка Firestore и следующие этапы `adpilot-catalog-fingerprint` / `adpilot-catalog-define` / ревизия карточек).

---

## Этап 5. Фиксация в Git

1. Проверь `git status -sb`. Если в рабочем дереве есть посторонние изменения (например, внешняя синхронизация товарных файлов), не включай их в коммит и явно предупреди пользователя.
2. Зафиксируй только целевые конфигурационные артефакты и логи `audit/` (без co-author трейлеров):
   ```powershell
   git add .adpilot_catalog.yaml .adpilot_catalog.state .adpilot_catalog.tree.json .definitions/ .gitignore attributes.*.yaml audit/
   git commit -m "(cdf): align <catalog_name> config to v2.0 contract and audit"
   ```
   *(При наличии удалённых/перемещённых устаревших файлов добавь их в индекс через `git rm` / `git mv`.)*
