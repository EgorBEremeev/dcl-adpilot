"""Shared runtime helpers for AdPilot batch run_workflow scripts."""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator, Callable

try:
    import yaml  # type: ignore[import-not-found]
except ImportError:
    yaml = None  # Pure-Python YAML fallback when PyYAML is unavailable

TIER_ALIASES = frozenset({"inherit", "flash", "flash_lite", "pro"})
FORBIDDEN_MODEL_ALIASES = frozenset({"", "auto", "unknown"}) | TIER_ALIASES
CODEX_MODEL_ALIASES = {"spark": "gpt-5.3-codex-spark"}

DEFAULT_OBSERVABILITY_DIR = "c:/git/dcl-adpilot/observability"

_YAML_RESERVED = frozenset({"true", "false", "null", "yes", "no", "on", "off", "y", "n", "~"})
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


def is_concrete_model_id(value: str | None) -> bool:
    """Return True if value is a concrete model ID rather than a tier alias or placeholder."""
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    return bool(stripped) and stripped.lower() not in FORBIDDEN_MODEL_ALIASES


def normalize_codex_model_alias(value: str | None) -> str | None:
    """Resolve short Codex model aliases (e.g. 'spark') to canonical model IDs."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    if not stripped:
        return None
    return CODEX_MODEL_ALIASES.get(stripped.lower(), stripped)


def strip_outer_fences(text: str) -> str:
    """Strip a single outer Markdown/JSON code fence if present."""
    cleaned = (text or "").strip()
    match = re.match(r"^```(?:[a-zA-Z0-9_-]+)?\s*\n(.*?)\n```\s*$", cleaned, flags=re.DOTALL)
    if match:
        return match.group(1).strip()
    return cleaned


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse a JSON object from worker text, stripping fences or surrounding prose if needed."""
    text = strip_outer_fences(raw_text)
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


def read_truncated(path_str: str | None, limit: int) -> str:
    """Read UTF-8 text file up to limit characters, appending a marker if truncated."""
    if not path_str:
        return ""
    path = Path(path_str)
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace").strip()
    if len(text) > limit:
        return text[:limit] + "\n...[truncated]"
    return text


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


def dump_yaml_pure(data: dict[str, Any]) -> str:
    """Serialize a nested dict/list structure into YAML without external dependencies."""
    lines: list[str] = []
    _dump_yaml_lines(data, 0, lines)
    return "\n".join(lines) + "\n"


def serialize_yaml(data: dict[str, Any]) -> str:
    """Serialize dict to YAML using PyYAML when installed, or pure-Python fallback otherwise."""
    if yaml is not None:
        return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    return dump_yaml_pure(data)


def resolve_default_codex_companion(explicit_path: str | None = None) -> str:
    """Locate codex-companion.mjs from explicit path or known plugin/repo paths."""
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


def parse_backend_config(
    args: dict[str, Any],
    *,
    default_model_tier: str = "inherit",
    default_codex_effort: str = "low",
    default_concurrency: int = 4,
) -> dict[str, Any]:
    """Parse and validate common backend, model, concurrency, and observability args."""
    backend = str(args.get("backend") or "antigravity").strip().lower()
    if backend not in {"antigravity", "codex"}:
        raise ValueError(f"Unsupported backend: {backend!r}; expected 'antigravity' or 'codex'")

    model_tier = str(args.get("model_tier") or default_model_tier)
    codex_model = str(args.get("codex_model")).strip() if args.get("codex_model") else None
    codex_effort = (
        str(args.get("codex_effort") or default_codex_effort).strip().lower()
        if backend == "codex"
        else None
    )
    codex_ws_url = str(args.get("codex_ws_url")).strip() if args.get("codex_ws_url") else None
    codex_companion = resolve_default_codex_companion(args.get("codex_companion")) if backend == "codex" else ""
    codex_timeout_sec = max(1.0, float(args.get("codex_timeout_sec") or 600.0))
    concurrency = max(1, int(args.get("concurrency", default_concurrency)))
    record_observability = bool(args.get("record_observability", True))
    observability_dir = str(args.get("observability_dir") or DEFAULT_OBSERVABILITY_DIR).strip()

    return {
        "backend": backend,
        "model_tier": model_tier,
        "codex_model": codex_model,
        "codex_effort": codex_effort,
        "codex_ws_url": codex_ws_url,
        "codex_companion": codex_companion,
        "codex_timeout_sec": codex_timeout_sec,
        "concurrency": concurrency,
        "record_observability": record_observability,
        "observability_dir": observability_dir,
    }


