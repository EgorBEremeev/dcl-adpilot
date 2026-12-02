---
name: dcl-compile-service-view-spec
description: >-
  Используй, когда нужно скомпилировать или перекомпилировать compiled spec сервиса
  (service-views/<service>/specs/<operation>.yaml) из готового DCL prompt module через
  родной CLI dcl-agent. Не используй для сочинения или содержательной правки prompt module.
---

# Компиляция service-view из prompt module spec через `dcl-agent` CLI

Скилл выполняет **компиляцию и упаковку контракта** в `llm-invocation-spec.v2`; содержательная логика prompt module не переписывается. `system_instruction` никогда не собирается вручную — это вывод `dcl-agent compile`.

## Инструмент: `dcl-agent` CLI

`dcl-agent` работает поверх самоописываемой архитектуры бандлов DCL: системная грамматика (`GRAMMAR`), спецификация модулей (`SCHEMA`) и базовые онтологии лежат в **`dcl-core`**, а доменные операторы и линзы — в доменном бандле (например, `adpilot-core`) со своим `index.yaml`.
Поэтому `--bundles` всегда принимает **полную связку бандлов** (`<path_to_dcl_core>,<path_to_domain_bundle>`).

Доступные команды (подробнее о синтаксисе — [src/dcl_agent/cli.py](../../../src/dcl_agent/cli.py)):
- `dcl-agent registry --bundles <b1>,<b2>` — проверка загрузки всех бандлов, YAML-парсинга и разрешения алиасов из `index.yaml`.
- `dcl-agent compile --bundles <b1>,<b2> --instruction "<DCL>" --output frames|concat` — сборка фреймов через `GeminiNativeStrategy` (поддерживается также `--instruction-file <file.dcl>`).

## Процедура компиляции

1. **Привести prompt module к валидному YAML (при необходимости).**
   Проверить модуль по [prompt_module_format.md](./references/prompt_module_format.md) (блок `steps: |`, корректное экранирование кавычек). При физической правке формата поднимается минорная версия модуля и синхронизируется алиас в `index.yaml`.
2. **Провалидировать реестр бандлов:**
   ```powershell
   dcl-agent registry --bundles <path_to_dcl_core>,<path_to_domain_bundle>
   ```
   Убедиться, что нужная версия оператора отображается в `=== Aliases ===` и `=== Modules ===` без `InvalidAliasError` и ошибок парсинга.
3. **Сформировать `dcl_instruction`** по грамматике из [compiled_spec_format.md](./references/compiled_spec_format.md):
   ```dcl
   ОПЕРАТОР Entity('Целевой_Объект') FROM Entity('Источник') [USING Модификаторы]
   ```
   Сам вызываемый оператор в `USING` не дублируется (иначе его модуль попадёт в `system_instruction` дважды).
4. **Скомпилировать фреймы:**
   ```powershell
   dcl-agent compile --bundles <path_to_dcl_core>,<path_to_domain_bundle> --instruction "<DCL_ИНСТРУКЦИЯ>" --output frames
   ```
5. **Собрать `system_instruction` и метаданные спеки** по образцу [example_compiled_spec.yaml](./references/example_compiled_spec.yaml) и [compiled_spec_format.md](./references/compiled_spec_format.md):
   - Перенести скомпилированные `# Frame 1`, `# Frame 2`, `# Frame 3`... (исторические дампы `index.yaml` / `zero_context_frame` из AI Studio не включаются).
   - Заполнить `schema_version: llm-invocation-spec.v2`, буквальный `dcl_instruction`, `invocation` (`model_id`, `thinking_level`, `store: false`, `fallback_models`) и `output` (`schema_format: json_schema.v1`, для `static_structured` — `response_schema`).
6. **Верифицировать итоговый файл спеки:**
   - Файл в UTF-8 без BOM, валидный YAML.
   - `operation_id` и `dcl_instruction` согласованы с `service-views/<service>/manifest.yaml`.
   - `input_placeholders` совпадают с аргументами вызова в коде сервиса.
   - `output.response_schema` (если задана) соответствует профилю `json_schema.v1` и его практическим ограничениям из [compiled_spec_format.md](./references/compiled_spec_format.md).
