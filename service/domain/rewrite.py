"""Compile longest alias matches and return traces without ambiguous guesses."""
from collections import defaultdict
import re

from . import aliases, stops


# Token spans refer to the original request, including fullwidth station text.
_TOKEN = re.compile(r"[^\W_]+(?:[\u0300-\u036f][^\W_]*)*", re.UNICODE)


def _tokenize(value):
    tokens = []
    for match in _TOKEN.finditer(value):
        cleaned = aliases.terms(match.group())
        if len(cleaned) == 1:
            tokens.append((cleaned[0], match.start(), match.end()))
        else:
            for token in cleaned:
                tokens.append((token, match.start(), match.end()))
    return tokens


def _rule_index(release, line):
    candidates = defaultdict(list)
    for row in release["rules"]:
        if row["scope"] and line and row["scope"] != line:
            continue
        candidates[tuple(row["phrase_key"].split())].append(row)
    owners = defaultdict(dict)
    for row in release["stops"]:
        if line and row["line"] != line:
            continue
        key = aliases.terms(row["official_name"])
        if key:
            owners[key][row["stop_id"]] = row
    return candidates, owners


def _resolve(candidates, official, line):
    if official:
        if len(official) == 1:
            return "official", next(iter(official)), []
        return "ambiguous", None, sorted(official)
    if not candidates:
        return "unchanged", None, []
    if line:
        scoped = [row for row in candidates if row["scope"] == line]
        active = scoped or [row for row in candidates if not row["scope"]]
    else:
        active = candidates
    targets = sorted({row["stop_id"] for row in active if row["status"] == "active"})
    blocked = any(row["status"] == "blocked" for row in active)
    if not targets:
        return "blocked", None, []
    if len(targets) > 1 or blocked:
        return "ambiguous", None, targets
    return "expanded", targets[0], []


def _matching(text, tokens, position, candidates, owners):
    end = min(len(tokens), position + 8)
    for index in range(position + 1, end):
        gap = text[tokens[index - 1][2]:tokens[index][1]]
        if any(character in gap for character in ".!?。！？;；"):
            end = index
            break
    for match_end in range(end, position, -1):
        key = tuple(token[0] for token in tokens[position:match_end])
        if key in candidates or key in owners:
            return match_end, key
    return position + 1, ()


def apply(release, text, line=None):
    stops.clean_text(text, "query", 240)
    if len(text) > 240:
        raise ValueError("Raw query must not exceed 240 characters.")
    line = stops.line_tag(line) if line is not None else None
    by_id = {stop["stop_id"]: stop for stop in release["stops"]}
    candidates, owners = _rule_index(release, line)
    tokens = _tokenize(text)
    cursor, at = 0, 0
    out, steps = [], []
    while at < len(tokens):
        end, key = _matching(text, tokens, at, candidates, owners)
        if not key:
            at = end
            continue
        span_start, span_end = tokens[at][1], tokens[end - 1][2]
        if span_start < cursor:
            at = end
            continue
        result, target, competing = _resolve(candidates.get(key, ()), owners.get(key, {}), line)
        query_phrase = text[span_start:span_end]
        replacement = by_id[target]["official_name"] if result == "expanded" else query_phrase
        out.extend((text[cursor:span_start], replacement))
        cursor = span_end
        steps.append({
            "source": query_phrase, "span": [span_start, span_end], "status": result,
            "replacement": replacement, "stop_id": target, "competing_stop_ids": competing,
            "rule_ids": sorted(row["rule_id"] for row in candidates.get(key, ())),
        })
        at = end
    out.append(text[cursor:])
    return {"query": text, "rewritten": "".join(out), "line": line, "steps": steps}


def inspect(release, data):
    query = data.get("query")
    result = apply(release, query, data.get("line"))
    statuses = defaultdict(int)
    for step in result["steps"]:
        statuses[step["status"]] += 1
    return {"release_id": release["release_id"], "service_day": release["service_day"],
            "changed_count": statuses["expanded"], "blocked_count": statuses["blocked"],
            "ambiguous_count": statuses["ambiguous"], **result}


def replay(deployed, proposed, samples):
    results = []
    for sample in samples:
        if not isinstance(sample, dict):
            raise ValueError("Each sample must contain a query and optional line.")
        before = apply(deployed, sample.get("query"), sample.get("line"))
        after = apply(proposed, sample.get("query"), sample.get("line"))
        compare_keys = ("rewritten", "steps")
        changed = any(before[key] != after[key] for key in compare_keys)
        results.append({"query": after["query"], "line": after["line"], "old": before["rewritten"],
                        "new": after["rewritten"], "changed": changed,
                        "statuses": [row["status"] for row in after["steps"]]})
    return {"base_release": deployed["release_id"], "target_release": proposed["release_id"],
            "changed_queries": sum(row["changed"] for row in results), "results": results}


def health_checks(release):
    findings = []
    for stop in release["stops"]:
        tokens = aliases.terms(stop["official_name"])
        if len(tokens) > 8:
            findings.append({"stop_id": stop["stop_id"], "finding": "name_exceeds_match_window"})
    return findings
