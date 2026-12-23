"""API rates and Claude transcript normalization for local usage reports."""
from datetime import datetime
import json
from pathlib import Path

# API rates, $/MTok: input, 5-minute and 1-hour cache writes, cache read, output.
# https://platform.claude.com/docs/en/about-claude/pricing, read 2026-12-22.
# Haiku's are for prompts up to 100K tokens; a longer prompt costs LONG_HAIKU times as much.
RATES = {
    "claude-fable-5-2": {"in": 8.0, "cw": 10.0, "cw1h": 16.0, "cr": 0.20, "out": 40.0},
    "claude-opus-5-6": {"in": 4.0, "cw": 5.0, "cw1h": 8.0, "cr": 0.20, "out": 20.0},
    "claude-opus-5-5": {"in": 4.0, "cw": 5.0, "cw1h": 8.0, "cr": 0.20, "out": 20.0},
    "claude-sonnet-5-6": {"in": 2.0, "cw": 2.5, "cw1h": 4.0, "cr": 0.10, "out": 10.0},
    "claude-sonnet-5-5": {"in": 2.0, "cw": 2.5, "cw1h": 4.0, "cr": 0.10, "out": 10.0},
    "claude-haiku-5-5": {"in": 0.10, "cw": 0.125, "cw1h": 0.20, "cr": 0.01, "out": 0.50},
}
LONG_HAIKU = 5
OPUS = RATES["claude-opus-5-6"]
CACHE_SECONDS = {"cw": 300, "cw1h": 3600}


def normalized_request(at, model, usage, *, codex=False):
    """Unusable accounting must make the whole comparison ineligible."""
    invalid = {"at": at, "model": "<invalid usage>", "in": 0, "cr": 0, "cw": 0, "cw1h": 0, "out": 0}
    if not isinstance(usage, dict) or not isinstance(model, str):
        return invalid
    detail = usage.get("cache_creation") or {}
    if not isinstance(detail, dict):
        return invalid
    fresh = usage.get("input_tokens", 0)
    output = usage.get("output_tokens", 0)
    read = usage.get("cached_input_tokens" if codex else "cache_read_input_tokens", 0)
    written = usage.get("cache_write_input_tokens" if codex else "cache_creation_input_tokens", 0)
    hour = detail.get("ephemeral_1h_input_tokens", 0)
    if any(type(n) is not int or n < 0 for n in (fresh, output, read, written, hour)):
        return invalid
    if hour > written or (codex and read + written > fresh):
        return invalid
    if codex:
        # Codex lists cache hits inside input and has no separate write price.
        fresh -= read + written
    return {"at": at, "model": model, "in": fresh, "cr": read, "cw": written - hour,
            "cw1h": hour, "out": output}


def transcript_requests(path: Path, cutoff: float, seen: set, observe=None):
    """A transcript's API requests since cutoff, oldest first, and its
    compactions. Forks and resumes copy earlier entries into a new file, so seen
    holds the ids already counted."""
    by_id, compactions = {}, 0
    with path.open(errors="replace") as f:
        for line in f:
            if '"usage"' not in line and '"compact_boundary"' not in line and not (observe and '"tool_result"' in line):
                continue
            try:
                ev = json.loads(line)
                at = datetime.fromisoformat(ev["timestamp"].replace("Z", "+00:00")).timestamp()
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if at < cutoff:
                continue
            if observe and ev.get("type") == "user":
                observe(ev)
            marker = ("boundary", ev.get("uuid") or (path, at))
            if ev.get("subtype") == "compact_boundary" and marker not in seen:
                seen.add(marker)
                compactions += 1
            msg = ev.get("message")
            if ev.get("type") != "assistant" or not isinstance(msg, dict) or not msg.get("usage"):
                continue
            mid = ev.get("requestId") or msg.get("id") or ev.get("requestRef")
            if not mid or msg.get("model") == "<synthetic>":
                continue
            request = normalized_request(at, msg.get("model") or "", msg["usage"])
            request["effort"] = ev.get("effort")
            if mid in by_id and by_id[mid]["out"] > request["out"]:
                continue
            by_id[mid] = request
    requests = sorted((r for mid, r in by_id.items() if mid not in seen), key=lambda r: r["at"])
    seen.update(by_id)
    # A read keeps the lifetime of the write it reads from.
    lifetime = CACHE_SECONDS["cw"]
    for request in requests:
        if request["cw"] or request["cw1h"]:
            lifetime = CACHE_SECONDS["cw1h" if request["cw1h"] else "cw"]
        request["lifetime"] = lifetime
    return requests, compactions


def context_tokens(request):
    return request["in"] + request["cw"] + request["cw1h"] + request["cr"]


def cache_expired(previous, request):
    """Whether request wrote again what previous had cached: it came after that
    cache's lifetime, read less than half of the context and wrote the rest."""
    context = context_tokens(previous)
    written = request["cw"] + request["cw1h"]
    return request["at"] - previous["at"] > previous["lifetime"] and request["cr"] < context / 2 <= written


def price_request(request, previous):
    """The request's cost in dollars by PARTS; None for a model not in RATES."""
    rates = next((r for name, r in RATES.items() if request["model"].startswith(name)), None)
    if rates is None:
        return None
    scale = 1e-6
    if request["model"].startswith("claude-haiku") and context_tokens(request) > 100_000:
        scale *= LONG_HAIKU
    new = sum(request[k] * rates[k] for k in ("in", "cw", "cw1h")) * scale
    expired = previous is not None and context_tokens(previous) > 0 and cache_expired(previous, request)
    return {"re-read": request["cr"] * rates["cr"] * scale, "added": 0 if expired else new,
            "expired": new if expired else 0, "output": request["out"] * rates["out"] * scale}