def is_codex_status_ok(status: Any) -> bool:
    """Accept both numeric exit status 0 (codex-companion) and legacy string 'completed'."""
    if isinstance(status, bool):
        return False
    return status == 0 or status == "completed"


def read_codex_rollout_model(rollout_path: Path | str | None) -> tuple[str | None, str | None]:
    """Read resolved concrete (model_id, reasoning_effort) from a Codex rollout JSONL file."""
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


def read_antigravity_transcript_model(transcript_path: Path | str) -> str | None:
    """Return the latest concrete PLANNER_RESPONSE model ID from an Antigravity transcript."""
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


def resolve_antigravity_worker_transcript(
    run_id: str,
    min_mtime: float,
    *,
    parent_conversation_id: str | None = None,
    model_tier: str = "inherit",
    app_data_dir: Path | str | None = None,
) -> Path | None:
    """Locate the transcript.jsonl for a spawned Antigravity worker by run_id marker or parent fallback."""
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


def resolve_antigravity_worker_model(
    run_id: str,
    min_mtime: float,
    *,
    parent_conversation_id: str | None = None,
    model_tier: str = "inherit",
    app_data_dir: Path | str | None = None,
) -> str | None:
    """Resolve concrete model ID executed by an Antigravity worker."""
    transcript_path = resolve_antigravity_worker_transcript(
        run_id,
        min_mtime,
        parent_conversation_id=parent_conversation_id,
        model_tier=model_tier,
        app_data_dir=app_data_dir,
    )
    if transcript_path is not None:
        model = read_antigravity_transcript_model(transcript_path)
        if is_concrete_model_id(model):
            return model
    return None


def load_observability_recorder(observability_dir: str | None = None):
    """Dynamically load observability/record_run.py without requiring package install."""
    candidates: list[Path] = []
    if observability_dir:
        candidates.append(Path(observability_dir) / "record_run.py")
    repo_root = Path(__file__).resolve().parents[2]
    candidates.append(repo_root / "observability" / "record_run.py")
    candidates.append(Path(DEFAULT_OBSERVABILITY_DIR) / "record_run.py")
    for cand in candidates:
        if cand.is_file():
            spec = importlib.util.spec_from_file_location("dcl_adpilot_obs_record_run", str(cand))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
    return None


def normalize_token_usage(raw: Any, observability_dir: str | None = None) -> dict[str, Any] | None:
    """Normalize token usage dictionary via observability/record_run.py."""
    obs_mod = load_observability_recorder(observability_dir)
    if obs_mod is None:
        return None
    return obs_mod.normalize_token_usage(raw)


def aggregate_token_usage(items: list[dict[str, Any]], observability_dir: str | None = None) -> dict[str, Any] | None:
    """Aggregate normalized token usage across processed items via observability/record_run.py."""
    obs_mod = load_observability_recorder(observability_dir)
    if obs_mod is None:
        return None
    return obs_mod.aggregate_token_usage(items)


def read_antigravity_transcript_usage(
    transcript_path: Path | str | None,
    observability_dir: str | None = None,
) -> dict[str, Any] | None:
    """Aggregate token usage from an Antigravity worker transcript.jsonl."""
    obs_mod = load_observability_recorder(observability_dir)
    if obs_mod is None:
        return None
    return obs_mod.read_antigravity_transcript_usage(transcript_path)


