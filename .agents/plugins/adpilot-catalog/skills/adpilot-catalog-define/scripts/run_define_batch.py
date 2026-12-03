"""Pre-built run_workflow script for Design-Time generation of attributes.yaml (DEFINE)."""

import copy
import json
import re
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore[import-not-found]
except ImportError:
    yaml = None  # Pure-Python YAML serializer fallback for system Python without PyYAML


MAX_FINGERPRINT_CHARS = 24000

_DCL_META_SCHEMA = {
    "type": "object",
    "properties": {
        "criticality": {
            "type": "string",
            "enum": ["L1.1_Constitutional", "L1.2_Qualifier", "L1.3_Contextual"],
        },
        "objectivity": {
            "type": "string",
            "enum": ["L2.1_Factual", "L2.2_Subjective"],
        },
        "origin": {
            "type": "string",
            "enum": ["L3.1_Inherent", "L3.2_Derived"],
        },
    },
    "required": ["criticality", "objectivity", "origin"],
    "additionalProperties": False,
}

# run_workflow's finish tool compiler rejects $defs/$ref JSON pointers, so inline all 3 levels.
_ATTR_DEF_L3_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "type": {
            "type": "string",
            "enum": ["string", "number", "integer", "boolean", "array"],
        },
        "description": {"type": "string"},
        "enum": {
            "type": ["array", "null"],
            "items": {"type": "string"},
            "description": "Allowed scalar values if categorical enum, otherwise null.",
        },
        "items_type": {
            "type": ["string", "null"],
            "enum": ["string", "number", "integer", "boolean", None],
            "description": "Element type when type is 'array', otherwise null.",
        },
        "unit_enum": {
            "type": ["array", "null"],
            "items": {"type": "string"},
            "description": "Allowed measurement units (e.g. ['cm', 'mm'], ['kg', 'g']) for dimensional fields; null otherwise.",
        },
        "x-dcl-meta": copy.deepcopy(_DCL_META_SCHEMA),
    },
    "required": ["name", "type", "description", "enum", "items_type", "unit_enum", "x-dcl-meta"],
    "additionalProperties": False,
}


def _make_attr_level_schema(child_schema: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "type": {
                "type": "string",
                "enum": ["string", "number", "integer", "boolean", "object", "array"],
            },
            "description": {"type": "string"},
            "enum": {
                "type": ["array", "null"],
                "items": {"type": "string"},
            },
            "items_type": {
                "type": ["string", "null"],
                "enum": ["string", "number", "integer", "boolean", "object", None],
            },
            "unit_enum": {
                "type": ["array", "null"],
                "items": {"type": "string"},
            },
            "properties": {
                "type": ["array", "null"],
                "items": copy.deepcopy(child_schema),
            },
            "x-dcl-meta": copy.deepcopy(_DCL_META_SCHEMA),
        },
        "required": [
            "name",
            "type",
            "description",
            "enum",
            "items_type",
            "unit_enum",
            "properties",
            "x-dcl-meta",
        ],
        "additionalProperties": False,
    }


_ATTR_DEF_L2_SCHEMA = _make_attr_level_schema(_ATTR_DEF_L3_SCHEMA)
_ATTR_DEF_L1_SCHEMA = _make_attr_level_schema(_ATTR_DEF_L2_SCHEMA)

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "attributes": {
            "type": "array",
            "minItems": 1,
            "items": _ATTR_DEF_L1_SCHEMA,
        }
    },
    "required": ["attributes"],
    "additionalProperties": False,
}

