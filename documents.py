"""Bounded document views and BM25 paragraph selection with retained context."""
from collections import Counter
import math
import re


def headings(text: str) -> list[dict]:
    output = []
    position = 0
    fence = None
    for line in text.splitlines(keepends=True):
        marker = re.match(r"^\s{0,3}(`{3,}|~{3,})", line)
        if marker:
            char = marker.group(1)[0]
            if fence is None:
                fence = (char, len(marker.group(1)))
            elif char == fence[0] and len(marker.group(1)) >= fence[1] and not line[marker.end():].strip():
                fence = None
        match = re.match(r"^\s{0,3}(#{1,3})\s+(.+?)\s*#*\s*$", line)
        if fence is None and match:
            output.append({"section_id": f"s{len(output)+1}", "level": len(match.group(1)),
                           "title": match.group(2)[:200], "start": position})
        position += len(line)
    stack = []
    for item in output:
        while stack and stack[-1]["level"] >= item["level"]:
            stack.pop()["end"] = item["start"]
        item["end"] = len(text)
        stack.append(item)
    return output


def document_view(store, identifier: str, *, offset=0, chunk_size=10000, mode="content",
                  section_id=None, heading_offset=0, heading_limit=20) -> dict:
    if type(offset) is not int or offset < 0 or type(chunk_size) is not int or not 1 <= chunk_size <= 20000:
        raise ValueError("offset must be nonnegative; chunk_size must be 1..20000 characters.")
    if type(heading_offset) is not int or heading_offset < 0 or type(heading_limit) is not int or not 1 <= heading_limit <= 50:
        raise ValueError("Invalid heading pagination.")
    doc = store.get_document(identifier)
    text = doc["text"]
    result = {"document_id": identifier, "kind": doc["kind"], "source_url": doc["source_url"],
              "total_chars": len(text), "stored_at": doc["stored_at"],
              "last_seen_at": doc["last_seen_at"], "expires_at": None,
              "offset_unit": "unicode_characters"}
    outline = headings(text) if mode == "outline" or section_id else []
    if mode == "outline":
        selected = outline[heading_offset:heading_offset+heading_limit]
        next_offset = heading_offset+len(selected)
        return {**result, "headings": selected, "total_headings": len(outline),
                "next_heading_offset": next_offset if next_offset < len(outline) else None}
    if mode != "content":
        raise ValueError("mode must be content or outline.")
    if section_id:
        section = next((h for h in outline if h["section_id"] == section_id), None)
        if section is None:
            raise ValueError("Unknown section_id. Read the outline first.")
        text = text[section["start"]:section["end"]]
        result.update({"section_id": section_id, "section_chars": len(text)})
    if offset > len(text):
        raise ValueError("offset is beyond the end of this document or section.")
    chunk = text[offset:offset+chunk_size]
    next_offset = offset+len(chunk)
    return {**result, "content": chunk, "offset": offset, "returned_chars": len(chunk),
            "has_more": next_offset < len(text), "next_offset": next_offset if next_offset < len(text) else None}


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9_]+|[\u3040-\u30ff\u3400-\u9fff]+", text.lower())
    return [part for word in words for part in
            ([word[i:i+2] for i in range(len(word)-1)] if re.match(r"[\u3040-\u9fff]", word) and len(word)>1 else [word])]


def bm25_context(text: str, query: str, *, score_ratio=0.3, max_results=10, context_paragraphs=1) -> tuple[str, dict]:
    if not isinstance(query, str) or not query.strip():
        raise ValueError("BM25 requires a non-empty query.")
    if not 0 <= score_ratio <= 1 or not 1 <= max_results <= 50 or not 0 <= context_paragraphs <= 5:
        raise ValueError("Invalid BM25 score ratio, result count or context size.")
    paragraphs = re.split(r"\n\s*\n", text)
    counts = [Counter(tokens(p)) for p in paragraphs]
    lengths = [sum(c.values()) for c in counts]
    average = sum(lengths)/max(len(lengths), 1) or 1
    terms = set(tokens(query))
    document_frequency = Counter(term for count in counts for term in count)
    scores = []
    for index, count in enumerate(counts):
        score = 0.0
        for term in terms:
            frequency = count[term]
            if not frequency:
                continue
            containing = document_frequency[term]
            idf = math.log(1+(len(counts)-containing+0.5)/(containing+0.5))
            score += idf*(frequency*2.5)/(frequency+1.5*(0.25+0.75*lengths[index]/average))
        if score > 0:
            scores.append((index, score))
    if not scores:
        return "", {"matched_paragraphs": 0, "selected_paragraphs": 0}
    cutoff = max(s for _, s in scores)*score_ratio
    selected = sorted((item for item in scores if item[1] >= cutoff), key=lambda item: (-item[1],item[0]))[:max_results]
    retained = sorted({i for index, _ in selected
                       for i in range(max(0,index-context_paragraphs),min(len(paragraphs),index+context_paragraphs+1))})
    return "\n\n".join(paragraphs[i] for i in retained), {
        "matched_paragraphs": len(selected), "selected_paragraphs": len(retained),
        "score_ratio": score_ratio, "context_paragraphs": context_paragraphs,
    }
