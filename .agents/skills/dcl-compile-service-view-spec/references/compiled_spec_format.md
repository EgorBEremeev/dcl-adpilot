# Формат compiled spec (`service-views/<service>/specs/<operation>.yaml`)

Compiled spec — это детерминированный контракт инвокации LLM для конкретного сервиса runtime (версия `llm-invocation-spec.v2`, Gemini Interactions API `v1` GA).

## Структура файла

```yaml
schema_version: llm-invocation-spec.v2
service_id: <service_id>         # Например: inventory-srv
workflow_id: <workflow_id>       # Например: inventory_management
operation_id: <operation_id>     # Строго совпадает с manifest.yaml сервиса
dcl_bundle: <bundle_name>        # Например: adpilot-core
dcl_instruction: |               # Буквальная DCL-инструкция, компилируемая в контекст
  EXTRACT Entity('Attribute_Schema')
  FROM Entity('Draft_Record')

invocation:
  model_id: gemini-3.5-flash-lite
  thinking_level: minimal        # minimal | low | medium | high | xhigh (клампится по модели)
  store: false                   # Stateless вызов без хранения истории на сервере
  fallback_models:               # Опционально; runtime ограничивает до max 3 попыток всего
    - model_id: gemini-3.6-flash
      thinking_level: minimal
    - model_id: gemini-4-hydrogen
      thinking_level: low
  system_instruction: |          # Скомпилированные Frames (вывод dcl-agent compile)
    # Frame 1:
    ...
  input_placeholders:            # Имена входных XML-тегов, маппятся на invoke_operation(**inputs)
    - source_text
  output:
    mode: dynamic_structured     # text | static_structured | dynamic_structured
    schema_format: json_schema.v1 # Обязательно для structured-режимов
    # response_schema: {...}    # Заполняется ТОЛЬКО в режиме static_structured
```

## Синтаксис `dcl_instruction`

Грамматика:
```dcl
ОПЕРАТОР Entity('Операнд') [FROM Entity('Источник')] [USING Ресурс1, Ресурс2] [OPTIMIZING_FOR Цель]
```
- Оператор из начала инструкции **не должен** дублироваться в `USING`.
- `dcl_instruction` в заголовке спеки и в манифесте сервиса — это DSL-команда, а не текстовое пояснение.

## Профиль `json_schema.v1`

Для режимов `static_structured` и `dynamic_structured` выходная схема передаётся в `response_format` (`type: "text"`, `mime_type: "application/json"`, `schema: ...`) Interactions API и следует стандарту JSON Schema:
- Корневой объект: `type: object`;
- Нативно поддерживаются `type: ["string", "null"]` (nullable поля), `additionalProperties: false`, `$defs` / `$ref` (включая вложенность и рекурсию), `anyOf`, `prefixItems`, `enum`, `required`;
- Vendor extensions `x-*` запрещены как ключевые слова на узле схемы, однако допустимы как бизнес-ключи внутри `properties` (например, `properties["x-dcl-meta"]`);
- В режиме `dynamic_structured` поле `response_schema` в спеке отсутствует (схема передается runtime-клиентом через `.with_schema(...)`).

### Практические ограничения моделей (`VRF4`–`VRF6`)

- **Ацикличный DAG вместо циклического `$ref` + `anyOf`:** при ограниченной глубине дерева (например, `<= 3` уровней) разворачивайте уровни явно в `$defs` (`AttributeDefL1` → `AttributeDefL2` → `AttributeDefL3`) с нативным `type: ["array", "null"]` и `minItems: 1` на корневом массиве, **не** оборачивая рекурсивный `$ref` в `anyOf`. На лёгких моделях (`gemini-3.5-flash-lite` при `low`) циклическая грамматика `anyOf: [array($ref), null]` может деградировать в 1 пустой объект (`KnownIssue-7`).
- **Первоклассные единицы измерения (`unit_enum`):** не заставляйте LLM вручную строить вложенную пару `{value, unit}` внутри ограниченной иерархии — объявляйте `unit_enum` (`type: ["array", "null"]`, `items: {type: "string"}`) прямо на измеримых `number`/`integer` и разворачивайте их в `{value, unit}` детерминированно в коде сервиса.
- **Бюджет `thinking_level` под синхронный `60s` SLA:** для тяжёлой генерации схем (`DEFINE`) уровень `medium` на `gemini-3.6-flash` занимает `~46s` и не укладывается в `60s` webhook; используйте `thinking_level: low` (для `INFER`/`EXTRACT` — `minimal` или `low`).
- **AI Studio UI vs Interactions API:** веб-редактор Structured Output в AI Studio проверяет старый OpenAPI 3.0 subset (требует `type` на каждом узле, `nullable: true`, отклоняет `$defs`/`$ref`/`anyOf`/`additionalProperties`), тогда как `v1/interactions` нативно принимает `json_schema.v1`. Для тестов схемы в UI AI Studio её нужно временно разворачивать в OpenAPI 3.0 subset.
