"""
audit_generator.py — Source Audit Log Generator
================================================
Pure Python text search — no Gemini call needed.
Searches each field value directly in per-file extracted text.
"""

import json
import os
import re
from datetime import datetime

# ─────────────────────────────────────────────────────────────────────────────
# Shared stores — single source of truth
# Imported by html_generator.py and file_reader.py
# ─────────────────────────────────────────────────────────────────────────────
_SESSION_STORE: dict = {}       # {key: json_payload}
_EXTRACTION_STORE: dict = {}    # {account_name: {filename: extracted_text}}


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _flatten_json(obj, prefix="") -> dict:
    """Flatten nested JSON to dot-notation keys."""
    items = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            new_key = f"{prefix}.{k}" if prefix else k
            items.update(_flatten_json(v, new_key))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            items.update(_flatten_json(v, f"{prefix}[{i}]"))
    else:
        val = str(obj) if obj is not None else ""
        if val and val not in ("", "[]", "{}", "0", "false", "true"):
            items[prefix] = val
    return items


def _find_source(value: str, per_file_data: dict) -> tuple:
    """
    Search for value in each file's extracted text.
    Returns (source_file, confidence).
    """
    if not value or len(value) < 2:
        return "unknown", "low"

    # Clean value for search
    clean_val = value.strip().lower()

    # Remove currency symbols and spaces for flexible matching
    search_val = re.sub(r'[\$,\s]', '', clean_val)

    best_file       = "unknown"
    best_confidence = "low"

    for filename, content in per_file_data.items():
        content_lower = content.lower()
        content_clean = re.sub(r'[\$,\s]', '', content_lower)

        # High confidence: exact match
        if clean_val in content_lower:
            return filename, "high"

        # High confidence: match without formatting
        if len(search_val) >= 3 and search_val in content_clean:
            best_file       = filename
            best_confidence = "high"

        # Medium confidence: partial match (for longer values)
        elif len(clean_val) >= 5:
            # Split into words and check if majority present
            words = [w for w in clean_val.split() if len(w) >= 3]
            if words:
                matches = sum(1 for w in words if w in content_lower)
                ratio   = matches / len(words)
                if ratio >= 0.7 and best_confidence != "high":
                    best_file       = filename
                    best_confidence = "medium"
                elif ratio >= 0.4 and best_confidence == "low":
                    best_file       = filename
                    best_confidence = "low"

    return best_file, best_confidence


# ─────────────────────────────────────────────────────────────────────────────
# Main tool
# ─────────────────────────────────────────────────────────────────────────────

