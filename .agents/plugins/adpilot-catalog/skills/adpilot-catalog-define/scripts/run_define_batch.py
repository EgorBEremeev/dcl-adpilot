"""Pre-built run_workflow script for Design-Time compositional generation of attributes.yaml (define_v5.0)."""

import asyncio
import copy
import importlib.util
import json
import os
import re
import subprocess
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore[import-not-found]
except ImportError:
    yaml = None  # Pure-Python YAML serializer fallback for system Python without PyYAML


MAX_FINGERPRINT_CHARS = 24000
OVERLAY_SCHEMA_VERSION = "attribute-overlay.v1"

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

# run_workflow's finish tool compiler rejects $defs/$ref JSON pointers, so inline all schemas.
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

_REFINE_PATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "path": {
            "type": "string",
            "description": "Exact dot-path of an inherited attribute in Parent_Effective_Schema (e.g. 'dimensions.seat_height').",
        },
        "description": {"type": ["string", "null"]},
        "enum": {
            "type": ["array", "null"],
            "items": {"type": "string"},
        },
        "unit_enum": {
            "type": ["array", "null"],
            "items": {"type": "string"},
        },
        "x-dcl-meta": {
            "type": ["object", "null"],
            "properties": copy.deepcopy(_DCL_META_SCHEMA["properties"]),
            "required": list(_DCL_META_SCHEMA["required"]),
            "additionalProperties": False,
        },
    },
    "required": ["path", "description", "enum", "unit_enum", "x-dcl-meta"],
    "additionalProperties": False,
}

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "inherit": {
            "type": "boolean",
            "description": "True to inherit Parent_Effective_Schema (default is-a); False to reset inheritance for non-is-a subtrees (parts, accessories, chemicals).",
        },
        "exclude": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Dot-paths of inherited parent fields to remove on this level ([] if none).",
        },
        "refine": {
            "type": "array",
            "items": _REFINE_PATCH_SCHEMA,
            "description": "Targeted patches (description/enum/unit_enum/x-dcl-meta reweight) on existing inherited dot-paths ([] if none).",
        },
        "add": {
            "type": "array",
            "items": _ATTR_DEF_L1_SCHEMA,
            "description": "New differential attributes for this level ([] for empty identity delta when parents cover everything).",
        },
    },
    "required": ["inherit", "exclude", "refine", "add"],
    "additionalProperties": False,
}

_YAML_RESERVED = frozenset({"true", "false", "null", "yes", "no", "on", "off", "y", "n", "~"})
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def _convert_attributes(
    inferred_attributes: list[dict[str, Any]],
    *,
    expand_units: bool,
) -> dict[str, dict[str, Any]]:
    """Shared converter from AttributeDefL1/L2/L3 list to logical overlay dict or expanded storage dict."""
    result: dict[str, dict[str, Any]] = {}
    for attr in inferred_attributes:
        if not isinstance(attr, dict):
            continue
        name = attr.get("name")
        if not name or not str(name).strip():
            continue
        name_str = str(name).strip()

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
            if expand_units:
                base_desc = entry.get("description") or name_str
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
            else:
                entry["unit_enum"] = clean_unit_enum
        elif attr_type == "object":
            if isinstance(child_props, list) and child_props:
                entry["properties"] = _convert_attributes(child_props, expand_units=expand_units)
            elif isinstance(child_props, dict) and child_props:
                entry["properties"] = child_props
        elif attr_type == "array":
            items_type = attr.get("items_type") or "string"
            if items_type == "object" and isinstance(child_props, list) and child_props:
                entry["items"] = {
                    "type": "object",
                    "properties": _convert_attributes(child_props, expand_units=expand_units),
                }
            else:
                entry["items"] = {"type": items_type}

        result[name_str] = entry
    return result


