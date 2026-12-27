"""Shared, resumable generation of structured lists and their detail reports."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Literal, TypeVar

from openai import OpenAI

from deepseek_robin_lite.citation_audit import audit_downstream
from deepseek_robin_lite.configuration import DeepSeekSettings, RobinLiteConfiguration
from deepseek_robin_lite.debug_log import log_warning
from deepseek_robin_lite.prompts import SYSTEM_PROMPT
from deepseek_robin_lite.utils import parse_jsonl_items, read_cached, slugify, write_text

Item = dict[str, str]
Result = TypeVar("Result", list[Item], str)


def parse_items(text: str, item_key: str, name: str, hypothesis: str, optional: tuple[str, ...]) -> list[Item]:
    """Keep usable rows from a partial response, without inventing missing values."""
    seen = set()
    items = []
    for row in parse_jsonl_items(text, item_key=item_key):
        item = {
            key: row[key].strip()
            for key in (name, hypothesis, *optional, "feedback_link")
            if isinstance(row.get(key), str) and row[key].strip()
        }
        if name not in item or hypothesis not in item:
            continue
        item[name] = " ".join(item[name].split())
        identity = item[name].casefold()
        if identity in seen:
            continue
        seen.add(identity)
        items.append(item)
    if not items:
        raise ValueError(f"No valid {item_key} with nonempty {name} and {hypothesis}")
    return items


def summary_table(title: str, items: list[Item], columns: dict[str, str]) -> str:
    def cell(value: str) -> str:
        return " ".join(value.split()).replace("\\", "\\\\").replace("|", "\\|")

    lines = [
        f"# {title} Summary",
        "",
        "| generation index | " + " | ".join(columns.values()) + " |",
        "|---:|" + "---|" * len(columns),
    ]
    for index, item in enumerate(items, start=1):
        lines.append(f"| {index} | " + " | ".join(cell(item.get(key, "")) for key in columns) + " |")
    return "\n".join(lines) + "\n"


def generate_items(
    config: RobinLiteConfiguration,
    settings: DeepSeekSettings,
    client: OpenAI,
    run_dir: Path,
    *,
    kind: Literal["candidate", "assay"],
    suffix: str,
    prompt: str,
    dry_response: str,
    parse: Callable[[str], list[Item]],
    render: Callable[[list[Item]], str],
    build_detail: Callable[[Item], tuple[str, str]],
    call: Callable[..., str],
) -> dict[str, object]:
    if kind == "candidate":
        name_key, count, detail_count = "candidate", config.candidate_count, config.detailed_candidate_count
    else:
        name_key, count, detail_count = "strategy_name", config.assay_count, config.detailed_assay_count

    base = run_dir / f"{kind}_hypotheses{suffix}"
    prompts = run_dir / "prompts"
    raw_path = base / f"{kind}_generation_raw.json"
    manifest_path = base / "generation_cache.json"
    try:
        manifest = json.loads(read_cached(manifest_path, config.resume_existing) or "{}")
        if not isinstance(manifest, dict):
            manifest = {}
    except ValueError:
        manifest = {}

    # The global text cache cannot tell malformed JSON from a successful response.
    # Store only validated results, bound to their prompt, model and actual file.
    request_settings = replace(settings, cache_enabled=False)

    def response(path: Path, request: str, dry: str, validate: Callable[[str], Result]) -> Result:
        key = [
            settings.base_url, settings.model, settings.max_tokens,
            SYSTEM_PROMPT, request, settings.dry_run, dry if settings.dry_run else None,
        ]

        def signature(output: str, original: str | None) -> str:
            content = json.dumps([key, output, original], ensure_ascii=False)
            return hashlib.sha256(content.encode()).hexdigest()

        try:
            cached = read_cached(path, config.resume_existing)
        except UnicodeDecodeError:
            cached = None
        entry = manifest.get(path.name)
        raw = None
        if cached and isinstance(entry, dict):
            original = entry.get("original")
            if entry.get("signature") == signature(cached, original):
                raw = original or cached
                try:
                    result = validate(raw)
                except ValueError:
                    raw = None
        if raw is None:
            raw = call(client, request_settings, request, dry_run_response=dry)
            if not isinstance(raw, str) or not raw.strip():
                raise ValueError(f"Empty {kind} response")
            raw = raw.replace("\r\n", "\n").replace("\r", "\n")
            result = validate(raw)

        # Preserve the raw JSON, but publish only cleaned Markdown. Save changed
        # originals to allow re-auditing against an updated source registry.
        output = result if isinstance(result, str) else raw
        original = raw if raw != output else None
        record = {"signature": signature(output, original)}
        if original is not None:
            record["original"] = original
        if output != cached or record != entry:
            write_text(path, output)
            manifest[path.name] = record
            write_text(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2))
        return result

    def check_items(raw: str) -> list[Item]:
        rows = parse(raw)
        if not settings.dry_run:
            prefix = f"dryrun{kind}"
            rows = [row for row in rows if not row[name_key].casefold().startswith(prefix)]
        if not rows:
            raise ValueError(f"No real {kind} items")
        serialized = json.dumps(rows[:count], ensure_ascii=False, indent=2)
        audited = audit_downstream(serialized, run_dir, config, f"{kind}_items{suffix}")
        # Removing unsupported citations can make previously distinct names identical.
        return rows[:count] if audited == serialized else parse(audited)

    write_text(prompts / f"{kind}_generation{suffix}.md", prompt)
    failure = base / f"{kind}_generation_failure.txt"
    try:
        items = response(raw_path, prompt, dry_response, check_items)
        if len(items) < count:
            log_warning(f"{kind}: {len(items)}/{count} usable, distinct items")
    except Exception as exc:
        write_text(failure, f"{kind} generation failed: {type(exc).__name__}\n")
        raise
    failure.unlink(missing_ok=True)
    summary = audit_downstream(render(items), run_dir, config, f"{kind}_summary{suffix}")
    write_text(base / f"{kind}_generation_summary.md", summary)

    # Persist serially in generation order, including when only some rows were cached.
    details, failed = [], []
    total = min(detail_count, len(items))
    for index, item in enumerate(items[:total], start=1):
        name = item[name_key]
        request, dry = build_detail(item)
        stem = f"{index:02d}_{slugify(name)}"
        scope = f"{kind}_detail{suffix}_{index:02d}"
        write_text(prompts / f"{kind}_detail{suffix}_{stem}.md", request)
        path = base / "detailed" / f"{kind}_{stem}.md"
        failure = path.with_suffix(".failure.txt")
        print(f"    ({index}/{total}) {name[:80]}")

        def check_report(raw: str, scope: str = scope) -> str:
            heading = raw.lstrip().casefold()
            if heading.startswith(f"# {kind} detail unavailable") or (
                not settings.dry_run and heading.startswith(("# dry-run ", "[dry run]"))
            ):
                raise ValueError(f"Unavailable {kind} detail")
            return audit_downstream(raw, run_dir, config, scope)

        try:
            report = response(path, request, dry, check_report)
        except Exception as exc:
            failed.append(index)
            message = f"{scope} failed: {type(exc).__name__}"
            log_warning(message)
            write_text(failure, message + "\n")
            continue
        failure.unlink(missing_ok=True)
        item["detailed_report"] = report
        details.append(report)
    if failed:
        raise RuntimeError(f"{kind} detail reports failed at indices {failed}; resume to retry")
    return {"items": items, "summary": summary, "details": "\n\n".join(details)}
