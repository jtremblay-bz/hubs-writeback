"""The live approval app. Run locally:  uvicorn deal_update.service.app:app --port 8099
Environment: DEAL_UPDATE_SIGNING_SECRET, DEAL_UPDATE_INGEST_TOKEN, HUBSPOT_PROD_TOKEN (+ HUBSPOT_TOKEN for sandbox tests),
DEAL_UPDATE_PROD_WRITES=1 to allow production writes (also needs the deal on deal_update/prod_allowlist.json),
DEAL_UPDATE_STORE=firestore on Cloud Run."""
from __future__ import annotations

import hmac
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(Path(__file__).resolve().parents[2] / ".env")
from fastapi import FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse  # noqa: E402
from datetime import datetime  # noqa: E402

from deal_update import prod_writer, rules  # noqa: E402
from deal_update.service import actions, adoption, deck, render, storage, tokens  # noqa: E402

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
store = storage.get_store()
HEAD = {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"}


def _page(token: str) -> tuple[str, dict]:
    slug = tokens.verify(token)
    page = store.get_page(slug) if slug else None
    if not page:
        raise HTTPException(404, "This link is not valid or has expired. Ask for a new one.")
    return slug, page


def _writes_on() -> bool:
    """True when approvals really write to HubSpot (the same switches the writer checks), so the page never says Rehearsal while live."""
    return os.environ.get("DEAL_UPDATE_PROD_WRITES") == "1" and (prod_writer.allow_all() or bool(prod_writer.allowed_deals()))


def _log(ev: dict) -> None:
    """Usage tracking must never break a page or an approval."""
    try:
        store.log_event({**ev, "at": datetime.now().isoformat(timespec="seconds")})
    except Exception as e:
        print("event log failed:", type(e).__name__, str(e)[:120], flush=True)


# Manager dashboards: token slug -> (title, HubSpot primary teams it covers). None = everyone. Mint with tokens.sign(slug).
MANAGERS = {"adoption": ("Deal Update adoption", None),
            "adoption-matt-virzi": ("Deal Update adoption: Matt Virzi's team (Core East)", ["Core East"]),
            "adoption-financial-services": ("Deal Update adoption: Financial Services", ["Financial Services"]),
            "adoption-mid-market": ("Deal Update adoption: Mid-Market", ["Mid-Market NB East", "Mid-Market NB West", "Mid-Market AISCs"]),
            "adoption-mid-market-east": ("Deal Update adoption: Mid-Market East", ["Mid-Market NB East"]),
            "adoption-mid-market-west": ("Deal Update adoption: Mid-Market West", ["Mid-Market NB West"]),
            "adoption-public-sector": ("Deal Update adoption: Public Sector", ["Public Sector"])}


def _manager(token: str) -> tuple[str, list[str] | None]:
    slug = tokens.verify(token)
    if slug not in MANAGERS:
        raise HTTPException(404, "This link is not valid or has expired. Ask for a new one.")
    return MANAGERS[slug]


def _doc_ids(page: dict) -> list[str]:
    ids = []
    for d in page["deals"]:
        ids += [d["id"]] + ([d["id"] + "-pov"] if d.get("pov") else [])
    return ids


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/r/{token}", response_class=HTMLResponse)
def rep_page(token: str):
    slug, page = _page(token)
    _log({"type": "open", "slug": slug})
    return HTMLResponse(render.page_html(token, page, store.decisions_for(_doc_ids(page)), live=_writes_on()), headers=HEAD)


@app.post("/r/{token}/act")
async def act(token: str, request: Request):
    slug, page = _page(token)
    form = await request.form()
    doc_id, action = str(form.get("doc_id", "")), str(form.get("action", ""))
    if doc_id not in _doc_ids(page) or action not in ("approve", "decline", "edit"):
        raise HTTPException(400, "Unknown deal or action.")
    edits = {}
    if action == "edit":
        part = "pov" if doc_id.endswith("-pov") else "deal"
        deal = next(d for d in page["deals"] if d["id"] == (doc_id[:-4] if part == "pov" else doc_id))
        rows = (deal.get("pov") or {}).get("rows", []) if part == "pov" else [r for r in deal["rows"] if r["field"] not in render.AUTO]
        for r in rows:
            v = str(form.get("e__" + r["field"], r["after"])).strip()
            same = r["field"] == "next_step_date" and v and rules.parse_date(v) and rules.parse_date(v) == rules.parse_date(r["after"])
            if v != r["after"].strip() and not same:
                edits[r["field"]] = v
        nd, ns = next((r for r in rows if r["field"] == "next_step_date"), None), next((r for r in rows if r["field"] == "hs_next_step"), None)
        if nd and ns and "next_step_date" in edits and "hs_next_step" not in edits and edits["next_step_date"] and nd["after"].strip() in ns["after"]:
            edits["hs_next_step"] = ns["after"].replace(nd["after"].strip(), edits["next_step_date"])   # date picked, text still had the old date
        if not edits:
            action = "approve"                       # nothing was changed, so it is a plain approval
    rec = actions.apply(store, page, page["meta"]["rep"], doc_id, action, edits, str(form.get("comment", "")))
    _log({"type": "act", "slug": slug, "doc": doc_id, "action": action, "status": (rec.get("result") or {}).get("status", "")})
    return RedirectResponse(f"/r/{token}#d{doc_id.replace('-pov', '')}", status_code=303, headers=HEAD)


def _adoption_data(only_teams: list[str] | None) -> dict:
    try:
        teams = {o["name"]: o["team"] for o in actions.get_owners().values()}
    except Exception as e:
        print("owner teams unavailable:", type(e).__name__, flush=True)
        teams = {}
    return adoption.compute(store.list_all("proposals"), store.list_all("decisions"), store.list_all("events"), teams=teams, only_teams=only_teams)


@app.get("/adoption/{token}", response_class=HTMLResponse)
def adoption_page(token: str):
    title, teams = _manager(token)
    return HTMLResponse(adoption.page_html(_adoption_data(teams), title), headers=HEAD)


@app.get("/adoption/{token}/json")
def adoption_json(token: str):
    _, teams = _manager(token)
    d = _adoption_data(teams)
    d["fields"] = dict(d["fields"])
    d["reps"] = [{**r, "status": r["status"][0]} for r in d["reps"]]
    return JSONResponse(d, headers=HEAD)


@app.get("/adoption/{token}/csv")
def adoption_csv(token: str):
    _, teams = _manager(token)
    return PlainTextResponse(adoption.csv_text(_adoption_data(teams)), headers={**HEAD, "Content-Disposition": "attachment; filename=deal_update_adoption.csv"})


@app.post("/admin/ingest")
async def ingest(request: Request, authorization: str = Header("")):
    want = os.environ.get("DEAL_UPDATE_INGEST_TOKEN", "")
    if not want or not hmac.compare_digest(authorization, "Bearer " + want):
        raise HTTPException(401, "Not allowed.")
    body = await request.json()
    store.put_page(body["slug"], body["page"])
    return JSONResponse({"stored": body["slug"], "deals": len(body["page"]["deals"])})


# ---- Deal review deck button (HubSpot link -> queue -> worker on Joe's Mac -> Google Slides link) ----
def _deck_ok(deal: str, k: str) -> None:
    try:
        ok = deck.valid(deal, k)
    except RuntimeError:
        raise HTTPException(503, "Deck button is not configured.")
    if not ok:
        raise HTTPException(404, "This link is not valid. Open the deck button from the HubSpot deal.")


def _worker_ok(authorization: str) -> None:
    want = os.environ.get("DECK_WORKER_TOKEN", "")
    if not want or not hmac.compare_digest(authorization, "Bearer " + want):
        raise HTTPException(401, "Not allowed.")


@app.get("/deck/{deal}", response_class=HTMLResponse)
def deck_page(deal: str, k: str = ""):
    _deck_ok(deal, k)
    return HTMLResponse(deck.page_html(deal, k, deck.get(store, deal), render.LOGO), headers=HEAD)


@app.get("/deck/{deal}/status")
def deck_status(deal: str, k: str = ""):
    _deck_ok(deal, k)
    return JSONResponse(deck.view(deck.get(store, deal)), headers=HEAD)


@app.post("/deck/{deal}/start")
def deck_start(deal: str, k: str = ""):
    _deck_ok(deal, k)
    deck.request(store, deal)
    _log({"type": "deck_request", "deal": deal})
    return RedirectResponse(f"/deck/{deal}?k={k}", status_code=303, headers=HEAD)


@app.post("/admin/deck/claim")
def deck_claim(authorization: str = Header("")):
    _worker_ok(authorization)
    return JSONResponse(deck.claim(store) or {}, headers=HEAD)


@app.post("/admin/deck/{deal}/update")
async def deck_update(deal: str, request: Request, authorization: str = Header("")):
    _worker_ok(authorization)
    if not deal.isdigit():
        raise HTTPException(400, "Bad deal id.")
    return JSONResponse(deck.view(deck.update(store, deal, await request.json())), headers=HEAD)


@app.post("/hs/deck")
async def hs_deck(request: Request, x_card_key: str = Header("")):
    """Called by the HubSpot deal card (hubspot.fetch). HubSpot's proxy rejects custom headers, so the key travels in the body (field k); the header still works for curl. Only people inside the portal can load the card."""
    want = os.environ.get("DECK_CARD_KEY", "")
    raw = await request.body()
    try:
        body = json.loads(raw or b"{}")
    except Exception:
        body = None
    if isinstance(body, str):  # hubspot.fetch stringifies the body a second time
        try:
            body = json.loads(body)
        except Exception:
            body = None
    if not isinstance(body, dict):
        seen = raw[:80].decode("utf-8", "replace").replace(want or "\x00", "<key>")
        raise HTTPException(400, f"Bad body (type={request.headers.get('content-type','')}, len={len(raw)}): {seen}")
    key = x_card_key or str(body.get("k", ""))
    if not want or not hmac.compare_digest(key, want):
        raise HTTPException(401, "Not allowed.")
    deal, action = str(body.get("deal", "")), str(body.get("action", "status"))
    if not deal.isdigit() or action not in ("status", "start"):
        raise HTTPException(400, "Bad request.")
    if action == "start":
        deck.request(store, deal)
        _log({"type": "deck_request", "deal": deal, "via": "card"})
    return JSONResponse(deck.view(deck.get(store, deal)), headers=HEAD)
