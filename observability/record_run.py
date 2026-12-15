"""Shared stdlib-compatible recorder for Design-Time & skill execution observability."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

try:
    import yaml  # type: ignore[import-not-found]
except ImportError:
    yaml = None  # Pure-Python fallback for Antigravity embedded Python without PyYAML


SKILL_RUN_SCHEMA_VERSION = "skill-run.v1"
MANIFEST_VERSION = 1
DEFAULT_OBSERVABILITY_DIR = Path(__file__).resolve().parent

_YAML_RESERVED = frozenset({"true", "false", "null", "yes", "no", "on", "off", "y", "n", "~"})
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def normalize_token_usage(raw: Any) -> dict[str, Any] | None:
    """Normalize Codex/AGY/flat token usage dicts to {input, cached_input, output, reasoning, total}."""
    if not isinstance(raw, dict):
        return None
    src = raw.get("total") if isinstance(raw.get("total"), dict) else raw

    def _pick(*keys: str) -> int | None:
        for k in keys:
            val = src.get(k)
            if isinstance(val, bool):
                continue
            if isinstance(val, (int, float)):
                return int(val)
        return None

    inp = _pick("input", "inputTokens", "input_tokens", "promptTokenCount", "prompt_tokens")
    cached = _pick(
        "cached_input",
        "cachedInputTokens",
        "cached_input_tokens",
        "cache_read",
        "cachedContentTokenCount",
    )
    out = _pick("output", "outputTokens", "output_tokens", "candidatesTokenCount", "completion_tokens")
    reas = _pick("reasoning", "reasoningOutputTokens", "reasoning_output_tokens", "thoughtsTokenCount")
    tot = _pick("total", "totalTokens", "total_tokens", "totalTokenCount")

    if inp is None and out is None and tot is None:
        return None

    inp_val = inp if inp is not None else 0
    cached_val = cached if cached is not None else 0
    out_val = out if out is not None else 0
    tot_val = tot if tot is not None else (inp_val + out_val)

    return {
        "input": inp_val,
        "cached_input": cached_val,
        "output": out_val,
        "reasoning": reas,
        "total": tot_val,
    }


def aggregate_token_usage(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Aggregate normalized token_usage across items; return None if no item reported usage."""
    found = False
    inp = 0
    cached = 0
    out = 0
    reas = 0
    has_reas = False
    tot = 0

    for item in items:
        if not isinstance(item, dict):
            continue
        tu = normalize_token_usage(item.get("token_usage") or item.get("tokenUsage") or item.get("tokens"))
        if tu is None:
            continue
        found = True
        inp += int(tu.get("input") or 0)
        cached += int(tu.get("cached_input") or 0)
        out += int(tu.get("output") or 0)
        if tu.get("reasoning") is not None:
            has_reas = True
            reas += int(tu["reasoning"])
        tot += int(tu.get("total") or 0)

    if not found:
        return None
    return {
        "input": inp,
        "cached_input": cached,
        "output": out,
        "reasoning": reas if has_reas else None,
        "total": tot,
    }


def read_antigravity_transcript_usage(transcript_path: Path | str | None) -> dict[str, Any] | None:
    """Best-effort extract aggregated token usage from an Antigravity transcript.jsonl."""
    if not transcript_path:
        return None
    path = Path(transcript_path)
    if not path.is_file():
        return None

    inp = 0
    cached = 0
    out = 0
    reas = 0
    has_reas = False
    tot = 0
    found = False

    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(rec, dict):
            continue
        usage_raw = rec.get("tokenUsage") or rec.get("usageMetadata") or rec.get("usage")
        if usage_raw is None and isinstance(rec.get("metadata"), dict):
            usage_raw = rec["metadata"].get("tokenUsage") or rec["metadata"].get("usageMetadata")
        tu = normalize_token_usage(usage_raw)
        if tu is None:
            continue
        found = True
        inp += int(tu.get("input") or 0)
        cached += int(tu.get("cached_input") or 0)
        out += int(tu.get("output") or 0)
        if tu.get("reasoning") is not None:
            has_reas = True
            reas += int(tu["reasoning"])
        tot += int(tu.get("total") or 0)

    if not found:
        return None
    return {
        "input": inp,
        "cached_input": cached,
        "output": out,
        "reasoning": reas if has_reas else None,
        "total": tot,
    }


