"""Which environment does a template hold, and was a trace recorded for it? Stdlib only.

manifest.json also holds build timings and sizes, so a hash of the whole file
changes on every rebuild. template_id() hashes only the fields that define what
an agent sees, so rebuilding the same task on another node gives the same id.
build_sha() is that whole-file hash: it names one particular build.
"""

import hashlib
import json

ID_FIELDS = ("image_digest", "setup_script", "task", "r2e_commit", "tools", "env_path", "config")


def template_id(manifest):
    s = json.dumps({k: manifest[k] for k in ID_FIELDS}, sort_keys=True)
    return hashlib.sha256(s.encode()).hexdigest()[:16]


def build_sha(manifest_path):
    with open(manifest_path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()[:16]


def trace_mismatches(meta, manifest):
    """Why a trace (its `meta`) does not belong to this template; [] if it does.
    Traces from before template_id (2026-11-19) are checked on task + R2E commit only."""
    want = {"task": manifest["task"], "r2e_commit": manifest["r2e_commit"]}
    if "template_id" in meta:
        want["template_id"] = template_id(manifest)
    return [f"{k}: trace {meta.get(k)!r}, template {v!r}" for k, v in want.items() if meta.get(k) != v]
