"""Deal review deck button. A signed link on the HubSpot deal opens /deck/<deal>; one click queues a job; a worker on
Joe's Mac (scripts/deck_worker.py, `claude -p` with the Blitzy Deal Review skill) builds the Google Slides deck and posts
the link back. State is one doc per deal in coll `deck_jobs`. Env: DECK_KEY (signs deal links), DECK_WORKER_TOKEN (worker auth)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import html
import os
import time
from datetime import datetime, timezone

COLL = "deck_jobs"
STALE_RUNNING = 60 * 60          # a job "running" for an hour is treated as dead and can be requeued


def _key() -> bytes:
    k = os.environ.get("DECK_KEY", "")
    if len(k) < 16:
        raise RuntimeError("DECK_KEY must be set (16+ characters).")
    return k.encode()


def sign(deal: str) -> str:
    return base64.urlsafe_b64encode(hmac.new(_key(), f"deck.{deal}".encode(), hashlib.sha256).digest()[:15]).decode().rstrip("=")


def valid(deal: str, k: str) -> bool:
    return deal.isdigit() and hmac.compare_digest(sign(deal), k or "")


def link(base: str, deal: str) -> str:
    return f"{base.rstrip('/')}/deck/{deal}?k={sign(deal)}"


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get(store, deal: str) -> dict | None:
    return store.get_doc(COLL, deal)


def request(store, deal: str, who: str = "") -> dict:
    cur = get(store, deal)
    if cur and cur["status"] in ("queued", "running") and time.time() - cur.get("touched", 0) < STALE_RUNNING:
        return cur
    doc = {"deal": deal, "status": "queued", "requested_at": now(), "touched": time.time(), "message": "Waiting for the build machine.",
           "name": (cur or {}).get("name", ""), "prev_url": (cur or {}).get("deck_url", "")}
    store.put_doc(COLL, deal, doc)
    return doc


def claim(store) -> dict | None:
    queued = sorted([d for d in store.list_all(COLL) if d["status"] == "queued"], key=lambda d: d["requested_at"])
    if not queued:
        return None
    d = {k: v for k, v in queued[0].items() if k != "_id"}
    d.update(status="running", started_at=now(), touched=time.time(), message="Reading HubSpot, Gong, Drive and Slack.")
    store.put_doc(COLL, d["deal"], d)
    return d


def update(store, deal: str, patch: dict) -> dict:
    d = {k: v for k, v in (get(store, deal) or {"deal": deal}).items() if k != "_id"}
    for k in ("status", "message", "deck_url", "name"):
        if k in patch:
            d[k] = str(patch[k])[:500]
    d["touched"] = time.time()
    if d.get("status") == "done":
        d["finished_at"] = now()
    store.put_doc(COLL, deal, d)
    return d


def view(d: dict | None) -> dict:
    d = d or {}
    return {"status": d.get("status", "none"), "message": d.get("message", ""), "deck_url": d.get("deck_url") or "",
            "prev_url": d.get("prev_url", ""), "name": d.get("name", ""), "requested_at": d.get("requested_at", ""),
            "finished_at": d.get("finished_at", "")}


def page_html(deal: str, k: str, d: dict | None, logo: str) -> str:
    e = html.escape
    v = view(d)
    name = e(v["name"] or f"Deal {deal}")
    st = v["status"]
    url = v["deck_url"] or v["prev_url"]
    btn_label = "Rebuild the deck" if url else "Build the deal review deck"
    css = ("body{font:16px/1.5 -apple-system,system-ui,sans-serif;background:#f4f6f8;color:#17212b;margin:0;padding:28px 16px}"
           "main{max-width:640px;margin:0 auto;background:#fff;border:1px solid #dbe1e8;border-radius:10px;padding:24px;display:grid;gap:14px}"
           "h1{font-size:22px;margin:0}.sub{color:#596677;font-size:14px}.logo img{height:30px}"
           "a.go,button{font:inherit;background:#5c39f2;color:#fff;border:0;border-radius:6px;padding:10px 18px;cursor:pointer;text-decoration:none;display:inline-block}"
           "button.alt{background:#fff;color:#5c39f2;border:1px solid #5c39f2}.box{background:#edeafd;border-radius:8px;padding:12px 14px}"
           ".bad{background:#fbe9e7}.ok{background:#e5f4ec}.bar{height:6px;background:#dbe1e8;border-radius:3px;overflow:hidden}"
           ".bar i{display:block;height:6px;width:40%;background:#5c39f2;animation:m 1.4s infinite ease-in-out}"
           "@keyframes m{0%{margin-left:-40%}100%{margin-left:100%}}")
    if st in ("queued", "running"):
        body = (f'<div class="box" id="s"><b id="m">{e(v["message"])}</b><div class="bar" style="margin-top:10px"><i></i></div></div>'
                '<p class="sub">This takes about 15 to 25 minutes. You can leave this page open; it updates by itself.</p>')
    elif st == "done":
        body = f'<div class="box ok" id="s"><b>Deck ready.</b> <span class="sub">{e(v["finished_at"][:16].replace("T"," "))} UTC</span></div><p><a class="go" href="{e(v["deck_url"])}" target="_blank" rel="noopener">Open the deck</a></p>'
    elif st == "error":
        body = f'<div class="box bad" id="s"><b>The build failed.</b><br>{e(v["message"])}</div>' + (f'<p><a class="go" href="{e(url)}" target="_blank" rel="noopener">Open the previous deck</a></p>' if url else "")
    else:
        body = '<p>No deck yet for this deal. The build reads HubSpot, Gong, Drive, Gmail, Calendar and Slack, then fills the Blitzy Deal Review template.</p>'
    action = ""
    if st not in ("queued", "running"):
        action = (f'<form method="post" action="/deck/{e(deal)}/start?k={e(k)}"><button class="{"alt" if url else ""}" type="submit">{btn_label}</button></form>')
    poll = ""
    if st in ("queued", "running"):
        poll = (f"<script>(function t(){{fetch('/deck/{e(deal)}/status?k={e(k)}').then(r=>r.json()).then(j=>{{"
                "if(j.status==='done'||j.status==='error'){location.reload();return}"
                "var m=document.getElementById('m');if(m)m.textContent=j.message;setTimeout(t,5000)}).catch(function(){setTimeout(t,8000)})})()</script>")
    return (f'<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Deal review: {name}</title>'
            f'<style>{css}</style><main><div class="logo"><img alt="Blitzy" src="data:image/png;base64,{logo}"></div>'
            f'<h1>Deal review deck: {name}</h1><div class="sub">HubSpot deal {e(deal)}. Internal only.</div>{body}{action}{poll}</main>')