def generate_audit_log(payload_key: str, account_name: str) -> str:
    """
    Traces every dashboard JSON field to its source file using text search.
    No Gemini call — pure Python, always works.
    Prints full audit report to terminal.

    Args:
        payload_key:  8-char key from store_dashboard_json
        account_name: Account name (e.g. 'caseys')

    Returns:
        str: Summary of audit results.
    """

    print(f"\n[AUDIT] Starting for '{account_name}' | key: {payload_key}")

    # ── Resolve stores ────────────────────────────────────────────────────────
    session_store    = _SESSION_STORE
    extraction_store = _EXTRACTION_STORE

    # Try importing from sibling modules if local stores empty
    if not session_store:
        try:
            from .html_generator import _SESSION_STORE as hs
            session_store = hs
        except Exception:
            pass

    if not extraction_store:
        try:
            from .file_reader import _EXTRACTION_STORE as es
            extraction_store = es
        except Exception:
            pass

    print(f"[AUDIT] _SESSION_STORE keys    : {list(session_store.keys())}")
    print(f"[AUDIT] _EXTRACTION_STORE keys : {list(extraction_store.keys())}")

    # ── Get JSON payload ──────────────────────────────────────────────────────
    json_payload = session_store.get(payload_key)

    if json_payload is None and session_store:
        # Use most recent entry as fallback
        last_key     = list(session_store.keys())[-1]
        json_payload = session_store.get(last_key)
        print(f"[AUDIT] Key not found, using last key: {last_key}")

    if json_payload is None:
        return (
            "ERROR: _SESSION_STORE is empty. "
            "store_dashboard_json must be called before generate_audit_log. "
            "Check that html_generator.py imports _SESSION_STORE from audit_generator."
        )

    # ── Get per-file extractions ──────────────────────────────────────────────
    per_file_data = extraction_store.get(account_name, {})

    if not per_file_data:
        # Try case-insensitive match
        for key in extraction_store:
            if key.lower() == account_name.lower():
                per_file_data = extraction_store[key]
                break

    if not per_file_data:
        return (
            f"ERROR: No extraction data for '{account_name}'. "
            f"Available: {list(extraction_store.keys())}. "
            f"Check that file_reader.py imports _EXTRACTION_STORE from audit_generator."
        )

    # ── Flatten and filter fields ─────────────────────────────────────────────
    all_fields = _flatten_json(json_payload)
    fields = {
        k: v for k, v in all_fields.items()
        if v
        and v not in ("", "[]", "{}", "0", "false", "true")
        and not v.startswith("<")   # skip HTML
        and len(v) < 200            # skip long text
        and "[DATA NEEDED]" not in v
        and "DATA NEEDED" not in v
    }

    print(f"[AUDIT] Tracing {len(fields)} fields across "
          f"{len(per_file_data)} files...")

    # ── Search each field value in source files ───────────────────────────────
    results = {}
    file_counts: dict = {}

    for field_path, value in fields.items():
        source_file, confidence = _find_source(value, per_file_data)
        results[field_path] = {
            "value":       value[:80],
            "source_file": source_file,
            "confidence":  confidence,
        }
        file_counts[source_file] = file_counts.get(source_file, 0) + 1

    traced   = sum(1 for r in results.values() if r["source_file"] != "unknown")
    untraced = len(results) - traced

    # ── Print report to terminal ──────────────────────────────────────────────
    sep = "=" * 65
    print(f"\n{sep}")
    print("  AUDIT LOG — SOURCE TRACING REPORT")
    print(sep)
    print(f"  Account      : {account_name}")
    print(f"  Generated at : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"  Total fields : {len(results)}")
    print(f"  Traced       : {traced}  ✅")
    print(f"  Untraced     : {untraced}  ❓")
    print(f"\n  FIELDS PER SOURCE FILE:")
    print(f"  {'-'*60}")
    for src, count in sorted(file_counts.items(),
                              key=lambda x: x[1], reverse=True):
        bar  = "█" * min(count, 25)
        icon = "📄" if src != "unknown" else "❓"
        print(f"  {icon} {src:<40} {bar} {count}")

    print(f"\n{sep}")
    print("  FIELD → SOURCE MAPPING")
    print(sep)

    # Group by source file
    by_source: dict = {}
    for fp, rd in results.items():
        src = rd["source_file"]
        by_source.setdefault(src, []).append((fp, rd))

    for src, field_list in sorted(by_source.items()):
        print(f"\n  📄 {src}  ({len(field_list)} fields)")
        print(f"  {'-'*60}")
        for field_path, rd in field_list:
            conf = rd["confidence"]
            icon = "✅" if conf == "high" else "🟡" if conf == "medium" else "🔴"
            val  = rd["value"][:55]
            print(f"  {icon} {field_path}")
            print(f"       → {val}")

    print(f"\n{sep}\n")

    # ── Save audit report to file ─────────────────────────────────────────────
    try:
        base_dir    = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        output_dir  = os.path.join(base_dir, "output")
        os.makedirs(output_dir, exist_ok=True)

        safe_name   = account_name.replace(" ", "_").replace("/", "_")
        report_path = os.path.join(output_dir, f"{safe_name}_audit_log.txt")

        # Build report string
        lines = []
        lines.append(sep)
        lines.append("  AUDIT LOG — SOURCE TRACING REPORT")
        lines.append(sep)
        lines.append(f"  Account      : {account_name}")
        lines.append(f"  Generated at : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append(f"  Total fields : {len(results)}")
        lines.append(f"  Traced       : {traced}")
        lines.append(f"  Untraced     : {untraced}")
        lines.append(f"")
        lines.append(f"  FIELDS PER SOURCE FILE:")
        lines.append(f"  {'-'*60}")
        for src, count in sorted(file_counts.items(),
                                  key=lambda x: x[1], reverse=True):
            bar = "=" * min(count, 30)
            lines.append(f"  {src:<40} {bar} {count}")

        lines.append(f"")
        lines.append(sep)
        lines.append("  FIELD -> SOURCE MAPPING")
        lines.append(sep)

        for src, field_list in sorted(by_source.items()):
            lines.append(f"")
            lines.append(f"  FILE: {src}  ({len(field_list)} fields)")
            lines.append(f"  {'-'*60}")
            for field_path, rd in field_list:
                conf = rd["confidence"]
                tag  = "[HIGH]" if conf == "high" else "[MED] " if conf == "medium" else "[LOW] "
                val  = rd["value"][:80]
                lines.append(f"  {tag} {field_path}")
                lines.append(f"         -> {val}")

        lines.append(f"")
        lines.append(sep)

        with open(report_path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

        print(f"[AUDIT] Report saved to: {report_path}")

    except Exception as e:
        print(f"[AUDIT] Could not save report file: {e}")
        report_path = "not saved"

    # ── Return summary ────────────────────────────────────────────────────────
    summary = (
        f"Audit complete.\n"
        f"{traced}/{len(results)} fields traced to source files.\n\n"
        f"Report saved to: {report_path}\n\n"
        f"Fields by source:\n"
    )
    for src, count in sorted(file_counts.items(),
                              key=lambda x: x[1], reverse=True):
        summary += f"  {src}: {count} fields\n"

    return summary
