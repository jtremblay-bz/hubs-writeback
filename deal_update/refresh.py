"""Turn a drafted proposal (scripts/deal_update_draft.py output) into a page deal record, and merge refreshed records into a rep's page.

`before` is always the LIVE HubSpot value, so the approval step's freshness check passes unless someone edits the deal in between.
"""
from __future__ import annotations

import re
from datetime import date

from . import rules

FIELDS = [("blitzy_activity_log", "activity_log"), ("hs_next_step", "next_step"), ("next_step_date", "next_step_date"), ("metrics", "metrics"),
          ("economic_buyer", "economic_buyer"), ("decision_criteria", "decision_criteria"), ("decision_process", "decision_process"),
          ("paper_process", "paper_process"), ("identify_pain", "identify_pain"), ("champion", "champion"), ("competition", "competition"),
          ("hs_manual_forecast_category", "hs_manual_forecast_category"), ("security_review_status", "security_review_status"),
          ("deal_summary", "deal_summary"), ("deal_notes", "deal_notes")]
PORTAL = "44505231"


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def blockers_text(stage: str, gate: dict | None) -> str:
    gaps = [g for g in ((gate or {}).get("gaps") or []) if str(g).strip()]
    heading = (gate or {}).get("heading") or ""
    if not gaps:
        return f"{stage} exit criteria met as of {date.today():%m/%d/%y}. Ready for stage review."
    return f"{heading} ({len(gaps)} open)\n" + "\n".join(f"- {g}" for g in gaps)


def to_record(draft: dict, live: dict, old: dict | None, asof: str) -> dict:
    """live: current HubSpot values for FIELDS + next_stage_blockers + pov fields. old: the deal's previous page record, if any."""
    rows = []
    for hs, key in FIELDS:
        after = str(draft.get(key) or "").strip()
        before = str(live.get(hs) or "")
        if after and _norm(after) != _norm(before):
            rows.append({"field": hs, "before": before, "after": after})
    nb = blockers_text(draft.get("stage", ""), draft.get("stage_gate"))
    if _norm(nb) != _norm(live.get("next_stage_blockers")):
        rows.append({"field": "next_stage_blockers", "before": str(live.get("next_stage_blockers") or ""), "after": nb})
    cur, prop = live.get("hs_manual_forecast_category") or "", draft.get("hs_manual_forecast_category") or ""
    fo = f"{cur or 'blank'} now, proposed {prop}; needs align or keep, approved by a manager" if cur and prop and cur != prop else ""
    attn = [f for f in (draft.get("flags") or []) if re.search(r"stale|mismatch|conflict|another deal|override|not in evidence", f, re.I)][:4]
    pov = None
    p = draft.get("pov")
    if p and (p.get("risk_score") or p.get("risk_notes")):
        prow = []
        for hs, key in (("pov_risk_score", "risk_score"), ("pov_risk_notes", "risk_notes"), ("customer_pov_champion", "customer_pov_champion")):
            if str(p.get(key) or "").strip():
                prow.append({"field": hs, "before": str(live.get(hs) or ""), "after": str(p[key]).strip()})
        pov = {"se": ((old or {}).get("pov") or {}).get("se", ""), "rows": prow, "status": p.get("success_criteria_status", ""),
               "note": "Drafted from the linked memo for the SE to confirm."}
    elif old and old.get("pov"):
        pov = old["pov"]
    deal_id = str(draft["deal_id"])
    rec = {"id": deal_id, "name": draft.get("deal_name") or (old or {}).get("name", ""), "stage": draft.get("stage") or (old or {}).get("stage", ""),
           "amount": (old or {}).get("amount", ""), "owner": (old or {}).get("owner", ""), "conf": draft.get("confidence", "medium"),
           "evidence": draft.get("evidence_level", "good"), "attn": attn, "fo": fo, "flags": [str(f) for f in (draft.get("flags") or [])],
           "summary": draft.get("deal_summary", ""), "rows": rows, "blockers": nb, "met": "", "url": (old or {}).get("url") or f"https://app.hubspot.com/contacts/{PORTAL}/record/0-3/{deal_id}",
           "pov": pov, "today": True, "asof": asof}
    return rec


def merge(page: dict, records: list[dict], asof: str) -> dict:
    """Replace the page's records for the refreshed deals; stamp the rest with the page's old asof so their past decisions still match."""
    old_asof = page["meta"].get("asof", "")
    by_id = {r["id"]: r for r in records}
    deals = []
    for d in page["deals"]:
        if d["id"] in by_id:
            deals.append(by_id.pop(d["id"]))
        else:
            d.setdefault("asof", old_asof)
            d["today"] = False
            deals.append(d)
    deals = sorted(deals, key=lambda d: (not d.get("today"), d.get("stage", "")))
    return {"meta": {**page["meta"], "asof": asof, "live": True}, "deals": deals}
