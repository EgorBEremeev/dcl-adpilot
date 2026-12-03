# Hand-off: репозиторий домена DCL для AdPilot (`c:\git\dcl-adpilot`)

Дополняет корневой [AGENTS.md](C:/git/ad-pilot/AGENTS.md). Перед работой с промпт-модулями и спецификациями обязательно опирайся на первоисточники:
- Концепция доменного DCL и диалекта AdPilot: [README.md](./README.md)
- Ядро DCL, грамматика и CLI-оркестратор: [dcl-agents/README.md](C:/git/dcl-agents/README.md)
- Формат и схема валидации модулей: [dcl_specification_v2.yaml](C:/git/dcl/dcl-core/modifiers/dcl_specification_v2.yaml)

## Инварианты репозитория
1. **Чистота DCL-модулей (`adpilot-core/`):** сущности (`entities/`), операции (`operations/`), знания и линзы описывают **только доменную онтологию**. Не вносить в них имена файлов хранения (`attributes.yaml`), GCF-сервисы, Python-функции, названия агентских навыков и transport-форматы `structured_output` (в `# INTERFACE` допустимы только DCL-операции `produced_by` / `consumed_by`).
2. **Проверка бандлов и `service-views`:** после правок `adpilot-core/` запускать валидацию реестра:
   `C:\git\dcl-agents\.venv\Scripts\python.exe -m dcl_agent.cli registry --bundles "c:\git\dcl\dcl-core,c:\git\dcl-adpilot\adpilot-core"`
   Перед компиляцией `service-views/*/specs/*.yaml` проверять сухой вывод `dcl-agent compile` и оценивать влияние добавленных фреймов на runtime-бюджет и `output.response_schema`.
3. **Навыки плагина `adpilot-catalog`:** в `SKILL.md` и `scripts/` фиксировать вызов глобального `adpilot-catalog-cli`, временные файлы планов только в `$env:TEMP` с очисткой, явный `model_tier` и запрет поллинга `manage_task` после `run_workflow`.
