"""Pre-built run_workflow script for batch WRITE Entity('Channel_Listing')."""

import json
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_FINGERPRINT_CHARS = 16000
MAX_ITEM_CHARS = 18000

# run_workflow's finish tool compiler rejects $defs/$ref JSON pointers, so keep schema inline.
RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["title", "description"],
    "additionalProperties": False,
}


def make_listing_key(lang: str, channel_context: str) -> str:
    """Derives a deterministic snake_case listing_key from lang and channel_context."""
    lang_clean = re.sub(r"[^a-z0-9]+", "_", lang.strip().lower()).strip("_") or "default"
    tokens = re.findall(r"[a-z0-9]+", channel_context.lower())
    filtered: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        if tok in {"bg", "com", "net", "org", "http", "https", "www"}:
            continue
        if tok not in seen:
            seen.add(tok)
            filtered.append(tok)
        if len(filtered) >= 4:
            break
    if not filtered:
        return lang_clean
    return f"{lang_clean}_{'_'.join(filtered)}"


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


def _build_write_prompt(
    item: dict[str, Any],
    lang: str,
    region: str,
    channel_context: str,
    deal_terms: str,
    reference_text: str,
    item_yaml_text: str,
    fingerprint_text: str,
) -> str:
    deal_block = f"\n<deal_terms>{deal_terms}</deal_terms>" if deal_terms else ""
    return (
        "Выполни задачу WRITE Entity('Channel_Listing') для одного товара.\n"
        "НЕ используй файловые инструменты и CLI — все входные данные переданы ниже; верни `title` и `description` через `finish`.\n\n"
        f"<guide>\n{reference_text}\n</guide>\n\n"
        f"<lens_params>\nlang: {lang}\nregion: {region}\nchannel_context: {channel_context}\n</lens_params>"
        f"{deal_block}\n\n"
        f"<item_metadata>\npart_id: {item.get('part_id')}\ncategory_id: {item.get('category_id')}\n</item_metadata>\n\n"
        f"<item_yaml>\n{item_yaml_text}\n</item_yaml>\n\n"
        f"<category_fingerprint>\n{fingerprint_text or '(отсутствует)'}\n</category_fingerprint>\n\n"
        "ТРЕБОВАНИЯ К РЕЗУЛЬТАТУ:\n"
        f"1. Пиши строго на языке `{lang}` под рынок `{region}` и каналы `{channel_context}`.\n"
        "2. Опирайся исключительно на подтверждённые факты из <item_yaml> (`base_content`, атрибуты, `draft_record`). Ничего не домысливай.\n"
        "3. Для OLX.bg / Bazar.bg / ALO.bg НЕ используй `<br>` и таблицы/Markdown — только чистые нативные переносы строк.\n"
        "4. Для размеров используй обычную латинскую `x` с пробелами."
    )


def _patch_listing_via_cli(
    item_file: str,
    listing_key: str,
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
                "channel_listings",
                "--entry-key",
                listing_key,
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
                f"adpilot-inventory-cli failed for {item_file} [{listing_key}]: "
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
if plan.get("operation") != "write":
    raise ValueError(
        f"Unsupported plan operation: {plan.get('operation')!r}; expected 'write'"
    )

default_cfg = dict(plan.get("default_listing") or {})
lang = str(args.get("lang") or default_cfg.get("lang") or "").strip()
region = str(args.get("region") or default_cfg.get("region") or "").strip()
channel_context = str(
    args.get("channel_context") or default_cfg.get("channel_context") or ""
).strip()
if not lang or not region or not channel_context:
    raise ValueError(
        "Missing listing parameters: provide 'lang', 'region', 'channel_context' in Args or default_listing."
    )

listing_key = str(
    args.get("listing_key")
    or plan.get("listing_key")
    or default_cfg.get("listing_key")
    or make_listing_key(lang, channel_context)
).strip()
deal_terms = str(args.get("deal_terms") or "").strip()

default_ref = (
    Path("c:/git/dcl-adpilot/.agents/skills/adpilot-listing-write/references/channel-listing-guide.md")
)
reference_path = Path(args.get("reference_path") or default_ref).resolve()
reference_text = reference_path.read_text(encoding="utf-8").strip()

model_tier = str(args.get("model_tier") or "inherit")
concurrency = max(1, int(args.get("concurrency", 4)))
items = list(plan.get("items") or [])
batch_started = time.monotonic()

phase(
    f"Batch WRITE ({len(items)} items, listing_key={listing_key}, model={model_tier}, concurrency={concurrency})"
)


async def _run_item(item: dict[str, Any]) -> dict[str, Any]:
    item_started = time.monotonic()
    part_id = str(item.get("part_id") or Path(item["item_file"]).stem)
    item_yaml_text = _read_truncated(item.get("item_file"), MAX_ITEM_CHARS)
    fp_text = _read_truncated(item.get("fingerprint_file"), MAX_FINGERPRINT_CHARS)

    prompt = _build_write_prompt(
        item=item,
        lang=lang,
        region=region,
        channel_context=channel_context,
        deal_terms=deal_terms,
        reference_text=reference_text,
        item_yaml_text=item_yaml_text,
        fingerprint_text=fp_text,
    )
    result = await agent(
        prompt=prompt,
        schema=RESULT_SCHEMA,
        role=f"Write {part_id} ({listing_key})",
        type_name="self",
        workspace="inherit",
        model=model_tier,
    )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    payload = {
        "title": str(result["title"]).strip(),
        "description": str(result["description"]).strip(),
        "x-content-meta": {
            "lang": lang,
            "region": region,
            "channel_context": channel_context,
            "model_id": model_tier,
            "updated_at": now_iso,
        },
        "platform_category_id": None,
        "ad_id": None,
        "listing_status": "draft",
        "published_at": None,
    }
    _patch_listing_via_cli(item["item_file"], listing_key, payload)

    elapsed = round(time.monotonic() - item_started, 2)
    log(f"Wrote listing {part_id} [{listing_key}] in {elapsed}s")
    return {
        "part_id": part_id,
        "category_id": item.get("category_id"),
        "item_file": item.get("item_file"),
        "listing_key": listing_key,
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
    "operation": "write",
    "branch_id": plan.get("branch_id"),
    "listing_key": listing_key,
    "lang": lang,
    "region": region,
    "channel_context": channel_context,
    "model_tier": model_tier,
    "concurrency": concurrency,
    "total_items": len(items),
    "succeeded": len(results),
    "failed": len(items) - len(results),
    "elapsed_sec": total_elapsed,
    "items": results,
}
print(json.dumps(summary, ensure_ascii=False, indent=2))
