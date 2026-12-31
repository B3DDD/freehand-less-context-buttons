"""Manual conversation pruning for Freehand.

The UI lets a person fold a message from view, or hide its content from the
model's editable transcript.  Folding is presentation-only.  Hiding replaces
the transcript item with a tiny placeholder while keeping the original item in
this module's local archive and leaving the session's journal untouched.

State is local to the machine and lives under
``$FREEHAND_HOME/storages/less-context-buttons/sessions/<session>.v1.json``.
Nothing in this module talks to a network or a model.
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Iterable

SCHEMA = 1
STATE_DIR = ("storages", "less-context-buttons", "sessions")
# Freehand 0.2.2 builds of this patch used the old directory name. Its files are
# still read when the new path is absent, so renaming does not lose archives.
LEGACY_STATE_DIR = ("storages", "conversation-pruner", "sessions")
MARKER_RE = re.compile(r"^\[hidden by user: (user:\d+|assistant:\d+)\]$")
CONTEXT_PREFIX_RE = re.compile(r"^\s*<context>.*?</context>\s*", re.S)
REASONING_KEYS = (
    "reasoning_content", "reasoning", "reasoning_details", "thinking",
    "redacted_thinking", "encrypted_content", "thought_signature",
)


def _home(home: Path | str | None = None) -> Path:
    if home is not None:
        return Path(home)
    from freehand.runtime import auth
    return auth.home()


def state_dir(home: Path | str | None = None) -> Path:
    return _home(home).joinpath(*STATE_DIR)


def state_path(home: Path | str | None, session_id: str) -> Path:
    return state_dir(home) / f"{session_id}.v1.json"


def legacy_state_path(home: Path | str | None, session_id: str) -> Path:
    return _home(home).joinpath(*LEGACY_STATE_DIR) / f"{session_id}.v1.json"


def _default_state(session_id: str) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "session": session_id,
        "collapsed": [],
        "hidden": [],
        "excluded": [],
        "originals": {},
        "topics": None,
        "topicsMain": None,
        "topicsEdited": False,
        "topicsGeneratedAt": None,
        "topicsThrough": None,
        "topicsMethod": None,
        "topicsModel": None,
    }


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return list(dict.fromkeys(v for v in value if isinstance(v, str) and 0 < len(v) <= 120))


def normalize_state(raw: Any, session_id: str) -> dict[str, Any]:
    state = _default_state(session_id)
    if not isinstance(raw, dict):
        return state
    state.update(raw)
    state["schema"] = SCHEMA
    state["session"] = session_id
    state["collapsed"] = _string_list(raw.get("collapsed"))
    state["hidden"] = _string_list(raw.get("hidden"))
    state["excluded"] = _string_list(raw.get("excluded"))
    originals = raw.get("originals")
    state["originals"] = originals if isinstance(originals, dict) else {}
    if not isinstance(state.get("topics"), dict):
        state["topics"] = None
        state["topicsMain"] = None
        state["topicsEdited"] = False
    return state


def load_state(home: Path | str | None, session_id: str) -> dict[str, Any]:
    raw = None
    for path in (state_path(home, session_id), legacy_state_path(home, session_id)):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            break
        except (OSError, ValueError):
            continue
    return normalize_state(raw, session_id)


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=1)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        try:
            Path(tmp).unlink()
        except FileNotFoundError:
            pass


def save_state(home: Path | str | None, session_id: str, state: dict[str, Any]) -> None:
    _write_json(state_path(home, session_id), normalize_state(state, session_id))


# --------------------------------------------------------------------------- text helpers

def _clean(text: Any) -> str:
    return str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def strip_context(text: str) -> str:
    return CONTEXT_PREFIX_RE.sub("", text, count=1).strip()


def _same_text(left: str, right: str) -> bool:
    if left == right:
        return True
    # Provider translations occasionally change surrounding whitespace only.
    return " ".join(left.split()) == " ".join(right.split())


def item_text(item: Any) -> str:
    """Text the person would call the body of one transcript item."""
    if not isinstance(item, dict):
        return ""
    content = item.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        if block.get("type") in ("text", "input_text", "output_text"):
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "\n".join(parts)


def _item_role(item: Any) -> str | None:
    if not isinstance(item, dict):
        return None
    role = item.get("role")
    return role if role in ("user", "assistant") else None


def _has_tool_content(item: Any) -> bool:
    if not isinstance(item, dict):
        return False
    if item.get("tool_calls"):
        return True
    content = item.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") in ("tool_use", "tool_result"):
                return True
    return False


# --------------------------------------------------------------------------- journal ↔ transcript mapping

def visible_messages(events: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The messages the pruner may act on: user messages and each turn's final reply.

    Intermediate assistant messages are work updates shown inside the turn's
    fold; they are not separate prunable message rows in Freehand's UI.
    """
    messages: list[dict[str, Any]] = []
    pending_assistant: dict[str, Any] | None = None
    for event in events:
        kind = event.get("type")
        if kind == "user" and not event.get("queued") and isinstance(event.get("n"), int):
            if pending_assistant is not None:
                messages.append(pending_assistant)
                pending_assistant = None
            text = _clean(strip_context(event.get("text") or ""))
            if text:
                messages.append({
                    "key": f"user:{event['n']}", "role": "user", "n": event["n"],
                    "turn": None, "text": text, "at": event.get("at"),
                })
        elif kind == "assistant":
            turn = event.get("turn")
            text = _clean(event.get("text"))
            if isinstance(turn, int) and text:
                pending_assistant = {
                    "key": f"assistant:{turn}", "role": "assistant", "n": None,
                    "turn": turn, "text": text, "at": event.get("at"),
                }
    if pending_assistant is not None:
        messages.append(pending_assistant)
    return messages


