"""Pre-built run_workflow script for top-down category_fingerprint.md generation."""

import asyncio
import importlib.util
import json
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
    node: dict,
    reference_text: str,
    run_id: str | None = None,
    *,
    markdown_only_output: bool = False,
) -> str:
    ancestors = node.get("ancestors") or []
    siblings = node.get("siblings") or []
    parent_label, parent_fp = _load_direct_parent_fingerprint(ancestors)

    parent_block = (
        f"## Отпечаток прямого родителя ({parent_label})\n\n{parent_fp}"
        if parent_fp
        else "## Отпечаток прямого родителя\nОтсутствует (корневой узел либо родительский файл не найден)."
    )

    node_kind = "листовая категория" if node.get("is_leaf") else "промежуточная (родительская) категория"
    header = f"Task: RECONSTRUCT | category_id={node['category_id']} | run_id={run_id or 'none'}\n"
    if markdown_only_output:
        exec_rule = (
            "- НЕ вызывай никакие инструменты чтения/редактирования файлов и НЕ выполняй команды.\n"
            "- Верни ТОЛЬКО готовый чистый Markdown-документ на русском языке без вступительных фраз и без обёртки тройными бэктиками.\n"
            "- Целевой объём: плотный аналитический обзор на 4 500–9 000 символов."
        )
    else:
        exec_rule = (
            "- НЕ вызывай никакие инструменты чтения/редактирования файлов и НЕ выполняй команды.\n"
            "- Всю работу верни ОДНИМ вызовом инструмента `finish` со строго структурированным JSON (`category_id`, `fingerprint_markdown`).\n"
            f"- Поле `category_id` должно точно равняться `{node['category_id']}`.\n"
            "- Поле `fingerprint_markdown` должно содержать готовый чистый Markdown-документ на русском языке без обёртки тройными бэктиками."
        )

    return f"""{header}Выполни однопроходную (one-shot) генерацию `Market_Context_Fingerprint` (`category_fingerprint.md`) для одной товарной категории каталога AdPilot.

ВАЖНО:
{exec_rule}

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

catalog_root = str(Path(plan.get("catalog_root") or Path.cwd()).resolve())
reference_text = reference_path.read_text(encoding="utf-8").strip()

backend = str(args.get("backend") or "antigravity").strip().lower()
if backend not in {"antigravity", "codex"}:
    raise ValueError(f"Unsupported backend: {backend!r}; expected 'antigravity' or 'codex'")

model_tier = str(args.get("model_tier") or "inherit")
codex_model = str(args.get("codex_model")).strip() if args.get("codex_model") else None
codex_effort = str(args.get("codex_effort") or "low").strip().lower() if backend == "codex" else None
codex_ws_url = str(args.get("codex_ws_url")).strip() if args.get("codex_ws_url") else None
concurrency = max(1, int(args.get("concurrency", 4)))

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

levels = plan.get("levels") or []
generated_files: list[dict[str, Any]] = []
batch_started = time.monotonic()


async def _run_node_antigravity(node: dict) -> dict:
    node_started = time.monotonic()
    node_wall_started = time.time()
    cid = node["category_id"]
    run_id = uuid.uuid4().hex[:12]
    prompt = _build_node_prompt(node, reference_text, run_id=run_id)
    result = await agent(
        prompt=prompt,
        schema=RESULT_SCHEMA,
        role=f"Fingerprint {cid} [{run_id}]",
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

    resolved_model_id, token_usage = (
        obs_mod.resolve_antigravity_worker_meta(
            run_id,
            node_wall_started,
            parent_conversation_id=globals().get("CONVERSATION_ID"),
            model_tier=model_tier,
        )
        if obs_mod is not None
        else (None, None)
    )
    elapsed = round(time.monotonic() - node_started, 2)
    log(f"Wrote {cid} -> {target_path.as_posix()} ({len(md_clean)} chars, {elapsed}s)")
    return {
        "category_id": cid,
        "level": node.get("level"),
        "target_file": target_path.as_posix(),
        "chars": len(md_clean),
        "model_id": resolved_model_id,
        "model_tier": model_tier,
        "elapsed_sec": elapsed,
        "token_usage": token_usage,
        "status": "ok",
    }


async def _run_node_codex(node: dict, sem: asyncio.Semaphore) -> dict:
    async with sem:
        node_started = time.monotonic()
        cid = node["category_id"]
        run_id = uuid.uuid4().hex[:12]
        prompt = _build_node_prompt(node, reference_text, run_id=run_id, markdown_only_output=True)
        raw_output, resolved_model_id, resolved_effort, token_usage = await obs_mod.run_codex_task_async(
            prompt=prompt,
            cwd=catalog_root,
            companion_path=codex_companion,
            codex_model=codex_model,
            codex_effort=codex_effort,
            codex_ws_url=codex_ws_url,
        )
        md_clean = _strip_outer_fences(raw_output)
        if not md_clean:
            raise RuntimeError(f"Codex worker for {cid} returned empty fingerprint_markdown.")

        target_path = Path(node["target_file"])
        target_path.parent.mkdir(parents=True, exist_ok=True)
        target_path.write_text(md_clean + "\n", encoding="utf-8")
        elapsed = round(time.monotonic() - node_started, 2)
        log(f"Wrote {cid} via Codex -> {target_path.as_posix()} ({len(md_clean)} chars, {elapsed}s)")
        return {
            "category_id": cid,
            "level": node.get("level"),
            "target_file": target_path.as_posix(),
            "chars": len(md_clean),
            "model_id": resolved_model_id,
            "reasoning_effort": resolved_effort,
            "elapsed_sec": elapsed,
            "token_usage": token_usage,
            "status": "ok",
        }


async def _run_level(level_group: dict) -> list[dict]:
    lvl = level_group.get("level")
    nodes = level_group.get("nodes") or []
    phase(f"Level L{lvl} ({len(nodes)} nodes, backend={backend})")
    if backend == "codex":
        sem = asyncio.Semaphore(concurrency)
        return list(await asyncio.gather(*(_run_node_codex(node, sem) for node in nodes)))
    level_outputs: list[dict] = []
    for idx in range(0, len(nodes), concurrency):
        chunk = nodes[idx : idx + concurrency]
        chunk_results = await parallel(chunk, _run_node_antigravity)
        level_outputs.extend(chunk_results)
    return level_outputs


all_level_results = await pipeline(levels, _run_level)
for lvl_res in all_level_results:
    generated_files.extend(lvl_res)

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
        branch_id = str(plan.get("branch_id") or "ALL")
        include_ancestors = bool(plan.get("include_ancestors", False))
        obs_info = obs_mod.record_skill_run(
            {
                "skill": "adpilot-catalog-fingerprint",
                "dcl_operation": "reconstruct_v2.3",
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
    "branch_id": plan.get("branch_id"),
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
    "files": generated_files,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
