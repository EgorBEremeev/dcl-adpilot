"""Pre-built run_workflow script for batch DESCRIBE Entity('Item_Record')."""

import asyncio
import importlib.util
import json
import subprocess
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_FINGERPRINT_CHARS = 16000
MAX_SCHEMA_CHARS = 12000
MAX_ITEM_CHARS = 16000

# run_workflow's finish tool compiler rejects $defs/$ref JSON pointers, so keep schema inline.
RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "entries": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "lang": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                },
                "required": ["lang", "title", "description"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["entries"],
    "additionalProperties": False,
}


def _load_workflow_runtime():
    candidates: list[Path] = []
    if "__file__" in globals():
        for parent in Path(__file__).resolve().parents:
            candidates.append(parent / ".agents" / "lib" / "workflow_runtime.py")
    candidates.append(Path("c:/git/dcl-adpilot/.agents/lib/workflow_runtime.py"))
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("dcl_adpilot_workflow_runtime", str(cand))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    raise RuntimeError("Missing shared workflow runtime: .agents/lib/workflow_runtime.py")


_rt = _load_workflow_runtime()
_resolve_antigravity_worker_model = _rt.resolve_antigravity_worker_model
_extract_json_object = _rt.extract_json_object
_is_codex_status_ok = _rt.is_codex_status_ok
_is_concrete_model_id = _rt.is_concrete_model_id
_read_truncated = _rt.read_truncated


def _build_describe_prompt(
    item: dict[str, Any],
    target_languages: list[str],
    reference_text: str,
    item_yaml_text: str,
    schema_text: str,
    fingerprint_text: str,
    run_id: str | None = None,
    *,
    json_only_output: bool = False,
) -> str:
    langs_csv = ", ".join(target_languages)
    header = f"Task: DESCRIBE | part_id={item.get('part_id')} | run_id={run_id or 'none'}\n"
    if json_only_output:
        exec_rule = (
            "НЕ используй файловые инструменты, shell-команды и НЕ редактируй файлы — все входные данные переданы ниже.\n"
            'Верни СТРОГО один JSON-объект без пояснений и без markdown-разметки в формате: '
            '{"entries": [{"lang": "<lang>", "title": "<title>", "description": "<description>"}]}.\n\n'
        )
    else:
        exec_rule = (
            "НЕ используй файловые инструменты и CLI — все входные данные переданы ниже; просто верни результат через `finish`.\n\n"
        )
    return (
        f"{header}"
        "Выполни задачу DESCRIBE Entity('Item_Record') для одного товара.\n"
        f"{exec_rule}"
        f"<guide>\n{reference_text}\n</guide>\n\n"
        f"<target_languages>{langs_csv}</target_languages>\n\n"
        f"<item_metadata>\npart_id: {item.get('part_id')}\ncategory_id: {item.get('category_id')}\n</item_metadata>\n\n"
        f"<item_yaml>\n{item_yaml_text}\n</item_yaml>\n\n"
        f"<effective_schema>\n{schema_text or '(отсутствует)'}\n</effective_schema>\n\n"
        f"<category_fingerprint>\n{fingerprint_text or '(отсутствует)'}\n</category_fingerprint>\n\n"
        "ТРЕБОВАНИЯ К РЕЗУЛЬТАТУ:\n"
        f"1. Сформируй по одной записи в `entries` для КАЖДОГО языка из [{langs_csv}].\n"
        "2. Опирайся только на подтверждённые факты из <item_yaml> (включая `draft_record` и заполненные атрибуты). Не выдумывай факты.\n"
        "3. `description` — чистый многострочный текст без HTML-тегов и без рыночных строк доставки/оплаты.\n"
        "4. Для размеров используй обычную латинскую `x` с пробелами (`42 x 39.5 см`)."
    )


def _patch_base_content_via_cli(
    item_file: str,
    lang: str,
    entry_payload: dict[str, Any],
    *,
    model_id: str | None = None,
    model_tier: str | None = None,
    reasoning_effort: str | None = None,
) -> None:
    tmp_file: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".json",
            encoding="utf-8",
            delete=False,
        ) as handle:
            tmp_file = Path(handle.name)
            json.dump(entry_payload, handle, ensure_ascii=False)

        cmd = [
            "adpilot-inventory-cli",
            "item",
            "patch-section",
            "--file",
            item_file,
            "--section",
            "base_content",
            "--entry-key",
            lang,
            "--payload-file",
            str(tmp_file),
        ]
        if _is_concrete_model_id(model_id):
            cmd.extend(["--model-id", str(model_id).strip()])
        if model_tier:
            cmd.extend(["--model-tier", str(model_tier).strip()])
        if reasoning_effort:
            cmd.extend(["--reasoning-effort", str(reasoning_effort).strip()])

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"adpilot-inventory-cli failed for {item_file} [{lang}]: "
                f"{(proc.stderr or proc.stdout).strip()}"
            )
    finally:
        if tmp_file is not None and tmp_file.exists():
            tmp_file.unlink(missing_ok=True)


