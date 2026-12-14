# Контракт глобальной конфигурации каталога AdPilot

Данный документ является общим контрактом для всех Design-Time навыков плагина `adpilot-catalog` и описывает состав, версионность, форматы и инварианты конфигурационных артефактов каталога.

---

## 1. Версии конфигурации каталога (`catalog_config_version`)

| Версия | Статус | Ключевые артефакты и требования |
| :--- | :--- | :--- |
| **`1.0`** | Legacy | Иерархия в до-миграционных YAML (без `.definitions/`, `.adpilot_catalog.state` и `.tree.json`). |
| **`1.1`** | Переходная | CDF v2 в `.definitions/` + `.adpilot_catalog.state` без предкомпилированного дерева `.adpilot_catalog.tree.json` и процессных оверлеев. |
| **`2.0`** | **Актуальная** | Полный комплект `SP-014..SP-018`: корневой манифест `.adpilot_catalog.yaml`, CDF v2 с `ARD` и `context:`, `.adpilot_catalog.state`, `.adpilot_catalog.tree.json` (`catalog-tree.v1`), 4 корневых процессных оверлея `Process Plane` (`attribute-overlay.v1`), `audit/`, `.gitignore` и кодировка UTF-8 без BOM. |

---

## 2. Корневой манифест `.adpilot_catalog.yaml` (`catalog-manifest.v1`)

Размещается в корне каталога и явно фиксирует целевую версию конфигурации и связь с реестром каталогов:

```yaml
schema_version: catalog-manifest.v1
catalog_config_version: "2.0"
catalog_id: <catalog_id>
base_path: <base_path>
```

- `catalog_id` — идентификатор каталога в реестре конфигураций (совпадает с документом `catalogs/<catalog_id>` в Firestore для облачного `Runtime`).
- `base_path` — совпадает с `base_path` в `.definitions/catalog_definition.yaml`.
- Инициализируется штатной командой:
  ```powershell
  adpilot-catalog-cli catalog init-manifest --catalog-id <catalog_id>
  ```

---

## 3. Состав артефактов версии `2.0`

### 3.1. Определения иерархии (`.definitions/`)
- Корневой файл `.definitions/catalog_definition.yaml` (`context: none`, `base_path`, корневой блок `ARD`, `L1_categories`).
- Дочерние файлы ветвления `.definitions/catalog_<chain>.yaml` (единый формат [cdf-format.md](../skills/adpilot-catalog-hierarchy/references/cdf-format.md): полная цепочка `context:` от L1 до прямого родителя, `ARD`, секция `definition:`).
- Уникальность `category_id` (цепочки `code` через `-`) и относительных `path` по всему дереву.
- Единый стиль `name_en` (`snake_case`, с допуском числового префикса верхних уровней `^\d+-[a-z0-9_]+$`) и полнота описаний `description_ru` (используется при экспорте в `.adpilot_catalog.tree.json` для `Decisions API`).
- Отсутствие непривязанных (висячих) `.yaml`-файлов внутри `.definitions/`.

### 3.2. Индексы и предкомпилированное дерево (корень каталога)
- `.adpilot_catalog.state` — актуальное 1:1 соответствие `category_id -> relative_path`.
- `.adpilot_catalog.tree.json` — предкомпилированное дерево формата `catalog-tree.v1`, строго синхронное с текущими `.definitions/*.yaml` (обновляется через `adpilot-catalog-cli catalog update`).

### 3.3. Двухплоскостная модель схем (`Product Plane` vs `Process Plane`)
- **`Process Plane` (конфигурационный минимум `v2.0`, обязателен даже до генерации товарных схем):**
  - `attributes.inventory.yaml` (`layer: inventory`, `config.base_languages`, поля `part_id`, `catalog_id`, `draft_record`, `base_content`);
  - `attributes.listing.yaml` (`layer: listing`, опционально `config.default_listing`, поле `channel_listings`);
  - `attributes.pricing.yaml` (`layer: pricing`, поле `pricing`);
  - `attributes.sales.yaml` (`layer: sales`, поле `sales`).
  - Все 4 файла используют `schema_version: attribute-overlay.v1`, разметку `x-process-meta` с обязательным `extractable: false` и **не** содержат `x-dcl-meta`.
- **`Product Plane` (заполняется отдельно навыками `adpilot-catalog-fingerprint` и `adpilot-catalog-define`):**
  - `category_fingerprint.md`, `attributes.yaml` (`attribute-overlay.v1`) и `attributes.effective.yaml` (`attribute-effective.v1`) на листовых категориях.

### 3.4. Репозиторная гигиена и внешний `Runtime`
- `.gitignore` исключает бинарные медиафайлы, архивы, системные метаданные (`*.ini`) и служебные каталоги локальной разработки (локальные бэкапы, индексы графа кода).
- В `audit/` хранятся журналы аудитов `adpilot-catalog-cli` (`audit-*.log`, `schemas-audit-*.log`) и сводные отчёты `audit-report-YYYYMMDD.md`.
- Все текстовые артефакты конфигурации сохраняются в **UTF-8 без BOM**.
- Для облачных сервисов (`catalog-model-das`, `inventory-das`) в Firestore в коллекции `catalogs` должен существовать документ `<catalog_id>` с `base_directory_name: "<base_path>"`.

---

## 4. Политика безопасных структурных изменений (`RENAME` / `REMOVE`)

| Ситуация в `[SYNC_DIFF]` (`risk`) | Политика при аудите |
| :--- | :--- |
| **`safe_empty_leaf`** (пустая листовая категория без товаров и подкатегорий) | Допускается автоматическое переименование через `adpilot-catalog-cli catalog update --rename` после согласования с администратором. |
| **`non_leaf`** или **`has_items`** (есть подкатегории или папки товаров) | Требует осторожности: проверять внешние ссылки (Google Drive, Google Sheets) и согласовывать отдельный план миграции; при отложении — фиксировать в итоговом `TODO`. |
| **Вывод устаревших определений (legacy CDF)** | Перед удалением из рабочих веток обязательно сверить и перенести недостающие метаданные (особенно `description_ru`, `name_bg`, `description_bg`) в актуальные `.definitions/*.yaml`. |
