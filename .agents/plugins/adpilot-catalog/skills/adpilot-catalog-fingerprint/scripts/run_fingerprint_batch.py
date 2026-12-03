"""Pre-built run_workflow script for top-down category_fingerprint.md generation."""

import json
import re
from pathlib import Path

RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "category_id": {"type": "string"},
        "fingerprint_markdown": {"type": "string"},
    },
    "required": ["category_id", "fingerprint_markdown"],
    "additionalProperties": False,
}

MAX_PARENT_CHARS = 12000


def _strip_outer_fences(text: str) -> str:
    cleaned = text.strip()
    match = re.match(r"^```(?:markdown|md)?\s*\n(.*?)\n```\s*$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return cleaned


def _format_siblings(siblings: list[dict]) -> str:
    if not siblings:
        return "- (нет смежных категорий на этом уровне)"
    return "\n".join(
        f"- `{sib.get('category_id', '')}` — {sib.get('name_ru') or sib.get('category_id', '')}"
        for sib in siblings
    )


def _format_ancestors(ancestors: list[dict]) -> str:
    if not ancestors:
        return "- (корневой уровень L1)"
    return " -> ".join(
        f"{anc.get('name_ru') or anc.get('category_id')} (`{anc.get('category_id')}`)"
        for anc in ancestors
    )


def _load_direct_parent_fingerprint(ancestors: list[dict]) -> tuple[str, str]:
    if not ancestors:
        return "", ""
    parent = ancestors[-1]
    parent_file = parent.get("fingerprint_file")
    parent_label = f"{parent.get('name_ru') or parent.get('category_id')} (`{parent.get('category_id')}`)"
    if not parent_file:
        return parent_label, ""
    fp_path = Path(parent_file)
    if not fp_path.is_file():
        return parent_label, ""
    content = fp_path.read_text(encoding="utf-8").strip()
    if len(content) > MAX_PARENT_CHARS:
        content = content[:MAX_PARENT_CHARS].rstrip() + "\n\n[...текст родительского отпечатка усечён по лимиту...]"
    return parent_label, content


def _build_node_prompt(node: dict, reference_text: str) -> str:
    ancestors = node.get("ancestors") or []
    siblings = node.get("siblings") or []
    parent_label, parent_fp = _load_direct_parent_fingerprint(ancestors)

    parent_block = (
        f"## Отпечаток прямого родителя ({parent_label})\n\n{parent_fp}"
        if parent_fp
        else "## Отпечаток прямого родителя\nОтсутствует (корневой узел либо родительский файл не найден)."
    )

    node_kind = "листовая категория" if node.get("is_leaf") else "промежуточная (родительская) категория"

    return f"""Выполни однопроходную (one-shot) генерацию `Market_Context_Fingerprint` (`category_fingerprint.md`) для одной товарной категории каталога AdPilot.

ВАЖНО:
- НЕ вызывай никакие инструменты чтения/редактирования файлов и НЕ выполняй команды.
- Всю работу верни ОДНИМ вызовом инструмента `finish` со строго структурированным JSON (`category_id`, `fingerprint_markdown`).
- Поле `category_id` должно точно равняться `{node['category_id']}`.
- Поле `fingerprint_markdown` должно содержать готовый чистый Markdown-документ на русском языке без обёртки тройными бэктиками.

---
# Регламент и ограничения
{reference_text}

---
# Данные целевого узла каталога
- `category_id`: `{node['category_id']}`
- `name_ru`: {node.get('name_ru') or ''}
- `name_en`: {node.get('name_en') or ''}
- `description_ru`: {node.get('description_ru') or ''}
- `level`: L{node.get('level')} ({node_kind})
- `path`: `{node.get('path') or ''}`
- Цепочка предков: {_format_ancestors(ancestors)}

## Смежные категории того же уровня (Siblings)
{_format_siblings(siblings)}

{parent_block}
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

reference_text = reference_path.read_text(encoding="utf-8").strip()
model_tier = args.get("model_tier") or "inherit"
concurrency = max(1, int(args.get("concurrency", 4)))

levels = plan.get("levels") or []
generated_files: list[dict] = []


async def _run_node(node: dict) -> dict:
    cid = node["category_id"]
    prompt = _build_node_prompt(node, reference_text)
    result = await agent(
        prompt=prompt,
        schema=RESULT_SCHEMA,
        role=f"Fingerprint {cid}",
        type_name="self",
        workspace="inherit",
        model=model_tier,
    )
    if not isinstance(result, dict):
        raise RuntimeError(f"Worker for {cid} returned non-dict result: {type(result).__name__}")

    md_raw = result.get("fingerprint_markdown") or ""
    md_clean = _strip_outer_fences(md_raw)
    if not md_clean:
        raise RuntimeError(f"Worker for {cid} returned empty fingerprint_markdown.")

    target_path = Path(node["target_file"])
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(md_clean + "\n", encoding="utf-8")
    log(f"Wrote {cid} -> {target_path.as_posix()} ({len(md_clean)} chars)")
    return {
        "category_id": cid,
        "level": node.get("level"),
        "target_file": target_path.as_posix(),
        "chars": len(md_clean),
    }


async def _run_level(level_group: dict) -> list[dict]:
    lvl = level_group.get("level")
    nodes = level_group.get("nodes") or []
    phase(f"Level L{lvl} ({len(nodes)} nodes)")
    level_outputs: list[dict] = []
    for idx in range(0, len(nodes), concurrency):
        chunk = nodes[idx : idx + concurrency]
        chunk_results = await parallel(chunk, _run_node)
        level_outputs.extend(chunk_results)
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
