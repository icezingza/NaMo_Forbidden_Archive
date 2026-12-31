"""Optional adapter that composes the existing NaMo SlowBurnLorebook with FullPort v2."""

from __future__ import annotations

import inspect
from typing import Any

from .fullport_v2_lorebook import FullPortV2Lorebook


def normalize_lorebook_item(item: dict[str, Any]) -> dict[str, Any]:
    """Return item with the canonical keys source_lorebook, comment, entry_id, content."""
    out = dict(item)
    entry_id = out.get("entry_id", out.get("id"))
    out["entry_id"] = "" if entry_id is None else str(entry_id)
    out["source_lorebook"] = str(out.get("source_lorebook") or out.get("source") or "lorebook")
    out["comment"] = str(out.get("comment") or out.get("name") or "")
    content = out.get("content", out.get("content_th", ""))
    out["content"] = "" if content is None else str(content)
    return out


def _accepted_kwargs(func: Any, kwargs: dict[str, Any]) -> dict[str, Any]:
    try:
        params = inspect.signature(func).parameters
    except (TypeError, ValueError):
        return kwargs
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return kwargs
    return {k: v for k, v in kwargs.items() if k in params}


class CompositeRoleplayLorebook:
    def __init__(self, legacy_lorebook: Any, *, fullport: FullPortV2Lorebook | None = None) -> None:
        self.legacy = legacy_lorebook
        self.fullport = fullport or FullPortV2Lorebook()

    def inject_context(self, user_input: str, ai_history: str = "", **kwargs: Any) -> str:
        blocks = []
        legacy_inject = getattr(self.legacy, "inject_context", None)
        if callable(legacy_inject):
            legacy = legacy_inject(user_input, ai_history=ai_history, **kwargs)
            if legacy:
                blocks.append(legacy)
        extra = self.fullport.inject_context(user_input, ai_history=ai_history, **kwargs)
        if extra:
            blocks.append(extra)
        return "\n\n".join(blocks)

    def get_injection_plan(self, **kwargs: Any) -> dict[str, list[dict[str, Any]]]:
        """Merge legacy and FullPort plans using one lorebook item schema.

        Every item has source_lorebook, comment, entry_id and content, which is what
        the omega engine renderer reads. Keyword arguments the legacy lorebook does
        not accept (for example recent_lorebook_ids) are not forwarded to it.
        """
        legacy_func = getattr(self.legacy, "get_injection_plan", None)
        plan: dict[str, list[dict[str, Any]]] = {}
        if callable(legacy_func):
            plan = legacy_func(**_accepted_kwargs(legacy_func, kwargs)) or {}
        plan = {
            name: [normalize_lorebook_item(item) for item in items] for name, items in plan.items()
        }
        plan.setdefault("system_pre", [])

        user_input = kwargs.get("user_input", "")
        ai_history = kwargs.get("ai_history", "")
        recent_ids = kwargs.get("recent_lorebook_ids", [])
        dynamic_limit = kwargs.get("dynamic_max_matches", None)

        matches = self.fullport.match_entries(
            user_input,
            ai_history=ai_history,
            recent_lorebook_ids=recent_ids,
            dynamic_max_matches=dynamic_limit,
        )
        for m in matches:
            plan["system_pre"].append(
                normalize_lorebook_item(
                    {
                        "source_lorebook": "fullport_v2",
                        "comment": m.name_th,
                        "entry_id": m.entry_id,
                        "content": m.text,
                    }
                )
            )
        return plan

    def __getattr__(self, name: str) -> Any:
        # Preserve helper methods currently called on SlowBurnLorebook.
        return getattr(self.legacy, name)