plan_path_raw = args.get("plan_path")
if not plan_path_raw:
    raise ValueError("Missing required workflow arg: 'plan_path'")

plan_path = Path(plan_path_raw).resolve()
plan = json.loads(plan_path.read_text(encoding="utf-8"))
if plan.get("schema_version") != "inventory-batch-plan.v1":
    raise ValueError(
        f"Unsupported plan schema_version: {plan.get('schema_version')!r}; expected 'inventory-batch-plan.v1'"
    )
if plan.get("operation") != "describe":
    raise ValueError(
        f"Unsupported plan operation: {plan.get('operation')!r}; expected 'describe'"
    )

default_ref = (
    Path("c:/git/dcl-adpilot/.agents/skills/adpilot-item-describe/references/item-describe-guide.md")
)
reference_path = Path(args.get("reference_path") or default_ref).resolve()
reference_text = reference_path.read_text(encoding="utf-8").strip()

cfg = _rt.parse_backend_config(
    args,
    default_model_tier="inherit",
    default_codex_effort="low",
    default_concurrency=4,
)
backend = cfg["backend"]
model_tier = cfg["model_tier"]
codex_model = cfg["codex_model"]
codex_effort = cfg["codex_effort"]
codex_ws_url = cfg["codex_ws_url"]
codex_companion = cfg["codex_companion"]
codex_timeout_sec = cfg["codex_timeout_sec"]
concurrency = cfg["concurrency"]
record_observability = cfg["record_observability"]
observability_dir = cfg["observability_dir"]

default_langs = list(plan.get("base_languages") or ["ru", "en"])
catalog_root = str(plan.get("catalog_root") or Path.cwd())
items = list(plan.get("items") or [])
batch_started = time.monotonic()

label_model = codex_model or "codex-default" if backend == "codex" else model_tier
phase(f"Batch DESCRIBE ({len(items)} items, backend={backend}, model={label_model}, concurrency={concurrency})")


