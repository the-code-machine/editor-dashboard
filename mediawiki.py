"""
MediaWiki API client for the Editor Activity Dashboard.

We hit:
- list=usercontribs        → all contributions (paginated)
- list=users + usprop=*    → registration date, edit count, groups
- meta=globaluserinfo      → cross-wiki edit count, attached wikis

Endpoint base is configurable so the user can pick a wiki (en, hi, fr, …).
"""

from __future__ import annotations
import datetime as dt
from collections import Counter, defaultdict
from typing import Any

import requests

USER_AGENT = (
    "EditorActivityDashboard/0.1 "
    "(https://github.com/the-code-machine/editor-activity-dashboard; "
    "User:Status_401)"
)

# Project → API endpoint
PROJECTS = {
    "en.wikipedia":   "https://en.wikipedia.org/w/api.php",
    "hi.wikipedia":   "https://hi.wikipedia.org/w/api.php",
    "fr.wikipedia":   "https://fr.wikipedia.org/w/api.php",
    "es.wikipedia":   "https://es.wikipedia.org/w/api.php",
    "de.wikipedia":   "https://de.wikipedia.org/w/api.php",
    "ar.wikipedia":   "https://ar.wikipedia.org/w/api.php",
    "commons":        "https://commons.wikimedia.org/w/api.php",
    "wikidata":       "https://www.wikidata.org/w/api.php",
    "meta":           "https://meta.wikimedia.org/w/api.php",
}

NAMESPACE_LABELS = {
    0: "Article", 1: "Talk", 2: "User", 3: "User talk",
    4: "Project", 5: "Project talk", 6: "File", 7: "File talk",
    8: "MediaWiki", 9: "MediaWiki talk", 10: "Template", 11: "Template talk",
    12: "Help", 13: "Help talk", 14: "Category", 15: "Category talk",
    100: "Portal", 101: "Portal talk", 118: "Draft", 119: "Draft talk",
    828: "Module", 829: "Module talk",
}

session = requests.Session()
session.headers.update({"User-Agent": USER_AGENT})


def _api(project: str) -> str:
    if project not in PROJECTS:
        raise ValueError(f"Unknown project: {project}")
    return PROJECTS[project]


# ─── USER INFO ─────────────────────────────────────────────────────

def get_user_info(username: str, project: str) -> dict[str, Any]:
    """Account-level info: registration, edit count, groups."""
    resp = session.get(_api(project), params={
        "action": "query",
        "format": "json",
        "list": "users",
        "ususers": username,
        "usprop": "blockinfo|groups|editcount|registration|gender",
    }, timeout=15)
    resp.raise_for_status()
    data = resp.json()
    users = data.get("query", {}).get("users", [])
    if not users:
        return {"missing": True}
    u = users[0]
    if "missing" in u or "invalid" in u:
        return {"missing": True, "name": u.get("name")}

    return {
        "name":         u.get("name"),
        "user_id":      u.get("userid"),
        "edit_count":   u.get("editcount", 0),
        "registration": u.get("registration"),
        "groups":       [g for g in u.get("groups", []) if g != "*" and g != "user"],
        "gender":       u.get("gender", "unknown"),
        "blocked":      "blockid" in u,
    }


def get_global_info(username: str) -> dict[str, Any]:
    """Cross-wiki stats from meta.wikimedia.org."""
    try:
        resp = session.get(_api("meta"), params={
            "action": "query",
            "format": "json",
            "meta": "globaluserinfo",
            "guiuser": username,
            "guiprop": "editcount|merged|groups",
        }, timeout=15)
        resp.raise_for_status()
        gui = resp.json().get("query", {}).get("globaluserinfo", {})
        if "missing" in gui:
            return {"missing": True}

        merged = gui.get("merged", [])
        return {
            "global_edit_count": gui.get("editcount", 0),
            "wiki_count":        len(merged),
            "global_groups":     gui.get("groups", []),
            "registration":      gui.get("registration"),
            "top_wikis": sorted(
                [{"wiki": m.get("wiki"), "edits": m.get("editcount", 0)} for m in merged],
                key=lambda x: x["edits"], reverse=True,
            )[:10],
        }
    except Exception:
        return {"missing": True}


# ─── CONTRIBUTIONS ─────────────────────────────────────────────────

