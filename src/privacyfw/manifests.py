"""Load Kubernetes manifests from files/directories (multi-document YAML or JSON)."""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

import yaml

SUFFIXES = {".yaml", ".yml", ".json"}


def collect_files(paths: Iterable[str]) -> list[Path]:
    """Files in the order given; directories expand to their manifests sorted by path
    (so ``01-...`` / ``02-...`` prefixes give a deterministic apply order)."""
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            files.extend(sorted(f for f in p.rglob("*") if f.suffix.lower() in SUFFIXES))
        elif p.is_file():
            files.append(p)
        else:
            raise FileNotFoundError(f"no such file or directory: {raw}")
    return files


def load_documents(paths: Iterable[str]) -> list[dict]:
    """All manifest documents in apply order. ``kind: List`` is flattened."""
    docs: list[dict] = []
    for f in collect_files(paths):
        text = f.read_text(encoding="utf-8")
        loaded = [json.loads(text)] if f.suffix.lower() == ".json" else yaml.safe_load_all(text)
        for doc in loaded:
            if not isinstance(doc, dict):
                continue
            if doc.get("kind") == "List":
                docs.extend(d for d in doc.get("items", []) if isinstance(d, dict))
            else:
                docs.append(doc)
    return docs