def resolve_catalog_id(catalog_root: Path | str | None) -> str:
    """Resolve catalog_id from <catalog_root>/.adpilot_catalog.yaml or directory name."""
    if not catalog_root:
        return "unknown"
    root = Path(catalog_root)
    manifest = root / ".adpilot_catalog.yaml"
    if manifest.is_file():
        try:
            text = manifest.read_text(encoding="utf-8", errors="replace")
            if yaml is not None:
                parsed = yaml.safe_load(text)
                if isinstance(parsed, dict) and parsed.get("catalog_id"):
                    return str(parsed["catalog_id"]).strip()
            match = re.search(r"^\s*catalog_id\s*:\s*[\"']?([^\"'\r\n#]+)", text, flags=re.MULTILINE)
            if match:
                return match.group(1).strip()
        except OSError:
            pass
    return root.name or "unknown"


def resolve_git_commit(repo_root: Path | str | None) -> str | None:
    """Return short HEAD commit hash for a git repository, or None on failure."""
    if not repo_root:
        return None
    root = Path(repo_root)
    if not root.exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        if proc.returncode == 0:
            val = proc.stdout.strip()
            return val or None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def _slugify(value: str | None, fallback: str = "na") -> str:
    if not value:
        return fallback
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value).strip()).strip("-._")
    return cleaned or fallback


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
        and not re.match(r"^\d{4}-\d{2}-\d{2}", s)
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
                items = list(el.items())
                first_k, first_v = items[0]
                first_k_str = _format_yaml_key(str(first_k))
                if isinstance(first_v, dict) and first_v:
                    out.append(f"{pad}- {first_k_str}:")
                    _dump_yaml_lines(first_v, indent + 4, out)
                elif isinstance(first_v, list) and first_v:
                    out.append(f"{pad}- {first_k_str}:")
                    _dump_yaml_lines(first_v, indent + 2, out)
                elif isinstance(first_v, dict):
                    out.append(f"{pad}- {first_k_str}: {{}}")
                elif isinstance(first_v, list):
                    out.append(f"{pad}- {first_k_str}: []")
                else:
                    out.append(f"{pad}- {first_k_str}: {_format_yaml_scalar(first_v)}")
                for rest_k, rest_v in items[1:]:
                    _dump_yaml_lines({rest_k: rest_v}, indent + 2, out)
            elif isinstance(el, dict):
                out.append(f"{pad}- {{}}")
            elif isinstance(el, list) and el:
                out.append(f"{pad}-")
                _dump_yaml_lines(el, indent + 2, out)
            elif isinstance(el, list):
                out.append(f"{pad}- []")
            else:
                out.append(f"{pad}- {_format_yaml_scalar(el)}")


def _dump_manifest_yaml(data: dict[str, Any]) -> str:
    lines: list[str] = []
    _dump_yaml_lines(data, 0, lines)
    return "\n".join(lines) + "\n"


def _parse_scalar_token(raw: str) -> Any:
    val = raw.strip()
    if val in ("null", "~", ""):
        return None
    if val == "true":
        return True
    if val == "false":
        return False
    if val == "[]":
        return []
    if val == "{}":
        return {}
    if val.startswith('"') and val.endswith('"'):
        return json.loads(val)
    if val.startswith("'") and val.endswith("'") and len(val) >= 2:
        return val[1:-1].replace("''", "'")
    if re.match(r"^[+-]?(?:0|[1-9][0-9]*)$", val):
        return int(val)
    if re.match(r"^[+-]?(?:0|[1-9][0-9]*)\.[0-9]+$", val):
        return float(val)
    return val