def fetch_contributions(
    username: str, project: str, max_contribs: int = 1500
) -> list[dict[str, Any]]:
    """
    Pull recent contributions, paginating with `uccontinue`.
    `max_contribs` caps total fetch so big accounts don't time out.
    Default 1500 covers ~1 year for active editors.
    """
    api = _api(project)
    all_contribs: list[dict[str, Any]] = []
    cont: dict[str, str] = {}

    while len(all_contribs) < max_contribs:
        params = {
            "action":   "query",
            "format":   "json",
            "list":     "usercontribs",
            "ucuser":   username,
            "uclimit":  500,  # max per request
            "ucprop":   "title|timestamp|comment|sizediff|flags|ids",
            "ucdir":    "older",
        }
        params.update(cont)

        try:
            resp = session.get(api, params=params, timeout=20)
            resp.raise_for_status()
            data = resp.json()
        except Exception as e:
            # Return whatever we got rather than failing the whole request
            break

        chunk = data.get("query", {}).get("usercontribs", [])
        if not chunk:
            break
        all_contribs.extend(chunk)

        if "continue" not in data:
            break
        cont = data["continue"]

    return all_contribs[:max_contribs]


# ─── DERIVE STATS ──────────────────────────────────────────────────

def build_dashboard(username: str, project: str) -> dict[str, Any]:
    """Top-level orchestrator that returns everything the UI needs."""
    user = get_user_info(username, project)
    if user.get("missing"):
        return {"error": f"User '{username}' not found on {project}"}

    contribs   = fetch_contributions(username, project)
    global_    = get_global_info(username)

    # Heatmap: edits per UTC date for the last 365 days
    today      = dt.datetime.now(dt.timezone.utc).date()
    one_yr_ago = today - dt.timedelta(days=364)
    daily      = Counter()

    # Hour-of-day distribution (UTC)
    hourly     = Counter()

    # Day-of-week distribution (Mon=0)
    dow        = Counter()

    # Namespace counts
    ns_counter = Counter()

    # Top edited pages
    page_counter = Counter()

    # Recent edits sample (for the table)
    recent: list[dict[str, Any]] = []

    bytes_added   = 0
    bytes_removed = 0
    minor_count   = 0

    for c in contribs:
        ts = c.get("timestamp")
        if not ts:
            continue
        try:
            d = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            continue

        date_only = d.date()
        if one_yr_ago <= date_only <= today:
            daily[date_only.isoformat()] += 1

        hourly[d.hour] += 1
        dow[d.weekday()] += 1
        ns_counter[c.get("ns", 0)] += 1
        page_counter[c.get("title", "Unknown")] += 1

        size = c.get("sizediff", 0) or 0
        if size > 0:
            bytes_added += size
        else:
            bytes_removed += abs(size)

        if "minor" in c:
            minor_count += 1

        if len(recent) < 25:
            recent.append({
                "title":     c.get("title"),
                "timestamp": ts,
                "comment":   c.get("comment", ""),
                "ns":        c.get("ns", 0),
                "ns_label":  NAMESPACE_LABELS.get(c.get("ns", 0), f"NS{c.get('ns', 0)}"),
                "sizediff":  size,
                "minor":     "minor" in c,
                "revid":     c.get("revid"),
            })

    # Build heatmap as a list of {date, count} for the past 365 days
    heatmap = []
    cursor = one_yr_ago
    while cursor <= today:
        heatmap.append({
            "date":  cursor.isoformat(),
            "count": daily.get(cursor.isoformat(), 0),
        })
        cursor += dt.timedelta(days=1)

    # Top pages
    top_pages = [
        {"title": t, "count": n,
         "ns": next((x.get("ns", 0) for x in contribs if x.get("title") == t), 0)}
        for t, n in page_counter.most_common(10)
    ]

    # Namespace breakdown for chart
    ns_breakdown = sorted(
        [{"ns": ns, "label": NAMESPACE_LABELS.get(ns, f"NS{ns}"), "count": cnt}
         for ns, cnt in ns_counter.items()],
        key=lambda x: x["count"], reverse=True,
    )

    return {
        "user":         user,
        "global":       global_,
        "project":      project,
        "stats": {
            "contribs_fetched": len(contribs),
            "bytes_added":      bytes_added,
            "bytes_removed":    bytes_removed,
            "minor_count":      minor_count,
            "active_days":      sum(1 for h in heatmap if h["count"] > 0),
            "max_day":          max((h["count"] for h in heatmap), default=0),
        },
        "heatmap":      heatmap,
        "hourly":       [hourly.get(h, 0) for h in range(24)],
        "dow":          [dow.get(d, 0) for d in range(7)],
        "ns_breakdown": ns_breakdown,
        "top_pages":    top_pages,
        "recent":       recent,
    }