_YAML_RESERVED = frozenset({"true", "false", "null", "yes", "no", "on", "off", "y", "n", "~"})
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def _convert_attributes_to_storage(
    inferred_attributes: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Convert AttributeDefL1/L2/L3 list into DAS attributes.yaml storage dict (parity with catalog-model-srv)."""
    storage: dict[str, dict[str, Any]] = {}
    for attr in inferred_attributes:
        if not isinstance(attr, dict):
            continue
        name = attr.get("name")
        if not name:
            continue

        entry: dict[str, Any] = {
            k: v
            for k, v in attr.items()
            if k not in ("name", "items_type", "properties", "unit_enum") and v is not None
        }
        if isinstance(entry.get("enum"), list) and not entry["enum"]:
            entry.pop("enum")

        raw_unit_enum = attr.get("unit_enum")
        clean_unit_enum = (
            [u.strip() for u in raw_unit_enum if isinstance(u, str) and u.strip()]
            if isinstance(raw_unit_enum, list)
            else []
        )

        attr_type = attr.get("type")
        child_props = attr.get("properties")
        if attr_type in ("number", "integer") and clean_unit_enum:
            base_desc = entry.get("description") or name
            value_prop: dict[str, Any] = {
                "type": attr_type,
                "description": f"Числовое значение: {base_desc}",
            }
            unit_prop: dict[str, Any] = {
                "type": "string",
                "description": f"Единица измерения ({', '.join(clean_unit_enum)}).",
                "enum": clean_unit_enum,
            }
            if isinstance(entry.get("x-dcl-meta"), dict):
                value_prop["x-dcl-meta"] = dict(entry["x-dcl-meta"])
                unit_prop["x-dcl-meta"] = dict(entry["x-dcl-meta"])
            entry["type"] = "object"
            entry.pop("enum", None)
            entry["properties"] = {
                "value": value_prop,
                "unit": unit_prop,
            }
        elif attr_type == "object":
            if isinstance(child_props, list) and child_props:
                entry["properties"] = _convert_attributes_to_storage(child_props)
            elif isinstance(child_props, dict) and child_props:
                entry["properties"] = child_props
        elif attr_type == "array":
            items_type = attr.get("items_type") or "string"
            if items_type == "object" and isinstance(child_props, list) and child_props:
                entry["items"] = {
                    "type": "object",
                    "properties": _convert_attributes_to_storage(child_props),
                }
            else:
                entry["items"] = {"type": items_type}

        storage[name] = entry
    return storage


def _validate_storage_schema(storage: dict[str, dict[str, Any]], cid: str) -> None:
    """Validate structural invariants of converted attributes.yaml storage dict."""
    if not isinstance(storage, dict) or not storage:
        raise RuntimeError(f"Converted attributes schema for '{cid}' is empty.")

    def _check_node(node_name: str, node_def: Any, depth: int) -> None:
        if not isinstance(node_def, dict):
            raise RuntimeError(f"[{cid}] Node '{node_name}' must be a mapping.")
        if depth > 4:
            raise RuntimeError(f"[{cid}] Excessive nesting depth ({depth}) at '{node_name}'.")
        if "unit_enum" in node_def:
            raise RuntimeError(f"[{cid}] Unexpanded 'unit_enum' found at '{node_name}'.")
        meta = node_def.get("x-dcl-meta")
        if not isinstance(meta, dict) or not all(
            k in meta for k in ("criticality", "objectivity", "origin")
        ):
            raise RuntimeError(f"[{cid}] Missing valid x-dcl-meta at '{node_name}'.")
        ntype = node_def.get("type")
        if not ntype:
            raise RuntimeError(f"[{cid}] Missing 'type' at '{node_name}'.")
        props = node_def.get("properties")
        if isinstance(props, dict):
            for child_k, child_v in props.items():
                _check_node(f"{node_name}.{child_k}", child_v, depth + 1)
        items = node_def.get("items")
        if isinstance(items, dict) and isinstance(items.get("properties"), dict):
            for child_k, child_v in items["properties"].items():
                _check_node(f"{node_name}[].{child_k}", child_v, depth + 1)

    for root_k, root_v in storage.items():
        _check_node(root_k, root_v, 1)


def _format_yaml_key(key: str) -> str:
    if _SAFE_IDENT_RE.match(key) and key.lower() not in _YAML_RESERVED:
        return key
    return json.dumps(key, ensure_ascii=False)


def _format_yaml_scalar(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return repr(val)
    s = str(val)
    if _SAFE_IDENT_RE.match(s) and s.lower() not in _YAML_RESERVED:
        return s
    if (
        s
        and s == s.strip()
        and "\n" not in s
        and "\r" not in s
        and not any(ch in s for ch in ('"', "'", "\\", "{", "}", "[", "]", "\t"))
        and ": " not in s
        and not s.endswith(":")
        and " #" not in s
        and not s.startswith(("-", "?", ":", ",", "&", "*", "#", "!", "|", ">", "%", "@", "`"))
        and s.lower() not in _YAML_RESERVED
        and not re.match(r"^[+-]?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?$", s)
    ):
        return s
    return json.dumps(s, ensure_ascii=False)


def _dump_yaml_lines(obj: Any, indent: int, out: list[str]) -> None:
    pad = " " * indent
    if isinstance(obj, dict):
        for k, v in obj.items():
            k_str = _format_yaml_key(str(k))
            if isinstance(v, dict):
                if v:
                    out.append(f"{pad}{k_str}:")
                    _dump_yaml_lines(v, indent + 2, out)
                else:
                    out.append(f"{pad}{k_str}: {{}}")
            elif isinstance(v, list):
                if v:
                    out.append(f"{pad}{k_str}:")
                    _dump_yaml_lines(v, indent, out)
                else:
                    out.append(f"{pad}{k_str}: []")
            else:
                out.append(f"{pad}{k_str}: {_format_yaml_scalar(v)}")
    elif isinstance(obj, list):
        for el in obj:
            if isinstance(el, dict) and el:
                out.append(f"{pad}-")
                _dump_yaml_lines(el, indent + 2, out)
            elif isinstance(el, list) and el:
                out.append(f"{pad}-")
                _dump_yaml_lines(el, indent + 2, out)
            elif isinstance(el, dict):
                out.append(f"{pad}- {{}}")
            elif isinstance(el, list):
                out.append(f"{pad}- []")
            else:
                out.append(f"{pad}- {_format_yaml_scalar(el)}")


def _dump_yaml_pure(data: dict[str, Any]) -> str:
    lines: list[str] = []
    _dump_yaml_lines(data, 0, lines)
    return "\n".join(lines) + "\n"


def _serialize_yaml(data: dict[str, Any]) -> str:
    if yaml is not None:
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    return _dump_yaml_pure(data)


def _format_siblings(siblings: list[dict[str, Any]]) -> str:
    if not siblings:
        return "- (нет смежных категорий на этом уровне)"
    return "\n".join(
        f"- `{sib.get('category_id', '')}` — {sib.get('name_ru') or sib.get('category_id', '')}"
        for sib in siblings
    )


def _format_ancestors(ancestors: list[dict[str, Any]]) -> str:
    if not ancestors:
        return "- (корневой уровень)"
    return " -> ".join(
        f"{anc.get('name_ru') or anc.get('category_id')} (`{anc.get('category_id')}`)"
        for anc in ancestors
    )


def _read_fingerprint(node: dict[str, Any]) -> str:
    fp_raw = node.get("fingerprint_file")
    if not fp_raw:
        return ""
    fp_path = Path(fp_raw)
    if not fp_path.is_file():
        return ""
    text = fp_path.read_text(encoding="utf-8").strip()
    if len(text) > MAX_FINGERPRINT_CHARS:
        text = text[:MAX_FINGERPRINT_CHARS].rstrip() + "\n\n[...текст отпечатка усечён по лимиту...]"
    return text


def _build_node_prompt(node: dict[str, Any], reference_text: str, fp_text: str) -> str:
    ancestors = node.get("ancestors") or []
    siblings = node.get("siblings") or []
    is_leaf = bool(node.get("is_leaf", False))
    node_kind = "листовая категория" if is_leaf else "промежуточная (родительская) категория"
    if is_leaf:
        scope_guidance = (
            "Целевой узел — ЛИСТОВАЯ категория: синтезируй полную самодостаточную схему характеристик листа "
            "(до внедрения runtime-слияния ADPS-2.3 не опускай базовые конституционные свойства, унаследованные от предков)."
        )
    else:
        scope_guidance = (
            "Целевой узел — ПРОМЕЖУТОЧНАЯ (нелистовая) категория: опираясь на её `category_fingerprint.md`, "
            "синтезируй обобщённое каноническое ядро общих для всего поддерева характеристик (фундаментальные оси и конструктивно-материальный каркас ветки, будущая база для композиционного слияния ADPS-2.3), "
            "НЕ перетягивая узкоспецифичные поля отдельных листовых подкатегорий."
        )
    return f"""Выполни операцию `DEFINE Entity('Attribute_Schema') FROM Entity('Market_Context_Fingerprint') USING AXES_MODEL` для одной товарной категории каталога AdPilot.

ВАЖНО:
- НЕ вызывай никакие инструменты чтения, редактирования файлов или выполнения команд.
- Всю схему верни ОДНИМ вызовом инструмента `finish` в строгом JSON-контракте `{{"attributes": [...]}}`.
- Каждый узел (объект, список и лист) обязан содержать `x-dcl-meta`, а неиспользуемые поля (`enum`, `items_type`, `unit_enum`, `properties`) должны быть `null`.
- Все измеримые числовые характеристики задавай с непустым `unit_enum` (НЕ создавай вручную `{{value, unit}}` и не пиши единицы в имени ключа или `description`).
- {scope_guidance}

---
# Регламент синтеза схемы атрибутов (`define_v4.3` + 3-Осевая Модель)
{reference_text}

---
# Метаданные целевой категории
- `category_id`: `{node['category_id']}`
- `name_ru`: {node.get('name_ru') or ''}
- `name_en`: {node.get('name_en') or ''}
- `description_ru`: {node.get('description_ru') or ''}
- `level`: L{node.get('level')} ({node_kind})
- `path`: `{node.get('path') or ''}`
- Цепочка предков: {_format_ancestors(ancestors)}

## Смежные категории того же уровня (Siblings)
{_format_siblings(siblings)}

---
# Market_Context_Fingerprint (`category_fingerprint.md`)
{fp_text}
"""


plan_path_raw = args.get("plan_path")
reference_path_raw = args.get("reference_path")
if not plan_path_raw or not reference_path_raw:
    raise ValueError("Both 'plan_path' and 'reference_path' must be provided in Args.")

plan_path = Path(plan_path_raw)
reference_path = Path(reference_path_raw)

plan = json.loads(plan_path.read_text(encoding="utf-8"))
if plan.get("schema_version") != "catalog-batch-plan.v1":
    raise ValueError(
        f"Unsupported plan schema_version: {plan.get('schema_version')!r}; expected 'catalog-batch-plan.v1'"
    )
if plan.get("artifact") != "attributes":
    raise ValueError(
        f"Unsupported plan artifact: {plan.get('artifact')!r}; expected 'attributes'"
    )

reference_text = reference_path.read_text(encoding="utf-8").strip()
model_tier = args.get("model_tier") or "pro"
concurrency = max(1, int(args.get("concurrency", 4)))
skip_missing_fp = bool(args.get("skip_missing_fingerprint", False))

levels = plan.get("levels") or []

# Preflight fail-fast check: verify all selected nodes have non-empty category_fingerprint.md
missing_fps: list[str] = []
for lvl_group in levels:
    for node in (lvl_group.get("nodes") or []):
        fp_file = node.get("fingerprint_file")
        if not fp_file or not Path(fp_file).is_file() or not Path(fp_file).read_text(encoding="utf-8").strip():
            missing_fps.append(str(node.get("category_id") or "?"))

if missing_fps and not skip_missing_fp:
    raise FileNotFoundError(
        "Missing or empty category_fingerprint.md for categories: "
        + ", ".join(missing_fps)
        + ". Run adpilot-catalog-fingerprint first."
    )

generated_files: list[dict[str, Any]] = []


async def _run_node(node: dict[str, Any]) -> dict[str, Any] | None:
    cid = node["category_id"]
    fp_text = _read_fingerprint(node)
    if not fp_text:
        log(f"Skipped {cid}: missing category_fingerprint.md")
        return None

    prompt = _build_node_prompt(node, reference_text, fp_text)
    result = await agent(
        prompt=prompt,
        schema=RESULT_SCHEMA,
        role=f"Define {cid}",
        type_name="self",
        workspace="inherit",
        model=model_tier,
    )
    if not isinstance(result, dict):
        raise RuntimeError(f"Worker for {cid} returned non-dict result: {type(result).__name__}")

    raw_attrs = result.get("attributes")
    if not isinstance(raw_attrs, list) or not raw_attrs:
        raise RuntimeError(f"Worker for {cid} returned empty or invalid 'attributes'.")

    storage_schema = _convert_attributes_to_storage(raw_attrs)
    _validate_storage_schema(storage_schema, cid)

    yaml_text = _serialize_yaml(storage_schema)
    target_path = Path(node["target_file"])
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(yaml_text, encoding="utf-8")

    log(f"Wrote {cid} -> {target_path.as_posix()} ({len(storage_schema)} root attrs, {len(yaml_text)} chars)")
    return {
        "category_id": cid,
        "level": node.get("level"),
        "target_file": target_path.as_posix(),
        "root_attributes": len(storage_schema),
        "chars": len(yaml_text),
    }


async def _run_level(level_group: dict[str, Any]) -> list[dict[str, Any]]:
    lvl = level_group.get("level")
    nodes = level_group.get("nodes") or []
    phase(f"Level L{lvl} ({len(nodes)} nodes)")
    level_outputs: list[dict[str, Any]] = []
    for idx in range(0, len(nodes), concurrency):
        chunk = nodes[idx : idx + concurrency]
        chunk_results = await parallel(chunk, _run_node)
        for item in chunk_results:
            if item is not None:
                level_outputs.append(item)
    return level_outputs


all_level_results = await pipeline(levels, _run_level)
for lvl_res in all_level_results:
    generated_files.extend(lvl_res)

summary = {
    "branch_id": plan.get("branch_id"),
    "model_tier": model_tier,
    "concurrency": concurrency,
    "levels_processed": len(levels),
    "total_generated": len(generated_files),
    "files": generated_files,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