async def _run_item_antigravity(item: dict[str, Any]) -> dict[str, Any]:
    item_started = time.monotonic()
    item_wall_started = time.time()
    part_id = str(item.get("part_id") or Path(item["item_file"]).stem)
    run_id = uuid.uuid4().hex[:12]
    target_langs = (
        list(item["missing_languages"])
        if plan.get("mode") == "missing" and item.get("missing_languages")
        else list(default_langs)
    )
    item_yaml_text = _read_truncated(item.get("item_file"), MAX_ITEM_CHARS)
    schema_text = _read_truncated(item.get("effective_schema_file") or item.get("attributes_file"), MAX_SCHEMA_CHARS)
    fp_text = _read_truncated(item.get("fingerprint_file"), MAX_FINGERPRINT_CHARS)

    prompt = _build_describe_prompt(
        item=item,
        target_languages=target_langs,
        reference_text=reference_text,
        item_yaml_text=item_yaml_text,
        schema_text=schema_text,
        fingerprint_text=fp_text,
        run_id=run_id,
    )
    result = await agent(
        prompt=prompt,
        schema=RESULT_SCHEMA,
        role=f"Describe {part_id} [{run_id}]",
        type_name="self",
        workspace="inherit",
        model=model_tier,
    )

    resolved_model_id, token_usage = _rt.resolve_antigravity_worker_meta(
        run_id,
        item_wall_started,
        parent_conversation_id=globals().get("CONVERSATION_ID"),
        model_tier=model_tier,
        observability_dir=observability_dir,
    )
    if not _is_concrete_model_id(resolved_model_id):
        raise RuntimeError(
            f"Unable to resolve concrete Antigravity model_id for '{part_id}' (run_id={run_id}, tier={model_tier})."
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    entries_by_lang = {
        str(e.get("lang") or "").strip().lower(): e
        for e in (result.get("entries") or [])
        if str(e.get("lang") or "").strip()
    }
    written_langs: list[str] = []
    for lang in target_langs:
        entry = entries_by_lang.get(lang.lower())
        if not entry:
            raise ValueError(f"Worker output for '{part_id}' is missing language '{lang}'.")
        payload = {
            "title": str(entry["title"]).strip(),
            "description": str(entry["description"]).strip(),
            "x-content-meta": {
                "lang": lang,
                "model_id": resolved_model_id,
                "model_tier": model_tier,
                "updated_at": now_iso,
                "source_stage": "describe",
            },
        }
        _patch_base_content_via_cli(
            item["item_file"],
            lang,
            payload,
            model_id=resolved_model_id,
            model_tier=model_tier,
        )
        written_langs.append(lang)

    elapsed = round(time.monotonic() - item_started, 2)
    log(f"Described {part_id} ({', '.join(written_langs)}) in {elapsed}s [{resolved_model_id}]")
    return {
        "part_id": part_id,
        "category_id": item.get("category_id"),
        "item_file": item.get("item_file"),
        "languages": written_langs,
        "model_id": resolved_model_id,
        "model_tier": model_tier,
        "elapsed_sec": elapsed,
        "token_usage": token_usage,
        "status": "ok",
    }


async def _run_item_codex(
    item: dict[str, Any],
    sem: asyncio.Semaphore,
    active_ws_url: str | None,
) -> dict[str, Any]:
    async with sem:
        item_started = time.monotonic()
        part_id = str(item.get("part_id") or Path(item["item_file"]).stem)
        run_id = uuid.uuid4().hex[:12]
        target_langs = (
            list(item["missing_languages"])
            if plan.get("mode") == "missing" and item.get("missing_languages")
            else list(default_langs)
        )
        item_yaml_text = _read_truncated(item.get("item_file"), MAX_ITEM_CHARS)
        schema_text = _read_truncated(
            item.get("effective_schema_file") or item.get("attributes_file"), MAX_SCHEMA_CHARS
        )
        fp_text = _read_truncated(item.get("fingerprint_file"), MAX_FINGERPRINT_CHARS)

        prompt = _build_describe_prompt(
            item=item,
            target_languages=target_langs,
            reference_text=reference_text,
            item_yaml_text=item_yaml_text,
            schema_text=schema_text,
            fingerprint_text=fp_text,
            run_id=run_id,
            json_only_output=True,
        )
        raw_output, resolved_model_id, resolved_effort, token_usage = await _rt.run_codex_task_async(
            prompt=prompt,
            cwd=catalog_root,
            companion_path=codex_companion,
            codex_model=codex_model,
            codex_effort=codex_effort,
            codex_ws_url=active_ws_url,
            timeout_sec=codex_timeout_sec,
            require_concrete_model=True,
            observability_dir=observability_dir,
        )
        result = _extract_json_object(raw_output)

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        entries_by_lang = {
            str(e.get("lang") or "").strip().lower(): e
            for e in (result.get("entries") or [])
            if str(e.get("lang") or "").strip()
        }
        written_langs: list[str] = []
        for lang in target_langs:
            entry = entries_by_lang.get(lang.lower())
            if not entry:
                raise ValueError(f"Codex worker output for '{part_id}' is missing language '{lang}'.")
            meta: dict[str, Any] = {
                "lang": lang,
                "model_id": resolved_model_id,
                "updated_at": now_iso,
                "source_stage": "describe",
            }
            if resolved_effort:
                meta["reasoning_effort"] = resolved_effort
            payload = {
                "title": str(entry["title"]).strip(),
                "description": str(entry["description"]).strip(),
                "x-content-meta": meta,
            }
            _patch_base_content_via_cli(
                item["item_file"],
                lang,
                payload,
                model_id=resolved_model_id,
                reasoning_effort=resolved_effort,
            )
            written_langs.append(lang)

        elapsed = round(time.monotonic() - item_started, 2)
        log(f"Described {part_id} ({', '.join(written_langs)}) via Codex in {elapsed}s [{resolved_model_id}]")
        return {
            "part_id": part_id,
            "category_id": item.get("category_id"),
            "item_file": item.get("item_file"),
            "languages": written_langs,
            "model_id": resolved_model_id,
            "reasoning_effort": resolved_effort,
            "elapsed_sec": elapsed,
            "token_usage": token_usage,
            "status": "ok",
        }


async def _run_all_items() -> list[dict[str, Any]]:
    if backend == "codex":
        sem = asyncio.Semaphore(concurrency)
        async with _rt.codex_server_session(
            cwd=catalog_root,
            companion_path=codex_companion,
            codex_ws_url=codex_ws_url,
            enabled=bool(items),
        ) as active_ws_url:
            return list(await asyncio.gather(*(_run_item_codex(item, sem, active_ws_url) for item in items)))
    out: list[dict[str, Any]] = []
    for idx in range(0, len(items), concurrency):
        chunk = items[idx : idx + concurrency]
        out.extend(await parallel(chunk, _run_item_antigravity))
    return out


results = await _run_all_items()

total_elapsed = round(time.monotonic() - batch_started, 2)
resolved_models = sorted({r["model_id"] for r in results if r.get("model_id")})
tokens_total = _rt.aggregate_token_usage(results, observability_dir=observability_dir)
obs_info = _rt.record_batch_observability(
    enabled=record_observability,
    observability_dir=observability_dir,
    skill="adpilot-item-describe",
    dcl_operation="describe_v1.0",
    catalog_root=catalog_root,
    branch_id=str(plan.get("branch_id") or "ALL"),
    include_ancestors=False,
    backend=backend,
    model_tier=model_tier,
    codex_model=codex_model,
    codex_effort=codex_effort,
    concurrency=concurrency,
    total_elapsed=total_elapsed,
    items=results,
    items_total=len(items),
    resolved_models=resolved_models,
    log_fn=log,
)

summary = {
    "operation": "describe",
    "backend": backend,
    "branch_id": plan.get("branch_id"),
    "model_tier": model_tier if backend == "antigravity" else None,
    "codex_effort": codex_effort if backend == "codex" else None,
    "resolved_models": resolved_models,
    "concurrency": concurrency,
    "total_items": len(items),
    "succeeded": len(results),
    "failed": len(items) - len(results),
    "elapsed_sec": total_elapsed,
    "tokens": tokens_total,
    "observability": obs_info,
    "items": results,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