def resolve_antigravity_worker_meta(
    run_id: str,
    min_mtime: float,
    *,
    parent_conversation_id: str | None = None,
    model_tier: str = "inherit",
    app_data_dir: Path | str | None = None,
    observability_dir: str | None = None,
) -> tuple[str | None, dict[str, Any] | None]:
    """Resolve concrete AGY worker (model_id, token_usage) from transcript.jsonl."""
    transcript_path = resolve_antigravity_worker_transcript(
        run_id,
        min_mtime,
        parent_conversation_id=parent_conversation_id,
        model_tier=model_tier,
        app_data_dir=app_data_dir,
    )
    if transcript_path is None:
        return None, None
    model = read_antigravity_transcript_model(transcript_path)
    usage = read_antigravity_transcript_usage(transcript_path, observability_dir=observability_dir)
    return (model if is_concrete_model_id(model) else None), usage


@contextlib.asynccontextmanager
async def codex_server_session(
    *,
    cwd: str,
    companion_path: str,
    codex_ws_url: str | None = None,
    enabled: bool = True,
    startup_timeout_sec: float = 30.0,
) -> AsyncIterator[str | None]:
    """Start one shared WebSocket codex app-server for the batch and tear it down cleanly on exit."""
    if not enabled:
        yield None
        return
    if codex_ws_url:
        yield codex_ws_url
        return

    proc = await asyncio.create_subprocess_exec(
        "node",
        companion_path,
        "server-serve",
        "--cwd",
        cwd,
        "--json",
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    async def _read_ws_url() -> str:
        assert proc.stdout is not None
        while True:
            raw_line = await proc.stdout.readline()
            if not raw_line:
                err_b = await proc.stderr.read() if proc.stderr is not None else b""
                await proc.wait()
                err_s = err_b.decode("utf-8", errors="replace").strip()
                raise RuntimeError(
                    f"codex-companion server-serve exited early (exit={proc.returncode}): {err_s or 'no wsUrl emitted'}"
                )
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                payload = extract_json_object(line)
            except (ValueError, json.JSONDecodeError):
                continue
            ws_val = payload.get("wsUrl")
            if isinstance(ws_val, str) and ws_val.strip():
                return ws_val.strip()

    try:
        try:
            ws_url = await asyncio.wait_for(_read_ws_url(), timeout=startup_timeout_sec)
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                f"codex-companion server-serve did not emit wsUrl within {startup_timeout_sec:.0f}s."
            ) from exc
        yield ws_url
    finally:
        try:
            stop_proc = await asyncio.create_subprocess_exec(
                "node",
                companion_path,
                "server-stop",
                "--cwd",
                cwd,
                "--json",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                await asyncio.wait_for(stop_proc.communicate(), timeout=15.0)
            except asyncio.TimeoutError:
                stop_proc.kill()
                await stop_proc.communicate()
        except Exception:
            pass

        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()


async def run_codex_task_async(
    *,
    prompt: str,
    cwd: str,
    companion_path: str,
    codex_model: str | None = None,
    codex_effort: str | None = None,
    codex_ws_url: str | None = None,
    timeout_sec: float = 600.0,
    require_concrete_model: bool = False,
    observability_dir: str | None = None,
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
        try:
            stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_sec)
        except asyncio.TimeoutError as exc:
            proc.kill()
            await proc.communicate()
            raise RuntimeError(f"codex-companion task timed out after {timeout_sec:.0f}s.") from exc

        stdout_s = stdout_b.decode("utf-8", errors="replace").strip()
        stderr_s = stderr_b.decode("utf-8", errors="replace").strip()

        if proc.returncode != 0:
            raise RuntimeError(f"codex-companion failed (exit={proc.returncode}): {stderr_s or stdout_s[:400]}")

        envelope = extract_json_object(stdout_s)
        status = envelope.get("status")
        if not is_codex_status_ok(status):
            raise RuntimeError(f"Codex task returned non-completed status: {status!r}")

        raw_output = str(envelope.get("rawOutput") or "")
        rollout_model, rollout_effort = read_codex_rollout_model(envelope.get("threadPath"))
        resolved_model = rollout_model or normalize_codex_model_alias(codex_model)
        if require_concrete_model and not is_concrete_model_id(resolved_model):
            raise RuntimeError(
                "Unable to resolve concrete model_id from Codex threadPath or codex_model argument."
            )
        resolved_effort = rollout_effort or (codex_effort.strip().lower() if codex_effort else None)
        token_usage = normalize_token_usage(envelope.get("tokenUsage"), observability_dir=observability_dir)
        return raw_output, resolved_model, resolved_effort, token_usage
    finally:
        if prompt_file is not None and prompt_file.exists():
            prompt_file.unlink(missing_ok=True)


def record_batch_observability(
    *,
    enabled: bool,
    observability_dir: str | None,
    skill: str,
    dcl_operation: str,
    catalog_root: str,
    branch_id: str,
    include_ancestors: bool,
    backend: str,
    model_tier: str | None,
    codex_model: str | None,
    codex_effort: str | None,
    concurrency: int,
    total_elapsed: float,
    items: list[dict[str, Any]],
    items_total: int | None = None,
    resolved_models: list[str] | None = None,
    tags_extra: list[str] | None = None,
    extra: dict[str, Any] | None = None,
    log_fn: Callable[[str], Any] | None = None,
) -> dict[str, str] | None:
    """Persist batch skill-run telemetry via observability/record_run.py without failing the batch."""
    if not enabled:
        return None
    obs_mod = load_observability_recorder(observability_dir)
    if obs_mod is None:
        return None

    try:
        models = (
            list(resolved_models)
            if resolved_models is not None
            else sorted({r["model_id"] for r in items if r.get("model_id")})
        )
        duration_ms = int(round(total_elapsed * 1000))
        worker_cpu_ms = int(round(sum(float(r.get("elapsed_sec") or 0) for r in items) * 1000))
        executor_name = "codex" if backend == "codex" else "agy_workflow"
        catalog_id = obs_mod.resolve_catalog_id(catalog_root)
        total_cnt = int(items_total if items_total is not None else len(items))
        succeeded_cnt = len(items)
        failed_cnt = max(0, total_cnt - succeeded_cnt)
        label_model = codex_model or "codex-default" if backend == "codex" else (model_tier or "inherit")
        tags = [catalog_id, str(branch_id or "ALL"), executor_name]
        if tags_extra:
            tags.extend(str(t) for t in tags_extra if t)

        payload: dict[str, Any] = {
            "skill": skill,
            "dcl_operation": dcl_operation,
            "catalog_id": catalog_id,
            "branch_id": str(branch_id or "ALL"),
            "include_ancestors": bool(include_ancestors),
            "executor": executor_name,
            "model": models[0] if len(models) == 1 else (",".join(models) or label_model),
            "model_tier": model_tier if backend == "antigravity" else None,
            "effort": codex_effort if backend == "codex" else None,
            "concurrency": concurrency,
            "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "duration_ms": duration_ms,
            "worker_wall_ms": duration_ms,
            "worker_cpu_ms": worker_cpu_ms,
            "speedup": round(worker_cpu_ms / duration_ms, 2) if duration_ms > 0 else None,
            "outcome": "ok" if succeeded_cnt == total_cnt else "partial",
            "items_total": total_cnt,
            "items_succeeded": succeeded_cnt,
            "items_failed": failed_cnt,
            "tokens": obs_mod.aggregate_token_usage(items),
            "catalog_commit": obs_mod.resolve_git_commit(catalog_root),
            "tags": tags,
            "items": items,
        }
        if extra:
            payload["extra"] = extra
        return obs_mod.record_skill_run(payload, observability_dir)
    except Exception as exc:
        if log_fn is not None:
            log_fn(f"Observability warning: {exc}")
        return None