def _parse_manifest_pure_python(text: str) -> dict[str, Any]:
    """Minimal deterministic parser for observability/manifest.yaml without PyYAML."""
    runs: list[dict[str, Any]] = []
    version: int = MANIFEST_VERSION
    in_runs = False
    runs_list_indent: int | None = None
    current_run: dict[str, Any] | None = None
    nested_key: str | None = None
    nested_key_indent: int = -1
    nested_container: Any = None
    last_scalar_key: str | None = None

    def _flush_nested() -> None:
        nonlocal nested_key, nested_key_indent, nested_container
        if current_run is not None and nested_key is not None:
            current_run[nested_key] = nested_container if nested_container is not None else {}
        nested_key = None
        nested_key_indent = -1
        nested_container = None

    for raw_line in text.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        stripped = raw_line.strip()

        if indent == 0 and not (in_runs and stripped.startswith("- ")):
            _flush_nested()
            last_scalar_key = None
            if stripped.startswith("version:"):
                v = _parse_scalar_token(stripped.split(":", 1)[1])
                if isinstance(v, int):
                    version = v
            elif stripped.startswith("runs:"):
                in_runs = True
                rest = stripped.split(":", 1)[1].strip()
                if rest == "[]":
                    return {"version": version, "runs": []}
            continue

        if not in_runs:
            continue

        if stripped.startswith("- ") and (runs_list_indent is None or indent == runs_list_indent):
            runs_list_indent = indent
            _flush_nested()
            if current_run is not None:
                runs.append(current_run)
            current_run = {}
            last_scalar_key = None
            kv = stripped[2:].strip()
            if ":" in kv:
                k, v_raw = kv.split(":", 1)
                key = k.strip().strip('"').strip("'")
                val_s = v_raw.strip()
                if val_s == "":
                    nested_key = key
                    nested_key_indent = indent + 2
                else:
                    current_run[key] = _parse_scalar_token(val_s)
                    last_scalar_key = key
            continue

        if current_run is None:
            continue

        if stripped.startswith("- ") and nested_key is not None:
            last_scalar_key = None
            if nested_container is None:
                nested_container = []
            if isinstance(nested_container, list):
                nested_container.append(_parse_scalar_token(stripped[2:]))
            continue

        if ":" in stripped:
            k, v_raw = stripped.split(":", 1)
            key = k.strip().strip('"').strip("'")
            val_s = v_raw.strip()
            if nested_key is not None and indent > nested_key_indent:
                if nested_container is None:
                    nested_container = {}
                if isinstance(nested_container, dict):
                    nested_container[key] = _parse_scalar_token(val_s)
            else:
                _flush_nested()
                if val_s == "":
                    nested_key = key
                    nested_key_indent = indent
                    last_scalar_key = None
                else:
                    current_run[key] = _parse_scalar_token(val_s)
                    last_scalar_key = key
        elif last_scalar_key and isinstance(current_run.get(last_scalar_key), str):
            current_run[last_scalar_key] = f"{current_run[last_scalar_key]} {stripped}".strip()

    _flush_nested()
    if current_run is not None:
        runs.append(current_run)

    return {"version": version, "runs": runs}


def load_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {"version": MANIFEST_VERSION, "runs": []}
    text = manifest_path.read_text(encoding="utf-8")
    if not text.strip():
        return {"version": MANIFEST_VERSION, "runs": []}
    if yaml is not None:
        parsed = yaml.safe_load(text)
        if isinstance(parsed, dict):
            runs = parsed.get("runs")
            return {
                "version": int(parsed.get("version") or MANIFEST_VERSION),
                "runs": list(runs) if isinstance(runs, list) else [],
            }
    return _parse_manifest_pure_python(text)


