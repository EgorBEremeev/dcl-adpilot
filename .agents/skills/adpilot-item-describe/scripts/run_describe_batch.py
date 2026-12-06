"""Pre-built run_workflow script for batch DESCRIBE Entity('Item_Record')."""

import json
import subprocess
import tempfile
import time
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
) -> str:
    langs_csv = ", ".join(target_languages)
    return (
        "Выполни задачу DESCRIBE Entity('Item_Record') для одного товара.\n"
        "НЕ используй файловые инструменты и CLI — все входные данные переданы ниже; просто верни результат через `finish`.\n\n"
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

        proc = subprocess.run(
            [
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
            ],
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

model_tier = str(args.get("model_tier") or "inherit")
concurrency = max(1, int(args.get("concurrency", 4)))
default_langs = list(plan.get("base_languages") or ["ru", "en"])
items = list(plan.get("items") or [])
batch_started = time.monotonic()

phase(f"Batch DESCRIBE ({len(items)} items, model={model_tier}, concurrency={concurrency})")


async def _run_item(item: dict[str, Any]) -> dict[str, Any]:
    item_started = time.monotonic()
    part_id = str(item.get("part_id") or Path(item["item_file"]).stem)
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
    )
    result = await agent(
        prompt=prompt,
        schema=RESULT_SCHEMA,
        role=f"Describe {part_id}",
        type_name="self",
        workspace="inherit",
        model=model_tier,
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
                "model_id": model_tier,
                "updated_at": now_iso,
                "source_stage": "describe",
            },
        }
        _patch_base_content_via_cli(item["item_file"], lang, payload)
        written_langs.append(lang)

    elapsed = round(time.monotonic() - item_started, 2)
    log(f"Described {part_id} ({', '.join(written_langs)}) in {elapsed}s")
    return {
        "part_id": part_id,
        "category_id": item.get("category_id"),
        "item_file": item.get("item_file"),
        "languages": written_langs,
        "elapsed_sec": elapsed,
        "status": "ok",
    }


results: list[dict[str, Any]] = []
for idx in range(0, len(items), concurrency):
    chunk = items[idx : idx + concurrency]
    chunk_results = await parallel(chunk, _run_item)
    results.extend(chunk_results)

total_elapsed = round(time.monotonic() - batch_started, 2)
summary = {
    "operation": "describe",
    "branch_id": plan.get("branch_id"),
    "model_tier": model_tier,
    "concurrency": concurrency,
    "total_items": len(items),
    "succeeded": len(results),
    "failed": len(items) - len(results),
    "elapsed_sec": total_elapsed,
    "items": results,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
