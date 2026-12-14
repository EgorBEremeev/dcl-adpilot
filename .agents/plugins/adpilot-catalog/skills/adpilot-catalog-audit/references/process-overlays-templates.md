# Эталоны корневых процессных оверлеев (`Process Plane`, `v2.0`)

Используй эти шаблоны при инициализации недостающих корневых файлов `attributes.<layer>.yaml` в каталоге (согласуя `config.base_languages` и `config.default_listing` с администратором). Все файлы сохраняются в UTF-8 без BOM.

---

## 1. `attributes.inventory.yaml`

```yaml
schema_version: attribute-overlay.v1
layer: inventory
description: Процессный оверлей инвентаризации (захват сырья и канонические базовые описания мастер-карточки).
config:
  base_languages:
    - ru
    - en
add:
  part_id:
    type: string
    description: Уникальный идентификатор единицы товара в инвентаре (<category_id>-<YYYYMMDD>-<HHMMSS>).
    x-process-meta:
      process: inventory
      stage: intake
      producer: inventory-srv
      extractable: false
  catalog_id:
    type: string
    description: Идентификатор каталога в реестре конфигураций.
    x-process-meta:
      process: inventory
      stage: intake
      producer: inventory-srv
      extractable: false
  draft_record:
    type: string
    description: Исходный текст описания товара (remaining_text без строки catalog:), полученный от пользователя в сценарии Add Item.
    x-process-meta:
      process: inventory
      stage: intake
      producer: inventory-srv
      consumer:
        - adpilot-item-describe
        - adpilot-item-audit
      extractable: false
  base_content:
    type: object
    description: Словарь канонических базовых заголовков и описаний мастер-карточки по кодам config.base_languages (<lang> -> {title, description, x-content-meta}).
    x-process-meta:
      process: inventory
      stage: editorial
      producer: adpilot-item-describe
      consumer: adpilot-listing-write
      extractable: false
```

---

## 2. `attributes.listing.yaml`

*(Секция `config.default_listing` опциональна и может меняться командой `adpilot-inventory-cli config set-default-listing`.)*

```yaml
schema_version: attribute-overlay.v1
layer: listing
description: Процессный оверлей канальной публикации и рыночной адаптации объявления (Channel_Listing).
config:
  default_listing:
    lang: bg
    region: Bulgaria
    channel_context: OLX.bg, Bazar.bg, ALO.bg
    listing_key: bg_olx_bazar_alo
add:
  channel_listings:
    type: object
    description: Словарь рыночно- и канально-адаптированных объявлений (<listing_key> -> {title, description, x-content-meta, platform_category_id, ad_id, listing_status, published_at}).
    x-process-meta:
      process: listing
      stage: adapt
      producer: adpilot-listing-write
      consumer: marketplaces-agent
      extractable: false
```

---

## 3. `attributes.pricing.yaml`

```yaml
schema_version: attribute-overlay.v1
layer: pricing
description: Заглушка процессного оверлея ценообразования (до интеграции с inventory-mister-wolf.gsheet).
add:
  pricing:
    type: object
    description: Объект ценообразования ({default_price, currency, price_min, price_max, price_snapshot_ref}).
    x-process-meta:
      process: pricing
      stage: valuation
      producer: adpilot-market-snapshot
      extractable: false
```

---

## 4. `attributes.sales.yaml`

```yaml
schema_version: attribute-overlay.v1
layer: sales
description: Заглушка процессного оверлея продаж и учёта реализации (до интеграции с inventory-mister-wolf.gsheet).
add:
  sales:
    type: object
    description: Объект учёта продажи ({inventory_status, sold_at, sold_price, sales_channel, transaction_ref}).
    x-process-meta:
      process: sales
      stage: settlement
      producer: accounting-sync
      extractable: false
```