def align_messages(messages: list[dict[str, Any]], items: list[Any]) -> dict[str, int]:
    """Map visible journal messages to the current transcript items.

    Messages removed by an earlier prune, a compaction or the model's own edit
    simply stay unmapped.  Matching is sequential so repeated text ("继续") maps
    to its own occurrence rather than all of them.
    """
    matched: dict[str, int] = {}
    cursor = 0
    markers: dict[str, int] = {}
    for index, item in enumerate(items):
        key = _marker_key(item)
        if key is not None:
            markers.setdefault(key, index)
    hidden = {message["key"] for message in messages if message.get("hidden")}
    for message in messages:
        role = message["role"]
        key = message["key"]
        if key in hidden:
            # A hidden message left a placeholder for exactly this key. Advance past
            # it so a repeated text ("继续") in a later message cannot be mistaken
            # for the hidden one. A placeholder removed by compaction simply leaves
            # the key unmapped.
            at = markers.get(key)
            if at is not None and at >= cursor:
                cursor = at + 1
            continue
        wanted = _clean(message["text"])
        if role == "user":
            wanted = strip_context(wanted)
        for index in range(cursor, len(items)):
            if _marker_key(items[index]) is not None:
                continue
            item = items[index]
            if _item_role(item) != role:
                continue
            text = _clean(item_text(item))
            if role == "user":
                text = strip_context(text)
            if _same_text(text, wanted):
                matched[message["key"]] = index
                cursor = index + 1
                break
    return matched


def _marker_key(item: Any) -> str | None:
    """The message key a hidden placeholder stands for, or None for a real item."""
    if not isinstance(item, dict) or _item_role(item) not in ("user", "assistant"):
        return None
    match = MARKER_RE.match(_clean(strip_context(item_text(item))))
    return match.group(1) if match else None


def _placeholder_index(items: list[Any], key: str) -> int | None:
    for index, item in enumerate(items):
        if _marker_key(item) == key:
            return index
    return None


def placeholder_for(item: dict[str, Any], key: str) -> dict[str, Any]:
    """A same-role, content-free replacement for one hidden transcript item."""
    marker = f"[hidden by user: {key}]"
    out = copy.deepcopy(item)
    content = item.get("content")
    # Freehand puts its environment/skills prelude in the first user item. That
    # prelude is harness context, not the person's words: keep it even when the
    # message itself is hidden.
    original = item_text(item)
    match = CONTEXT_PREFIX_RE.match(original)
    prefix = match.group(0) if match else ""
    if isinstance(content, list):
        types = {block.get("type") for block in content if isinstance(block, dict)}
        block_type = "input_text" if "input_text" in types else "output_text" if "output_text" in types else "text"
        out["content"] = [{"type": block_type, "text": prefix + marker}]
    else:
        out["content"] = prefix + marker
    for name in REASONING_KEYS:
        out.pop(name, None)
    return out


