"""Pre-built run_workflow script for batch DESCRIBE Entity('Item_Record')."""

import asyncio
import importlib.util
import json
import os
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

TIER_ALIASES = frozenset({"inherit", "flash", "flash_lite", "pro"})
FORBIDDEN_MODEL_ALIASES = frozenset({"", "auto", "unknown"}) | TIER_ALIASES
CODEX_MODEL_ALIASES = {"spark": "gpt-5.3-codex-spark"}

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


def _normalize_codex_model_alias(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return CODEX_MODEL_ALIASES.get(stripped.lower(), stripped)


def _is_concrete_model_id(value: str | None) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped:
        return False
    return stripped.lower() not in FORBIDDEN_MODEL_ALIASES


def _read_antigravity_transcript_model(transcript_path: Path | str) -> str | None:
    path = Path(transcript_path)
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for raw_line in reversed(lines):
        line = raw_line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and rec.get("type") == "PLANNER_RESPONSE":
            model = rec.get("model")
            if _is_concrete_model_id(model):
                return model.strip()
    return None


def _transcript_has_run_id(transcript_path: Path, run_id: str) -> bool:
    marker = f"run_id={run_id}"
    try:
        with transcript_path.open("r", encoding="utf-8", errors="replace") as handle:
            for _ in range(3):
                line = handle.readline()
                if not line:
                    break
                if marker in line:
                    return True
    except OSError:
        return False
    return False


def _resolve_antigravity_worker_transcript(
    run_id: str,
    min_mtime: float,
    *,
    parent_conversation_id: str | None = None,
    model_tier: str = "inherit",
    app_data_dir: Path | str | None = None,
) -> Path | None:
    base_dir = (
        Path(app_data_dir)
        if app_data_dir
        else Path(os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or (Path.home() / ".gemini" / "antigravity"))
    )
    brain_dir = base_dir / "brain"
    if brain_dir.is_dir():
        candidates: list[tuple[float, Path]] = []
        cutoff = min_mtime - 2.0
        for transcript_path in brain_dir.glob("*/.system_generated/logs/transcript.jsonl"):
            try:
                mtime = transcript_path.stat().st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                candidates.append((mtime, transcript_path))
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        for _, transcript_path in candidates:
            if _transcript_has_run_id(transcript_path, run_id):
                return transcript_path

    if str(model_tier or "").strip().lower() == "inherit":
        conv_id = (parent_conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        if conv_id:
            parent_transcript = brain_dir / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            if parent_transcript.is_file():
                return parent_transcript
    return None


def _resolve_antigravity_worker_model(
    run_id: str,
    min_mtime: float,
    *,
    parent_conversation_id: str | None = None,
    model_tier: str = "inherit",
    app_data_dir: Path | str | None = None,
) -> str | None:
    transcript_path = _resolve_antigravity_worker_transcript(
        run_id,
        min_mtime,
        parent_conversation_id=parent_conversation_id,
        model_tier=model_tier,
        app_data_dir=app_data_dir,
    )
    if transcript_path is not None:
        model = _read_antigravity_transcript_model(transcript_path)
        if _is_concrete_model_id(model):
            return model
    return None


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


def _read_codex_rollout_model(rollout_path: Path | str | None) -> tuple[str | None, str | None]:
    if not rollout_path:
        return None, None
    path = Path(rollout_path)
    if not path.is_file():
        return None, None

    latest_model: str | None = None
    latest_effort: str | None = None
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        rec_type = rec.get("type")
        payload = rec.get("payload")
        if not isinstance(payload, dict):
            continue
        if rec_type == "event_msg" and payload.get("type") == "thread_settings_applied":
            ts = payload.get("thread_settings")
            if isinstance(ts, dict):
                cand_model = _normalize_codex_model_alias(ts.get("model"))
                if _is_concrete_model_id(cand_model):
                    latest_model = cand_model
                cand_effort = ts.get("reasoning_effort") or ts.get("effort") or payload.get("effort")
                if isinstance(cand_effort, str) and cand_effort.strip():
                    latest_effort = cand_effort.strip().lower()
        elif rec_type == "turn_context":
            cand_model = _normalize_codex_model_alias(payload.get("model"))
            if _is_concrete_model_id(cand_model) and latest_model is None:
                latest_model = cand_model
            cand_effort = payload.get("effort") or payload.get("reasoning_effort")
            if isinstance(cand_effort, str) and cand_effort.strip() and latest_effort is None:
                latest_effort = cand_effort.strip().lower()
    return latest_model, latest_effort


def _is_codex_status_ok(status: Any) -> bool:
    """Accepts both numeric exit status 0 (codex-companion) and legacy string 'completed'."""
    if isinstance(status, bool):
        return False
    return status == 0 or status == "completed"


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if not text:
        raise ValueError("Empty response text from worker.")
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end <= start:
            raise
        parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected JSON object, got {type(parsed).__name__}.")
    return parsed


def _resolve_default_codex_companion(explicit_path: str | None = None) -> str:
    if explicit_path:
        return str(Path(explicit_path).resolve())
    candidates = [
        Path.home() / ".gemini" / "config" / "plugins" / "codex-plugin-agy" / "scripts" / "codex-companion.mjs",
        Path("c:/git/codex-plugin-agy/scripts/codex-companion.mjs"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return str(candidates[0])


def _read_truncated(path_str: str | None, limit: int) -> str:
    if not path_str:
        return ""
    p = Path(path_str)
    if not p.is_file():
        return ""
    text = p.read_text(encoding="utf-8", errors="replace").strip()
    if len(text) > limit:
        return text[:limit] + "\n...[truncated]"
    return text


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


async def _run_codex_describe_task(
    *,
    prompt: str,
    cwd: str,
    companion_path: str,
    codex_model: str | None,
    codex_effort: str | None,
    codex_ws_url: str | None,
) -> tuple[dict[str, Any], str, str | None, Any]:
    prompt_file: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            suffix=".txt",
            encoding="utf-8",
            delete=False,
        ) as handle:
            prompt_file = Path(handle.name)
            handle.write(prompt)

        cmd = [
            "node",
            companion_path,
            "task",
            "--cwd",
            cwd,
            "--fresh",
            "--json",
            "--prompt-file",
            str(prompt_file),
        ]
        if codex_ws_url:
            cmd.extend(["--ws-url", codex_ws_url])
        if codex_model:
            cmd.extend(["--model", codex_model])
        if codex_effort:
            cmd.extend(["--effort", codex_effort])

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_b, stderr_b = await proc.communicate()
        stdout_s = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_s = stderr_b.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            raise RuntimeError(f"codex-companion failed (exit={proc.returncode}): {stderr_s or stdout_s[:400]}")

        envelope = json.loads(stdout_s)
        if not _is_codex_status_ok(envelope.get("status")):
            raise RuntimeError(f"Codex task returned non-completed status: {envelope.get('status')!r}")

        parsed_result = _extract_json_object(envelope.get("rawOutput") or "")
        rollout_model, rollout_effort = _read_codex_rollout_model(envelope.get("threadPath"))
        resolved_model = rollout_model or _normalize_codex_model_alias(codex_model)
        if not _is_concrete_model_id(resolved_model):
            raise RuntimeError(
                "Unable to resolve concrete model_id from Codex threadPath or codex_model argument."
            )
        resolved_effort = rollout_effort or (codex_effort.strip().lower() if codex_effort else None)
        return parsed_result, resolved_model, resolved_effort, envelope.get("tokenUsage")
    finally:
        if prompt_file is not None and prompt_file.exists():
            prompt_file.unlink(missing_ok=True)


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

backend = str(args.get("backend") or "antigravity").strip().lower()
if backend not in {"antigravity", "codex"}:
    raise ValueError(f"Unsupported backend: {backend!r}; expected 'antigravity' or 'codex'")

model_tier = str(args.get("model_tier") or "inherit")
codex_model = str(args.get("codex_model")).strip() if args.get("codex_model") else None
codex_effort = str(args.get("codex_effort") or "low").strip().lower() if backend == "codex" else None
codex_ws_url = str(args.get("codex_ws_url")).strip() if args.get("codex_ws_url") else None
codex_companion = _resolve_default_codex_companion(args.get("codex_companion")) if backend == "codex" else ""
concurrency = max(1, int(args.get("concurrency", 4)))
default_langs = list(plan.get("base_languages") or ["ru", "en"])
catalog_root = str(plan.get("catalog_root") or Path.cwd())
items = list(plan.get("items") or [])
record_observability = bool(args.get("record_observability", True))
observability_dir = str(args.get("observability_dir") or "c:/git/dcl-adpilot/observability").strip()
obs_mod = _load_observability_recorder(observability_dir) if record_observability else None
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

    transcript_path = _resolve_antigravity_worker_transcript(
        run_id,
        item_wall_started,
        parent_conversation_id=globals().get("CONVERSATION_ID"),
        model_tier=model_tier,
    )
    resolved_model_id = (
        _read_antigravity_transcript_model(transcript_path)
        if transcript_path is not None
        else None
    )
    if not _is_concrete_model_id(resolved_model_id):
        raise RuntimeError(
            f"Unable to resolve concrete Antigravity model_id for '{part_id}' (run_id={run_id}, tier={model_tier})."
        )
    token_usage = obs_mod.read_antigravity_transcript_usage(transcript_path) if obs_mod else None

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


async def _run_item_codex(item: dict[str, Any], sem: asyncio.Semaphore) -> dict[str, Any]:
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
        result, resolved_model_id, resolved_effort, raw_usage = await _run_codex_describe_task(
            prompt=prompt,
            cwd=catalog_root,
            companion_path=codex_companion,
            codex_model=codex_model,
            codex_effort=codex_effort,
            codex_ws_url=codex_ws_url,
        )
        token_usage = obs_mod.normalize_token_usage(raw_usage) if obs_mod else raw_usage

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


results: list[dict[str, Any]] = []
if backend == "codex":
    sem = asyncio.Semaphore(concurrency)
    results = list(await asyncio.gather(*(_run_item_codex(item, sem) for item in items)))
else:
    for idx in range(0, len(items), concurrency):
        chunk = items[idx : idx + concurrency]
        chunk_results = await parallel(chunk, _run_item_antigravity)
        results.extend(chunk_results)

total_elapsed = round(time.monotonic() - batch_started, 2)
resolved_models = sorted({r["model_id"] for r in results if r.get("model_id")})
tokens_total = obs_mod.aggregate_token_usage(results) if obs_mod else None
obs_info = None
if obs_mod is not None:
    try:
        duration_ms = int(round(total_elapsed * 1000))
        worker_cpu_ms = int(round(sum(float(r.get("elapsed_sec") or 0) for r in results) * 1000))
        executor_name = "codex" if backend == "codex" else "agy_workflow"
        obs_info = obs_mod.record_skill_run(
            {
                "skill": "adpilot-item-describe",
                "dcl_operation": "describe_v1.0",
                "catalog_id": obs_mod.resolve_catalog_id(catalog_root),
                "branch_id": plan.get("branch_id") or "ALL",
                "include_ancestors": False,
                "executor": executor_name,
                "model": resolved_models[0] if len(resolved_models) == 1 else (",".join(resolved_models) or label_model),
                "model_tier": model_tier if backend == "antigravity" else None,
                "effort": codex_effort if backend == "codex" else None,
                "concurrency": concurrency,
                "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "duration_ms": duration_ms,
                "worker_wall_ms": duration_ms,
                "worker_cpu_ms": worker_cpu_ms,
                "speedup": round(worker_cpu_ms / duration_ms, 2) if duration_ms > 0 else None,
                "outcome": "ok" if len(results) == len(items) else "partial",
                "items_total": len(items),
                "items_succeeded": len(results),
                "items_failed": len(items) - len(results),
                "tokens": tokens_total,
                "catalog_commit": obs_mod.resolve_git_commit(catalog_root),
                "tags": [obs_mod.resolve_catalog_id(catalog_root), str(plan.get("branch_id") or "ALL"), executor_name],
                "items": results,
            },
            observability_dir,
        )
    except Exception as exc:
        log(f"Observability warning: {exc}")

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