def _convert_attributes_to_storage(
    inferred_attributes: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Convert AttributeDefL1/L2/L3 list into expanded storage dict (parity with catalog-model-srv)."""
    return _convert_attributes(inferred_attributes, expand_units=True)


def _convert_attributes_to_overlay_dict(
    inferred_attributes: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Convert AttributeDefL1/L2/L3 list into compact logical dict with unit_enum (attribute-overlay.v1)."""
    return _convert_attributes(inferred_attributes, expand_units=False)


def _validate_node_tree(nodes: dict[str, dict[str, Any]], cid: str, *, require_expanded: bool) -> None:
    def _check_node(node_name: str, node_def: Any, depth: int) -> None:
        if not isinstance(node_def, dict):
            raise RuntimeError(f"[{cid}] Node '{node_name}' must be a mapping.")
        max_depth = 4 if require_expanded else 3
        if depth > max_depth:
            raise RuntimeError(f"[{cid}] Excessive nesting depth ({depth}) at '{node_name}'.")
        if require_expanded and "unit_enum" in node_def:
            raise RuntimeError(f"[{cid}] Unexpanded 'unit_enum' found at '{node_name}'.")
        meta = node_def.get("x-dcl-meta")
        if not isinstance(meta, dict) or not all(
            k in meta for k in ("criticality", "objectivity", "origin")
        ):
            raise RuntimeError(f"[{cid}] Missing valid x-dcl-meta at '{node_name}'.")
        ntype = node_def.get("type")
        if not ntype:
            raise RuntimeError(f"[{cid}] Missing 'type' at '{node_name}'.")
        if ntype == "object":
            props = node_def.get("properties")
            if isinstance(props, dict):
                if not props:
                    raise RuntimeError(f"[{cid}] Empty 'properties' on object '{node_name}'.")
                for child_k, child_v in props.items():
                    _check_node(f"{node_name}.{child_k}", child_v, depth + 1)
        items = node_def.get("items")
        if isinstance(items, dict) and isinstance(items.get("properties"), dict):
            for child_k, child_v in items["properties"].items():
                _check_node(f"{node_name}[].{child_k}", child_v, depth + 1)

    for root_k, root_v in nodes.items():
        _check_node(root_k, root_v, 1)


def _validate_storage_schema(storage: dict[str, dict[str, Any]], cid: str) -> None:
    """Validate structural invariants of converted expanded storage dict."""
    if not isinstance(storage, dict) or not storage:
        raise RuntimeError(f"Converted attributes schema for '{cid}' is empty.")
    _validate_node_tree(storage, cid, require_expanded=True)


def _build_overlay_envelope(result: dict[str, Any], cid: str) -> dict[str, Any]:
    """Convert structured RESULT_SCHEMA output into attribute-overlay.v1 YAML dict."""
    if not isinstance(result, dict):
        raise RuntimeError(f"Worker for {cid} returned non-dict result: {type(result).__name__}")

    inherit_raw = result.get("inherit", True)
    if not isinstance(inherit_raw, bool):
        raise RuntimeError(f"[{cid}] Field 'inherit' must be boolean, got {type(inherit_raw).__name__}")

    exclude_raw = result.get("exclude") or []
    if not isinstance(exclude_raw, list):
        raise RuntimeError(f"[{cid}] Field 'exclude' must be a list.")
    exclude_clean = [str(p).strip() for p in exclude_raw if isinstance(p, str) and p.strip()]

    refine_raw = result.get("refine") or []
    if not isinstance(refine_raw, list):
        raise RuntimeError(f"[{cid}] Field 'refine' must be a list.")
    refine_dict: dict[str, dict[str, Any]] = {}
    for item in refine_raw:
        if not isinstance(item, dict):
            raise RuntimeError(f"[{cid}] Entry in 'refine' must be a dict.")
        dot_path = str(item.get("path") or "").strip()
        if not dot_path:
            raise RuntimeError(f"[{cid}] Entry in 'refine' has empty 'path'.")
        patch: dict[str, Any] = {}
        if item.get("description") is not None:
            desc = str(item["description"]).strip()
            if desc:
                patch["description"] = desc
        if item.get("enum") is not None:
            enum_vals = [str(v).strip() for v in item["enum"] if isinstance(v, str) and v.strip()]
            if enum_vals:
                patch["enum"] = enum_vals
        if item.get("unit_enum") is not None:
            unit_vals = [
                str(u).strip() for u in item["unit_enum"] if isinstance(u, str) and u.strip()
            ]
            if unit_vals:
                patch["unit_enum"] = unit_vals
        if item.get("x-dcl-meta") is not None:
            patch["x-dcl-meta"] = item["x-dcl-meta"]
        if not patch:
            raise RuntimeError(f"[{cid}] Empty refine patch for path '{dot_path}'.")
        refine_dict[dot_path] = patch

    add_raw = result.get("add") or []
    if not isinstance(add_raw, list):
        raise RuntimeError(f"[{cid}] Field 'add' must be a list.")
    add_dict = _convert_attributes_to_overlay_dict(add_raw)
    if add_dict:
        _validate_node_tree(add_dict, cid, require_expanded=False)

    envelope: dict[str, Any] = {"schema_version": OVERLAY_SCHEMA_VERSION}
    if inherit_raw is False:
        envelope["inherit"] = False
    if exclude_clean:
        envelope["exclude"] = exclude_clean
    if refine_dict:
        envelope["refine"] = refine_dict
    if add_dict:
        envelope["add"] = add_dict
    return envelope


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


def _run_cli_schemas(catalog_root: str, args_list: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        ["adpilot-catalog-cli", "schemas", *args_list],
        cwd=catalog_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=check,
    )


def _resolve_parents_schema(catalog_root: str, cid: str) -> dict[str, Any]:
    proc = _run_cli_schemas(
        catalog_root,
        ["resolve", "--category", cid, "--parents-only", "--format", "json"],
        check=True,
    )
    return json.loads(proc.stdout)


def _load_observability_recorder(observability_dir: str | None = None):
    candidates = []
    if observability_dir:
        candidates.append(Path(observability_dir) / "record_run.py")
    candidates.append(Path("c:/git/dcl-adpilot/observability/record_run.py"))
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("dcl_adpilot_obs_record_run", str(cand))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    return None


def _build_node_prompt(
    node: dict[str, Any],
    reference_text: str,
    fp_text: str,
    parent_resolved: dict[str, Any],
    run_id: str | None = None,
    *,
    json_only_output: bool = False,
) -> str:
    ancestors = node.get("ancestors") or []
    siblings = node.get("siblings") or []
    is_leaf = bool(node.get("is_leaf", False))
    level = int(node.get("level", 1))
    cid = node["category_id"]

    if level == 0 or cid == "__ROOT__":
        node_kind = "корневая конституция каталога (L0)"
        scope_guidance = (
            "Целевой узел — КОРЕНЬ КАТАЛОГА (L0): задай только предельно универсальные конституционные "
            "атрибуты всего каталога (без отраслевой специфики отдельных веток)."
        )
    elif is_leaf:
        node_kind = "листовая категория"
        scope_guidance = (
            "Целевой узел — ЛИСТОВАЯ категория: синтезируй ТОЛЬКО дифференциальную дельту относительно "
            "`Parent_Effective_Schema` (либо пустую дельту ∅ при достаточности предков, либо `inherit: false` "
            "для нетаксономической ветки вроде запчастей/чехлов/химии). НЕ дублируй оси предков!"
        )
    else:
        node_kind = "промежуточная (родительская) категория"
        scope_guidance = (
            "Целевой узел — ПРОМЕЖУТОЧНАЯ (нелистовая) категория: синтезируй ТОЛЬКО общую для всего "
            "дочернего поддерева дельту поверх `Parent_Effective_Schema`, не перетягивая узкие поля "
            "отдельных листьев и не дублируя уже унаследованные от предков оси."
        )

    parent_logical = parent_resolved.get("effective_logical") or {}
    parent_sources = parent_resolved.get("sources") or {}
    parent_section = (
        json.dumps(
            {
                "effective_logical": parent_logical,
                "sources": parent_sources,
            },
            ensure_ascii=False,
            indent=2,
        )
        if parent_logical
        else "{}"
    )

    header = f"Task: DEFINE | category_id={cid} | run_id={run_id or 'none'}\n"
    if json_only_output:
        exec_rule = (
            "- НЕ вызывай никакие инструменты чтения, редактирования файлов или выполнения команд.\n"
            '- Верни ТОЛЬКО один валидный JSON-объект (без текста до/после и без ```json обёртки) в строгом контракте `{"inherit": bool, "exclude": [...], "refine": [...], "add": [...]}`.\n'
            "- Каждый элемент `add[]` должен содержать ключи `name`, `type`, `description`, `enum`, `items_type`, `unit_enum`, `properties`, `x-dcl-meta` (`null` для неиспользуемых; на листьях L3 `properties` не требуется)."
        )
    else:
        exec_rule = (
            "- НЕ вызывай никакие инструменты чтения, редактирования файлов или выполнения команд.\n"
            '- Всю дельту верни ОДНИМ вызовом инструмента `finish` в строгом JSON-контракте `{"inherit": ..., "exclude": [...], "refine": [...], "add": [...]}`.'
        )

    return f"""{header}Выполни дифференциальную операцию `DEFINE Entity('Attribute_Schema') FROM Entity('Market_Context_Fingerprint'), Parent_Effective_Schema USING AXES_MODEL` (контракт `define_v5.0`) для одной товарной категории каталога AdPilot.

ВАЖНО:
{exec_rule}
- Каждый узел в `add` обязан содержать `x-dcl-meta`, а неиспользуемые поля (`enum`, `items_type`, `unit_enum`, `properties`) должны быть `null`.
- Все измеримые числовые характеристики задавай с непустым `unit_enum` (НЕ создавай вручную `{{value, unit}}` и не пиши единицы в ключе или `description`).
- НЕ дублируй в `add` поля, уже присутствующие в `Parent_Effective_Schema` (для корректировки используй `refine`, для снятия — `exclude`, для сброса не-`is-a` ветки — `inherit: false`; если предков достаточно — верни пустую дельту `inherit: true, exclude: [], refine: [], add: []`).
- {scope_guidance}

---
# Регламент синтеза схемы атрибутов (`define_v5.0` + 3-Осевая Модель)
{reference_text}

---
# Метаданные целевой категории
- `category_id`: `{cid}`
- `name_ru`: {node.get('name_ru') or ''}
- `name_en`: {node.get('name_en') or ''}
- `description_ru`: {node.get('description_ru') or ''}
- `level`: L{level} ({node_kind})
- `path`: `{node.get('path') or ''}`
- Цепочка предков: {_format_ancestors(ancestors)}

## Смежные категории того же уровня (Siblings)
{_format_siblings(siblings)}

---
# Унаследованная эффективная схема предков (`Parent_Effective_Schema`)
```json
{parent_section}
```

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

catalog_root_raw = plan.get("catalog_root")
if not catalog_root_raw:
    raise ValueError("Plan JSON is missing 'catalog_root'.")
catalog_root = str(Path(catalog_root_raw).resolve())

reference_text = reference_path.read_text(encoding="utf-8").strip()
backend = str(args.get("backend") or "antigravity").strip().lower()
if backend not in {"antigravity", "codex"}:
    raise ValueError(f"Unsupported backend: {backend!r}; expected 'antigravity' or 'codex'")

model_tier = str(args.get("model_tier") or "pro")
codex_model = str(args.get("codex_model")).strip() if args.get("codex_model") else None
codex_effort = str(args.get("codex_effort") or "low").strip().lower() if backend == "codex" else None
codex_ws_url = str(args.get("codex_ws_url")).strip() if args.get("codex_ws_url") else None
concurrency = max(1, int(args.get("concurrency", 4)))
skip_missing_fp = bool(args.get("skip_missing_fingerprint", False))

record_observability = bool(args.get("record_observability", True))
observability_dir = str(args.get("observability_dir") or "c:/git/dcl-adpilot/observability").strip()
obs_mod = _load_observability_recorder(observability_dir)
if backend == "codex" and obs_mod is None:
    raise RuntimeError("Codex backend requires observability/record_run.py helper.")
codex_companion = (
    obs_mod.resolve_default_codex_companion(args.get("codex_companion"))
    if backend == "codex" and obs_mod is not None
    else ""
)
batch_started = time.monotonic()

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
    node_started = time.monotonic()
    node_wall_started = time.time()
    cid = node["category_id"]
    fp_text = _read_fingerprint(node)
    if not fp_text:
        log(f"Skipped {cid}: missing category_fingerprint.md")
        return None

    parent_resolved = _resolve_parents_schema(catalog_root, cid)
    run_id = uuid.uuid4().hex[:12]
    prompt = _build_node_prompt(
        node,
        reference_text,
        fp_text,
        parent_resolved,
        run_id=run_id,
        json_only_output=(backend == "codex"),
    )

    target_path = Path(node["target_file"])
    target_path.parent.mkdir(parents=True, exist_ok=True)

    last_error = ""
    envelope: dict[str, Any] = {}
    yaml_text = ""
    resolved_self: dict[str, Any] = {}
    resolved_model_id: str | None = None
    resolved_effort: str | None = None
    attempt_usages: list[dict[str, Any]] = []

    for attempt in (1, 2):
        attempt_prompt = (
            prompt
            if attempt == 1
            else (
                f"{prompt}\n\n---\n# ОШИБКА ВАЛИДАЦИИ ПРЕДЫДУЩЕЙ ПОПЫТКИ (ИСПРАВЬ)\n"
                f"Предыдущий оверлей не прошёл проверку `adpilot-catalog-cli schemas resolve --category {cid}`:\n"
                f"{last_error}\n"
                "Устрани причину (дублирование предка в `add`, несуществующий dot-путь в `exclude`/`refine`, глубину > 3 или невалидную мета-разметку) и верни исправленный результат."
            )
        )
        if backend == "codex":
            raw_output, resolved_model_id, resolved_effort, raw_usage = await obs_mod.run_codex_task_async(
                prompt=attempt_prompt,
                cwd=catalog_root,
                companion_path=codex_companion,
                codex_model=codex_model,
                codex_effort=codex_effort,
                codex_ws_url=codex_ws_url,
            )
            if raw_usage:
                attempt_usages.append({"token_usage": raw_usage})
        else:
            result = await agent(
                prompt=attempt_prompt,
                schema=RESULT_SCHEMA,
                role=f"Define {cid} [{run_id}]" if attempt == 1 else f"Define {cid} retry [{run_id}]",
                type_name="self",
                workspace="inherit",
                model=model_tier,
            )
            if obs_mod is not None:
                resolved_model_id, agy_usage = obs_mod.resolve_antigravity_worker_meta(
                    run_id,
                    node_wall_started,
                    parent_conversation_id=globals().get("CONVERSATION_ID"),
                    model_tier=model_tier,
                )
                if agy_usage:
                    attempt_usages.append({"token_usage": agy_usage})

        try:
            parsed_result = obs_mod.extract_json_object(raw_output) if backend == "codex" else result
            envelope = _build_overlay_envelope(parsed_result, cid)
            yaml_text = _serialize_yaml(envelope)
            target_path.write_text(yaml_text, encoding="utf-8")
            val_proc = _run_cli_schemas(
                catalog_root,
                ["resolve", "--category", cid, "--format", "json"],
                check=False,
            )
            if val_proc.returncode == 0:
                resolved_self = json.loads(val_proc.stdout)
                break
            last_error = (val_proc.stderr or val_proc.stdout or f"exit {val_proc.returncode}").strip()
        except Exception as exc:
            last_error = str(exc)

        log(f"Validation failed for {cid} on attempt {attempt}: {last_error}")
        if attempt == 2:
            raise RuntimeError(f"Failed to produce valid overlay for '{cid}' after retry: {last_error}")

    effective_attrs_count = int(resolved_self.get("leaf_attributes", 0))
    add_count = len(envelope.get("add") or {})
    elapsed = round(time.monotonic() - node_started, 2)
    token_usage = obs_mod.aggregate_token_usage(attempt_usages) if (obs_mod and attempt_usages) else None
    log(
        f"Wrote overlay {cid} -> {target_path.as_posix()} "
        f"(inherit={envelope.get('inherit', True)}, add={add_count}, "
        f"exclude={len(envelope.get('exclude') or [])}, refine={len(envelope.get('refine') or {})}, "
        f"effective_leaf_attrs={effective_attrs_count}, {elapsed}s)"
    )
    return {
        "category_id": cid,
        "level": node.get("level"),
        "target_file": target_path.as_posix(),
        "inherit": envelope.get("inherit", True),
        "add_count": add_count,
        "exclude_count": len(envelope.get("exclude") or []),
        "refine_count": len(envelope.get("refine") or {}),
        "effective_leaf_attributes": effective_attrs_count,
        "chars": len(yaml_text),
        "model_id": resolved_model_id,
        "model_tier": model_tier if backend == "antigravity" else None,
        "reasoning_effort": resolved_effort if backend == "codex" else None,
        "elapsed_sec": elapsed,
        "token_usage": token_usage,
        "status": "ok",
    }


async def _run_level(level_group: dict[str, Any]) -> list[dict[str, Any]]:
    lvl = level_group.get("level")
    nodes = level_group.get("nodes") or []
    phase(f"Level L{lvl} ({len(nodes)} nodes, backend={backend})")
    if backend == "codex":
        sem = asyncio.Semaphore(concurrency)

        async def _run_limited(n: dict[str, Any]) -> dict[str, Any] | None:
            async with sem:
                return await _run_node(n)

        chunk_results = list(await asyncio.gather(*(_run_limited(node) for node in nodes)))
        return [item for item in chunk_results if item is not None]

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

branch_id = str(plan.get("branch_id") or "ALL")
compile_stdout = ""
if generated_files:
    phase(f"Compiling effective schemas for branch {branch_id}")
    compile_proc = _run_cli_schemas(
        catalog_root,
        ["compile", "--branch", branch_id],
        check=True,
    )
    compile_stdout = compile_proc.stdout.strip()

total_elapsed = round(time.monotonic() - batch_started, 2)
resolved_models = sorted({r["model_id"] for r in generated_files if r.get("model_id")})
tokens_total = obs_mod.aggregate_token_usage(generated_files) if obs_mod else None
obs_info = None
if record_observability and obs_mod is not None:
    try:
        duration_ms = int(round(total_elapsed * 1000))
        worker_cpu_ms = int(round(sum(float(r.get("elapsed_sec") or 0) for r in generated_files) * 1000))
        executor_name = "codex" if backend == "codex" else "agy_workflow"
        catalog_id = obs_mod.resolve_catalog_id(catalog_root)
        include_ancestors = bool(plan.get("include_ancestors", False))
        obs_info = obs_mod.record_skill_run(
            {
                "skill": "adpilot-catalog-define",
                "dcl_operation": "define_v5.0",
                "catalog_id": catalog_id,
                "branch_id": branch_id,
                "include_ancestors": include_ancestors,
                "executor": executor_name,
                "model": (
                    resolved_models[0]
                    if len(resolved_models) == 1
                    else (",".join(resolved_models) or codex_model or model_tier)
                ),
                "model_tier": model_tier if backend == "antigravity" else None,
                "effort": codex_effort if backend == "codex" else None,
                "concurrency": concurrency,
                "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "duration_ms": duration_ms,
                "worker_wall_ms": duration_ms,
                "worker_cpu_ms": worker_cpu_ms,
                "speedup": round(worker_cpu_ms / duration_ms, 2) if duration_ms > 0 else None,
                "outcome": "ok" if len(generated_files) == int((plan.get("summary") or {}).get("to_generate", len(generated_files))) else "partial",
                "items_total": len(generated_files),
                "items_succeeded": len(generated_files),
                "items_failed": 0,
                "tokens": tokens_total,
                "catalog_commit": obs_mod.resolve_git_commit(catalog_root),
                "tags": [catalog_id, branch_id, executor_name],
                "items": generated_files,
            },
            observability_dir,
        )
    except Exception as exc:
        log(f"Observability warning: {exc}")

summary = {
    "branch_id": branch_id,
    "backend": backend,
    "model_tier": model_tier if backend == "antigravity" else None,
    "codex_effort": codex_effort if backend == "codex" else None,
    "resolved_models": resolved_models,
    "concurrency": concurrency,
    "levels_processed": len(levels),
    "total_generated": len(generated_files),
    "elapsed_sec": total_elapsed,
    "tokens": tokens_total,
    "observability": obs_info,
    "compile_output": compile_stdout,
    "files": generated_files,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