def prepare_action(
    home: Path | str | None, session_id: str, events: list[dict[str, Any]],
    items: list[Any], keys: Iterable[str], action: str,
) -> dict[str, Any]:
    """Apply one fold/hide action to in-memory data.

    Returns ``state`` plus ``items`` (a new list when a transcript item changed,
    otherwise ``None``).  The caller commits ``items`` to transcript.json and
    asks Freehand's Agent to adopt the edited file.
    """
    keys = list(dict.fromkeys(k for k in keys if isinstance(k, str)))
    if not keys or len(keys) > 500:
        raise ValueError("Choose between 1 and 500 messages.")
    state = load_state(home, session_id)
    messages = visible_messages(events)
    for message in messages:
        message["hidden"] = message["key"] in state["hidden"]
    by_key = {message["key"]: message for message in messages}
    unknown = [key for key in keys if key not in by_key]
    if unknown:
        raise ValueError("That message is no longer in this conversation.")
    collapsed = set(state["collapsed"])
    hidden = set(state["hidden"])
    excluded = set(state["excluded"])
    new_items: list[Any] | None = None
    originals = dict(state.get("originals") or {})

    if action == "collapse":
        collapsed.update(keys)
    elif action == "expand":
        collapsed.difference_update(keys)
    elif action == "restore":
        # Put the original item back where its placeholder still is, then make
        # the message visible. When compaction or the model already removed the
        # placeholder there is nowhere to put it back, so the message becomes
        # visible again but stays out of the model's context.
        candidate = list(items)
        changed = False
        for key in keys:
            at = _placeholder_index(candidate, key)
            original = originals.get(key)
            if at is not None and isinstance(original, dict):
                candidate[at] = copy.deepcopy(original)
                changed = True
                originals.pop(key, None)
                hidden.discard(key)
                excluded.discard(key)
            else:
                hidden.discard(key)
            collapsed.discard(key)
        if changed:
            new_items = candidate
    elif action == "hide":
        mapping = align_messages(messages, items)
        changed = False
        candidate = list(items)
        for key in keys:
            index = mapping.get(key)
            if index is not None:
                item = items[index]
                if not isinstance(item, dict) or _has_tool_content(item):
                    raise ValueError("This message contains tool calls and cannot be hidden alone.")
                if key not in originals:
                    originals[key] = copy.deepcopy(item)
                replacement = placeholder_for(item, key)
                if replacement != item:
                    candidate[index] = replacement
                    changed = True
            hidden.add(key)
            excluded.add(key)
            collapsed.discard(key)
        if changed:
            new_items = candidate
    else:
        raise ValueError("Unknown pruner action.")

    state["collapsed"] = sorted(collapsed)
    state["hidden"] = sorted(hidden)
    state["excluded"] = sorted(excluded)
    state["originals"] = originals
    return {"state": state, "items": new_items}


def state_for(
    home: Path | str | None, session_id: str, events: list[dict[str, Any]], items: list[Any],
    *, tokens: int | None = None, window: int | None = None,
) -> dict[str, Any]:
    """The complete state the web page needs: messages, flags, stats and topics."""
    state = load_state(home, session_id)
    messages = visible_messages(events)
    hidden = set(state["hidden"])
    for message in messages:
        message["hidden"] = message["key"] in hidden
    mapping = align_messages(messages, items)
    collapsed, excluded = set(state["collapsed"]), set(state["excluded"])
    public_messages = []
    for message in messages:
        key = message["key"]
        in_context = key in mapping
        # A visible message absent from the current transcript may have been
        # hidden here, compacted, or cut by the model; either way it is out.
        is_excluded = key in excluded or not in_context
        public_messages.append({
            "key": key,
            "role": message["role"],
            "n": message["n"],
            "turn": message["turn"],
            "at": message["at"],
            "preview": " ".join(message["text"].split())[:220],
            "collapsed": key in collapsed,
            "hidden": key in hidden,
            "excluded": is_excluded,
            "inContext": in_context,
        })
    public_excluded = set(excluded)
    public_excluded.update(m["key"] for m in public_messages if m["excluded"])
    stats = {
        "messages": len(public_messages),
        "inContext": sum(1 for m in public_messages if m["inContext"]),
        "collapsed": sum(1 for m in public_messages if m["collapsed"]),
        "hidden": sum(1 for m in public_messages if m["hidden"]),
        "excluded": sum(1 for m in public_messages if m["excluded"]),
    }
    topics = state.get("topics")
    return {
        "sessionId": session_id,
        "messages": public_messages,
        "collapsed": sorted(collapsed),
        "hidden": sorted(hidden),
        "excluded": sorted(public_excluded),
        "stats": stats,
        "topics": topics,
        "mainTopicId": state.get("topicsMain"),
        "topicsEdited": bool(state.get("topicsEdited")),
        "topicsGeneratedAt": state.get("topicsGeneratedAt"),
        "topicsThrough": state.get("topicsThrough"),
        "topicsMethod": state.get("topicsMethod"),
        "topicsModel": state.get("topicsModel"),
        "tokens": tokens,
        "window": window,
    }


def fork_state(
    home: Path | str | None, source_session: str, target_session: str,
    events: list[dict[str, Any]],
) -> dict[str, Any]:
    """The pruner state a branched session inherits: only messages the branch keeps.

    A branch copies the transcript (placeholders included) and the journal up to
    its cut. Carrying the matching flags and originals lets hidden messages in
    the branch stay hidden and remain restorable.  State for messages after the
    cut is dropped.
    """
    state = load_state(home, source_session)
    kept = {message["key"] for message in visible_messages(events)}
    carried = dict(state)
    carried["session"] = target_session
    for name in ("collapsed", "hidden", "excluded"):
        carried[name] = sorted(key for key in state[name] if key in kept)
    originals = state.get("originals") or {}
    carried["originals"] = {key: value for key, value in originals.items()
                            if key in kept and key in set(carried["hidden"])}
    return carried


__all__ = [
    "align_messages", "item_text", "load_state", "prepare_action", "save_state",
    "state_for", "strip_context", "visible_messages", "fork_state",
]
