"""Read-only /ask corpus and BM25 selection adapted from deploy/docker/server.py.

Copyright (c) 2026 佐々木隆志 (Takashi Sasaki) <takashi316@gmail.com> (https://x.com/TakashiSasaki)
"""
from __future__ import annotations

import ast
from functools import lru_cache
from importlib.resources import files
import re

from rank_bm25 import BM25Okapi


# The two files are verbatim copies of deploy/docker/c4ai-*-context.md.
_DATA = files(__package__).joinpath("data")
_SOURCES = {"code": "c4ai-code-context.md", "doc": "c4ai-doc-context.md"}


def _code_chunks(content):
    """Read top-level definitions as text. Never import or evaluate corpus code."""
    for path, code in re.findall(
        r"##\s*File:\s*(.+?)\s*?\r?\n```py\s*?\r?\n(.*?)(?=\r?\n```)",
        content, re.DOTALL,
    ):
        lines = code.splitlines()
        for node in ast.parse(code).body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                snippet = "\n".join(lines[node.lineno - 1:node.end_lineno])
                yield f"# File: {path.strip()}\n{snippet}"


@lru_cache(maxsize=2)
def _source(kind):
    return _DATA.joinpath(_SOURCES[kind]).read_text(encoding="utf-8")


@lru_cache(maxsize=2)
def _index(kind):
    content = _source(kind)
    if kind == "doc":
        chunks = list(filter(None, re.split(r"(?=^#{1,6}\s)", content, flags=re.MULTILINE)))
    else:
        chunks = list(_code_chunks(content))
    return chunks, BM25Okapi([c.split() for c in chunks])


def context(context_type="all", query=None, score_ratio=0.5, max_results=20):
    """Match the GET endpoint, including ties, source-order neighbors and per-kind caps."""
    if context_type not in ("all", "doc", "code") or not 0 <= score_ratio <= 1 or not 1 <= max_results <= 50:
        raise ValueError("Invalid context options")
    kinds = _SOURCES if context_type == "all" else (context_type,)
    if not query:
        return {kind + "_context": _source(kind) for kind in kinds}

    result = {}
    for kind in kinds:
        chunks, bm25 = _index(kind)
        scores = bm25.get_scores(query.split())
        cutoff = float(scores.max()) * score_ratio
        indices = [i for i, score in enumerate(scores) if score >= cutoff]
        if kind == "doc":
            indices = sorted({j for i in indices for j in (i-1, i, i+1) if 0 <= j < len(chunks)})
        else:
            indices.sort(key=scores.__getitem__, reverse=True)
        result[kind + "_results"] = [
            {"text": chunks[i], "score": float(scores[i])} for i in indices[:max_results]
        ]
    return result
