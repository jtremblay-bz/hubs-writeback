"""Manager adoption dashboard: who has the link, who opened it, who acted, what they decided, what got written.

Built from three things the service already keeps: the pages (who was invited, how many items), the decisions (what each
rep decided and what happened in HubSpot) and the event log (page opens and every click, from the day tracking began).
Server-rendered, no script, so nothing a rep typed (a decline comment) can run as code.
"""
from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from datetime import datetime, timedelta

from .render import CSS, LABEL, LOGO, esc

BLOCKED = ("fix", "held", "error", "not_live")
WRITTEN = ("written", "partial")
CSS_EXTRA = """
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px}.tile{background:var(--surface);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.tile b{display:block;font-size:26px;line-height:1.1}.tile span{color:var(--muted);font-size:13px}.tile.g b{color:var(--good)}.tile.r b{color:var(--bad)}.tile.y b{color:var(--warn)}
table.t th{position:sticky;top:0}.num{text-align:right;font-variant-numeric:tabular-nums}.bar2{height:10px;background:var(--line);border-radius:5px;min-width:80px}.bar2>i{display:block;height:100%;background:var(--good);border-radius:5px}
.pill{font-size:12px;padding:1px 8px;border-radius:10px;white-space:nowrap}.s-none{background:var(--bad-soft);color:var(--bad)}.s-open{background:var(--warn-soft);color:var(--warn)}.s-act{background:var(--good-soft);color:var(--good)}.s-dec{background:var(--accent-soft);color:var(--accent)}
.days{display:grid;grid-template-columns:90px 1fr 1fr;gap:4px 10px;font-size:13px;align-items:center}.days i{display:block;height:12px;background:var(--accent);border-radius:3px}.days i.d{background:var(--good)}
"""


def _day(ts: str) -> str:
    return (ts or "")[:10]


def compute(pages: list[dict], decisions: list[dict], events: list[dict], today: datetime | None = None,
            teams: dict[str, str] | None = None, only_teams: list[str] | None = None) -> dict:
    """teams maps a person's name to their primary HubSpot team; only_teams limits the view to those teams (a manager's view)."""
    today = today or datetime.now()
    if only_teams is not None:
        keep = {n for n, t in (teams or {}).items() if t in only_teams}
        pages = [p for p in pages if p.get("meta", {}).get("rep") in keep]
        decisions = [d for d in decisions if d.get("by") in keep]
        slugs = {p.get("_id") for p in pages}
        events = [e for e in events if e.get("slug") in slugs]
    opens: dict[str, list[str]] = defaultdict(list)
    acts: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        if e.get("type") == "open":
            opens[e.get("slug", "")].append(e.get("at", ""))
        elif e.get("type") == "act":
            acts[e.get("slug", "")].append(e)
    first_event = min((e.get("at", "") for e in events), default="")
    by_rep: dict[str, list[dict]] = defaultdict(list)
    for d in decisions:
        by_rep[d.get("by", "")].append(d)

    reps = []
    for pg in pages:
        m = pg.get("meta", {})
        slug, name, kind = pg.get("_id", ""), m.get("rep", ""), m.get("kind", "ae")
        deals = pg.get("deals", [])
        items = len(deals) if kind == "ae" else sum(1 for d in deals if d.get("pov"))
        mine = by_rep.get(name, [])
        c = Counter(d.get("decision") for d in mine)
        st = Counter((d.get("result") or {}).get("status") for d in mine)
        o = sorted(opens.get(slug, []))
        last_act = max([d.get("at", "") for d in mine] or [""])
        decided = c["approve"] + c["edit"] + c["decline"]
        if decided and c["decline"] == decided:
            status = ("Declined everything", "s-dec")
        elif decided:
            status = ("Active", "s-act")
        elif o:
            status = ("Opened, no action", "s-open")
        else:
            status = ("Not opened" + ("" if first_event else " (open tracking starts now)"), "s-none")
        reps.append({"slug": slug, "name": name, "kind": kind, "items": items, "opens": len(o), "last_open": o[-1] if o else "",
                     "approved": c["approve"], "edited": c["edit"], "declined": c["decline"], "decided": decided,
                     "written": sum(st[k] for k in WRITTEN), "blocked": sum(st[k] for k in BLOCKED), "last_act": last_act,
                     "coverage": (decided / items) if items else 0.0, "status": status, "team": (teams or {}).get(name, "")})
    order = {"s-none": 0, "s-open": 1, "s-dec": 2, "s-act": 3}
    reps.sort(key=lambda r: (order[r["status"][1]], r["name"]))

    declines = [d for d in decisions if d.get("decision") == "decline"]
    problems = [d for d in decisions if (d.get("result") or {}).get("status") in BLOCKED]
    fields = Counter()
    for d in decisions:
        for f in (d.get("result") or {}).get("written") or []:
            fields[f] += 1
    days = []
    for i in range(13, -1, -1):
        day = (today - timedelta(days=i)).strftime("%Y-%m-%d")
        days.append({"day": day, "openers": len({s for s, ts in opens.items() for t in ts if _day(t) == day}),
                     "decisions": sum(1 for d in decisions if _day(d.get("at", "")) == day)})
    totals = {"invited": len(reps), "opened": sum(1 for r in reps if r["opens"] or r["decided"]), "acted": sum(1 for r in reps if r["decided"]),
              "approved": sum(r["approved"] for r in reps), "edited": sum(r["edited"] for r in reps), "declined": sum(r["declined"] for r in reps),
              "written": sum(r["written"] for r in reps), "blocked": sum(r["blocked"] for r in reps), "items": sum(r["items"] for r in reps),
              "tracking_since": first_event[:10]}
    deal_names = {d["id"]: d.get("name", d["id"]) for pg in pages for d in pg.get("deals", [])}
    return {"deal_names": deal_names, "totals": totals, "reps": reps, "declines": declines, "problems": problems, "fields": fields, "days": days}