def record_skill_run(
    run_payload: dict[str, Any],
    observability_dir: Path | str | None = None,
) -> dict[str, str]:
    """Persist full skill-run JSON under <obs>/<skill>/ and upsert summary into <obs>/manifest.yaml."""
    obs_dir = Path(observability_dir) if observability_dir else DEFAULT_OBSERVABILITY_DIR
    obs_dir.mkdir(parents=True, exist_ok=True)

    skill = str(run_payload.get("skill") or "unknown-skill").strip()
    captured_at = str(
        run_payload.get("captured_at") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    ).strip()
    try:
        dt = datetime.fromisoformat(captured_at.replace("Z", "+00:00"))
    except ValueError:
        dt = datetime.now(timezone.utc)
        captured_at = dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    catalog_id = str(run_payload.get("catalog_id") or "unknown").strip()
    branch_id = str(run_payload.get("branch_id") or "ALL").strip()
    executor = str(run_payload.get("executor") or "unknown").strip()
    model = str(run_payload.get("model") or run_payload.get("model_tier") or "unknown").strip()
    effort = run_payload.get("effort")
    effort_s = str(effort).strip() if effort else None

    ts_compact = dt.strftime("%Y%m%d_%H%M")
    ts_id = dt.strftime("%Y%m%d-%H%M")
    skill_short = skill.replace("adpilot-catalog-", "").replace("adpilot-item-", "").replace("adpilot-listing-", "")
    run_id = str(
        run_payload.get("run_id")
        or f"{ts_id}-{_slugify(skill_short)}-{_slugify(catalog_id)}-{_slugify(branch_id)}"
    ).strip()

    filename = run_payload.get("filename_override")
    if not filename:
        effort_part = f"-{_slugify(effort_s)}" if effort_s else ""
        filename = (
            f"Run_{ts_compact}_{_slugify(catalog_id)}_{_slugify(branch_id)}_"
            f"{_slugify(executor)}-{_slugify(model)}{effort_part}.json"
        )

    rel_file = f"{_slugify(skill)}/{filename}"
    run_file = obs_dir / _slugify(skill) / filename
    run_file.parent.mkdir(parents=True, exist_ok=True)

    items = list(run_payload.get("items") or [])
    tokens = normalize_token_usage(run_payload.get("tokens"))
    if tokens is None and items:
        tokens = aggregate_token_usage(items)

    full_doc = {
        "schema_version": SKILL_RUN_SCHEMA_VERSION,
        "run_id": run_id,
        "skill": skill,
        "dcl_operation": run_payload.get("dcl_operation"),
        "catalog_id": catalog_id,
        "branch_id": branch_id,
        "include_ancestors": bool(run_payload.get("include_ancestors", False)),
        "executor": executor,
        "model": run_payload.get("model"),
        "model_tier": run_payload.get("model_tier"),
        "effort": effort_s,
        "concurrency": run_payload.get("concurrency"),
        "captured_at": captured_at,
        "duration_ms": run_payload.get("duration_ms"),
        "worker_wall_ms": run_payload.get("worker_wall_ms"),
        "worker_cpu_ms": run_payload.get("worker_cpu_ms"),
        "speedup": run_payload.get("speedup"),
        "outcome": run_payload.get("outcome") or "ok",
        "items_total": int(run_payload.get("items_total", len(items))),
        "items_succeeded": int(run_payload.get("items_succeeded", len(items))),
        "items_failed": int(run_payload.get("items_failed", 0)),
        "tokens": tokens,
        "catalog_commit": run_payload.get("catalog_commit"),
        "tags": list(run_payload.get("tags") or []),
        "notes": str(run_payload.get("notes") or ""),
        "extra": run_payload.get("extra") or {},
        "items": items,
    }
    run_file.write_text(json.dumps(full_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    manifest_entry: dict[str, Any] = {
        "run_id": run_id,
        "skill": skill,
        "dcl_operation": run_payload.get("dcl_operation"),
        "catalog_id": catalog_id,
        "branch_id": branch_id,
        "include_ancestors": bool(run_payload.get("include_ancestors", False)),
        "executor": executor,
        "model": run_payload.get("model"),
        "model_tier": run_payload.get("model_tier"),
        "effort": effort_s,
        "concurrency": run_payload.get("concurrency"),
        "captured_at": captured_at,
        "duration_ms": run_payload.get("duration_ms"),
        "outcome": full_doc["outcome"],
        "items_total": full_doc["items_total"],
        "items_succeeded": full_doc["items_succeeded"],
        "items_failed": full_doc["items_failed"],
        "tokens": tokens,
        "catalog_commit": run_payload.get("catalog_commit"),
        "tags": full_doc["tags"],
        "file": rel_file,
        "notes": full_doc["notes"],
    }

    manifest_path = obs_dir / "manifest.yaml"
    manifest = load_manifest(manifest_path)
    runs = []
    for r in manifest.get("runs", []):
        if not isinstance(r, dict) or r.get("run_id") == run_id:
            continue
        cap = r.get("captured_at")
        if isinstance(cap, datetime):
            r = dict(r)
            r["captured_at"] = cap.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        runs.append(r)
    runs.append(manifest_entry)
    runs.sort(key=lambda r: str(r.get("captured_at") or ""), reverse=True)
    manifest["version"] = MANIFEST_VERSION
    manifest["runs"] = runs
    manifest_path.write_text(_dump_manifest_yaml(manifest), encoding="utf-8")

    return {
        "run_id": run_id,
        "run_file": run_file.as_posix(),
        "manifest_file": manifest_path.as_posix(),
    }


_TIER_ALIASES = frozenset({"inherit", "flash", "flash_lite", "pro"})
_FORBIDDEN_MODEL_ALIASES = frozenset({"", "auto", "unknown"}) | _TIER_ALIASES
_CODEX_MODEL_ALIASES = {"spark": "gpt-5.3-codex-spark"}


def strip_outer_fences(text: str) -> str:
    cleaned = (text or "").strip()
    match = re.match(r"^```(?:[a-zA-Z0-9_-]+)?\s*\n(.*?)\n```\s*$", cleaned, flags=re.DOTALL)
    if match:
        return match.group(1).strip()
    return cleaned


def extract_json_object(raw_text: str) -> dict[str, Any]:
    text = strip_outer_fences(raw_text)
    if not text:
        raise ValueError("Empty response text from worker.")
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


def is_concrete_model_id(value: str | None) -> bool:
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    return bool(stripped) and stripped.lower() not in _FORBIDDEN_MODEL_ALIASES


def normalize_codex_model_alias(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return _CODEX_MODEL_ALIASES.get(stripped.lower(), stripped)


def resolve_default_codex_companion(explicit_path: str | None = None) -> str:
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


def read_codex_rollout_model(rollout_path: Path | str | None) -> tuple[str | None, str | None]:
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
                cand_model = normalize_codex_model_alias(ts.get("model"))
                if is_concrete_model_id(cand_model):
                    latest_model = cand_model
                cand_effort = ts.get("reasoning_effort") or ts.get("effort") or payload.get("effort")
                if isinstance(cand_effort, str) and cand_effort.strip():
                    latest_effort = cand_effort.strip().lower()
        elif rec_type == "turn_context":
            cand_model = normalize_codex_model_alias(payload.get("model"))
            if is_concrete_model_id(cand_model) and latest_model is None:
                latest_model = cand_model
            cand_effort = payload.get("effort") or payload.get("reasoning_effort")
            if isinstance(cand_effort, str) and cand_effort.strip() and latest_effort is None:
                latest_effort = cand_effort.strip().lower()
    return latest_model, latest_effort


def _read_antigravity_transcript_model(transcript_path: Path | str) -> str | None:
    path = Path(transcript_path)
    if not path.is_file():
        return None
    for raw_line in reversed(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        line = raw_line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(rec, dict) and rec.get("type") == "PLANNER_RESPONSE":
            model = rec.get("model")
            if is_concrete_model_id(model):
                return model.strip()
    return None


def resolve_antigravity_worker_meta(
    run_id: str,
    min_mtime: float,
    *,
    parent_conversation_id: str | None = None,
    model_tier: str = "inherit",
    app_data_dir: Path | str | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Best-effort resolve concrete AGY worker model_id and token_usage from transcript.jsonl."""
    base_dir = (
        Path(app_data_dir)
        if app_data_dir
        else Path(os.environ.get("ANTIGRAVITY_APP_DATA_DIR") or (Path.home() / ".gemini" / "antigravity"))
    )
    brain_dir = base_dir / "brain"
    marker = f"run_id={run_id}"
    transcript_found: Path | None = None

    if brain_dir.is_dir():
        candidates: list[tuple[float, Path]] = []
        cutoff = min_mtime - 2.0
        for tpath in brain_dir.glob("*/.system_generated/logs/transcript.jsonl"):
            try:
                mtime = tpath.stat().st_mtime
            except OSError:
                continue
            if mtime >= cutoff:
                candidates.append((mtime, tpath))
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        for _, tpath in candidates:
            try:
                with tpath.open("r", encoding="utf-8", errors="replace") as handle:
                    for _ in range(3):
                        line = handle.readline()
                        if not line:
                            break
                        if marker in line:
                            transcript_found = tpath
                            break
            except OSError:
                continue
            if transcript_found is not None:
                break

    if transcript_found is None and str(model_tier or "").strip().lower() == "inherit":
        conv_id = (parent_conversation_id or os.environ.get("ANTIGRAVITY_CONVERSATION_ID") or "").strip()
        if conv_id:
            parent_t = brain_dir / conv_id / ".system_generated" / "logs" / "transcript.jsonl"
            if parent_t.is_file():
                transcript_found = parent_t

    if transcript_found is None:
        return None, None
    return _read_antigravity_transcript_model(transcript_found), read_antigravity_transcript_usage(transcript_found)


async def run_codex_task_async(
    *,
    prompt: str,
    cwd: str,
    companion_path: str,
    codex_model: str | None = None,
    codex_effort: str | None = None,
    codex_ws_url: str | None = None,
) -> tuple[str, str | None, str | None, dict[str, Any] | None]:
    """Run one fresh read-only Codex task via codex-companion.mjs and return (raw_output, model, effort, token_usage)."""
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

        envelope = extract_json_object(stdout_s)
        status = envelope.get("status")
        if not (not isinstance(status, bool) and (status == 0 or status == "completed")):
            raise RuntimeError(f"Codex task returned non-completed status: {status!r}")

        raw_output = str(envelope.get("rawOutput") or "")
        rollout_model, rollout_effort = read_codex_rollout_model(envelope.get("threadPath"))
        resolved_model = rollout_model or normalize_codex_model_alias(codex_model)
        resolved_effort = rollout_effort or (codex_effort.strip().lower() if codex_effort else None)
        token_usage = normalize_token_usage(envelope.get("tokenUsage"))
        return raw_output, resolved_model, resolved_effort, token_usage
    finally:
        if prompt_file is not None and prompt_file.exists():
            prompt_file.unlink(missing_ok=True)