def _tile(label: str, value, cls: str = "") -> str:
    return f'<div class="tile {cls}"><b>{esc(value)}</b><span>{esc(label)}</span></div>'


def page_html(data: dict, title: str = "Deal Update adoption") -> str:
    t, reps, dn = data["totals"], data["reps"], data["deal_names"]
    pct = lambda a, b: f"{round(100 * a / b)}%" if b else "0%"
    tiles = "".join([
        _tile("reps and SEs invited", t["invited"]),
        _tile("have opened their link (anyone who decided counts)", f'{t["opened"]} ({pct(t["opened"], t["invited"])})'),
        _tile("have made at least one decision", f'{t["acted"]} ({pct(t["acted"], t["invited"])})', "g"),
        _tile("approved", t["approved"], "g"), _tile("approved with edits", t["edited"], "g"), _tile("declined", t["declined"], "y"),
        _tile("written to HubSpot", t["written"], "g"), _tile("blocked or needs a fix", t["blocked"], "r" if t["blocked"] else ""),
    ])
    rows = []
    for r in reps:
        cov = round(100 * r["coverage"])
        rows.append(f'<tr><td><b>{esc(r["name"])}</b><div class="meta">{"SE" if r["kind"] == "se" else "AE"}{(" · " + esc(r["team"])) if r.get("team") else ""}</div></td>'
                    f'<td><span class="pill {r["status"][1]}">{esc(r["status"][0])}</span></td>'
                    f'<td class="num">{r["items"]}</td><td class="num">{r["opens"]}</td><td>{esc(r["last_open"][:16].replace("T", " "))}</td>'
                    f'<td class="num">{r["approved"]}</td><td class="num">{r["edited"]}</td><td class="num">{r["declined"]}</td>'
                    f'<td class="num">{r["written"]}</td><td class="num">{r["blocked"] or ""}</td>'
                    f'<td><div class="bar2" title="{r["decided"]} of {r["items"]}"><i style="width:{min(cov, 100)}%"></i></div>{cov}%</td>'
                    f'<td>{esc(r["last_act"][:16].replace("T", " "))}</td></tr>')
    rep_table = (f'<div class="scroll"><table class="t"><tr><th>Person</th><th>Status</th><th>Deals to review</th><th>Opens since {esc(t["tracking_since"] or "tracking began")}</th><th>Last opened</th><th>Approved</th>'
                 '<th>Edited</th><th>Declined</th><th>Written</th><th>Blocked</th><th>Decided</th><th>Last decision</th></tr>' + "".join(rows) + "</table></div>")
    dec = "".join(f'<tr><td>{esc(d.get("by"))}</td><td>{esc(dn.get(d.get("deal"), d.get("deal")))}{" (POV)" if d.get("part") == "pov" else ""}</td><td>{esc(d.get("at", "")[:16].replace("T", " "))}</td>'
                  f'<td>{esc(d.get("comment") or "No reason given")}</td></tr>' for d in sorted(data["declines"], key=lambda d: d.get("at", ""), reverse=True))
    prob = "".join(f'<tr><td>{esc(d.get("by"))}</td><td>{esc(dn.get(d.get("deal"), d.get("deal")))}{" (POV)" if d.get("part") == "pov" else ""}</td><td>{esc((d.get("result") or {}).get("status"))}</td>'
                   f'<td>{esc((d.get("result") or {}).get("reason") or "")} {esc("; ".join(f"{LABEL.get(k, k)}: {v}" for k, v in ((d.get("result") or {}).get("errors") or {}).items()))}</td></tr>'
                   for d in sorted(data["problems"], key=lambda d: d.get("at", ""), reverse=True))
    mx = max([d["openers"] for d in data["days"]] + [d["decisions"] for d in data["days"]] + [1])
    days = "".join(f'<span>{esc(d["day"][5:])}</span><span><i style="width:{100 * d["openers"] / mx}%"></i> {d["openers"]}</span>'
                   f'<span><i class="d" style="width:{100 * d["decisions"] / mx}%"></i> {d["decisions"]}</span>' for d in data["days"])
    fld = "".join(f'<tr><td>{esc(LABEL.get(f, f))}</td><td class="num">{n}</td></tr>' for f, n in data["fields"].most_common())
    note = ((f'Page opens are only counted from {esc(t["tracking_since"])}, so earlier opens are not shown; anyone with a decision has opened their page. ' if t["tracking_since"] else "Open tracking has not recorded anything yet. ")
            + "Decision times of 11/25 09:17 are when held approvals were replayed after writes went live, not the original click.")
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="robots" content="noindex">'
            f'<title>{esc(title)}</title><style>{CSS}{CSS_EXTRA}</style></head><body><main>'
            f'<header class="brand"><span class="logo"><img alt="Blitzy" src="data:image/webp;base64,{LOGO}"></span><div><h1>{esc(title)}</h1>'
            f'<p class="sub">Who is using it, what they decide, and what reached HubSpot. {note} Decisions are counted from the stored records.</p></div></header>'
            f'<div class="tiles">{tiles}</div><h2>By person (not opened first, so the nudge list is at the top)</h2>{rep_table}'
            f'<h2>Last 14 days</h2><div class="days"><b>Day</b><b>People who opened</b><b>Decisions made</b>{days}</div>'
            f'<h2>Declines and the reason given ({len(data["declines"])})</h2>'
            + (f'<div class="scroll"><table class="t"><tr><th>Person</th><th>Deal</th><th>When</th><th>Comment</th></tr>{dec}</table></div>' if dec else '<p class="note">No declines.</p>')
            + f'<h2>Not written to HubSpot, needs follow-up ({len(data["problems"])})</h2>'
            + (f'<div class="scroll"><table class="t"><tr><th>Person</th><th>Deal</th><th>Status</th><th>Reason</th></tr>{prob}</table></div>' if prob else '<p class="note">Nothing blocked.</p>')
            + f'<h2>Fields written to HubSpot</h2>'
            + (f'<div class="scroll"><table class="t"><tr><th>Field</th><th>Times written</th></tr>{fld}</table></div>' if fld else '<p class="note">None yet.</p>')
            + '<p class="note">This page is for managers. The link is personal, so do not forward it.</p></main></body></html>')


def csv_text(data: dict) -> str:
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["person", "kind", "status", "items", "opens", "last_opened", "approved", "edited", "declined", "written", "blocked", "decided_pct", "last_decision"])
    for r in data["reps"]:
        w.writerow([r["name"], r["kind"], r["status"][0], r["items"], r["opens"], r["last_open"], r["approved"], r["edited"], r["declined"],
                    r["written"], r["blocked"], round(100 * r["coverage"]), r["last_act"]])
    return out.getvalue()
