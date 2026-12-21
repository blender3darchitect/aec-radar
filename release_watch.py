#!/usr/bin/env python3
"""AEC Radar release watcher: new versions of the tools in watchlist.json -> public/releases.xml.

Standard library only. Run after radar.py in the same workflow (it reuses public/).
State: state/releases_seen.json (last version seen per repo) and state/releases_items.json (feed entries).
"""
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
WATCH_PATH = os.path.join(ROOT, "watchlist.json")
STATE_DIR = os.path.join(ROOT, "state")
SEEN_PATH = os.path.join(STATE_DIR, "releases_seen.json")
ITEMS_PATH = os.path.join(STATE_DIR, "releases_items.json")
OUT_DIR = os.path.join(ROOT, "public")
FEED_FILE = "releases.xml"
FEED_TITLE = "AEC Radar: releases of watched tools"
SITE = "https://blender3darchitect.github.io/aec-radar/"
MAX_ITEMS = 300
NOTES_CHARS = 4000

TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
NOW = dt.datetime.now(dt.timezone.utc)


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)


def http_json(url):
    h = {"User-Agent": "aec-radar", "Accept": "application/vnd.github+json",
         "X-GitHub-Api-Version": "2022-11-28"}
    if TOKEN:
        h["Authorization"] = f"Bearer {TOKEN}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        log(f"  ! HTTP {e.code} for {url}")
    except Exception as e:  # one bad repo must not stop the run
        log(f"  ! {type(e).__name__}: {e} for {url}")
    return None


def norm(v):
    """'v0.1.2322', '0.1.2322' and 'detailcraft-v0.1.2322' compare equal."""
    return re.sub(r"^[^\d]*", "", (v or "").strip().lower())


def ignored(tag, patterns):
    return any(re.search(p, tag) for p in patterns)


def releases_for(entry, patterns):
    """Newest first: [{tag, name, date, url, notes, prerelease}]."""
    repo = entry["repo"]
    if entry.get("track") == "commits":
        data = http_json(f"https://api.github.com/repos/{repo}/commits?per_page=1")
        if not data:
            return []
        c = data[0]
        msg = c["commit"]["message"]
        return [{"tag": c["sha"][:7], "name": msg.splitlines()[0][:100], "date": c["commit"]["committer"]["date"],
                 "url": c["html_url"], "notes": msg, "prerelease": False}]
    data = http_json(f"https://api.github.com/repos/{repo}/releases?per_page=30")
    prefix = entry.get("tag_prefix", "")
    out = []
    for r in data or []:
        if r.get("draft") or ignored(r["tag_name"], patterns) or not r["tag_name"].startswith(prefix):
            continue
        out.append({"tag": r["tag_name"], "name": r.get("name") or r["tag_name"],
                    "date": r.get("published_at") or r.get("created_at"), "url": r["html_url"],
                    "notes": r.get("body") or "", "prerelease": bool(r.get("prerelease"))})
    # Drop pre-releases when the repo also ships stable ones (unless it only ships alphas on purpose).
    if not entry.get("include_prerelease") and any(not r["prerelease"] for r in out):
        out = [r for r in out if not r["prerelease"]]
    if not out and data == []:
        # Repo with tags but no GitHub releases: fall back to tags (no notes, no dates).
        tags = http_json(f"https://api.github.com/repos/{repo}/tags?per_page=30") or []
        for t in tags:
            if not ignored(t["name"], patterns) and t["name"].startswith(prefix):
                out.append({"tag": t["name"], "name": t["name"], "date": iso(NOW),
                            "url": f"https://github.com/{repo}/releases/tag/{t['name']}",
                            "notes": "", "prerelease": False})
    return out


def behind(rels, last_covered):
    """How many listed versions are newer than the covered one (None if it isn't in the list)."""
    if not last_covered:
        return None
    for i, r in enumerate(rels):
        if norm(r["tag"]) == norm(last_covered):
            return i
    return None


def make_item(entry, rel, n_behind):
    covered = entry.get("last_covered") or entry.get("covered")
    flags = ["UPDATE" if covered else "FIRST LOOK"]
    if entry.get("status") == "workshop":
        flags.append("WORKSHOP")
    if entry.get("status") == "watch":
        flags.append("WATCH")
    if rel["prerelease"]:
        flags.append("PRE")
    if entry.get("track") == "commits":
        flags.append("COMMIT")
    return {
        "id": f"{entry['repo']}@{rel['tag']}",
        "repo": entry["repo"], "name": entry["name"], "kind": entry.get("kind", ""),
        "status": entry.get("status", "active"), "tag": rel["tag"], "title": rel["name"],
        "url": rel["url"], "date": rel["date"] or iso(NOW), "found_at": iso(NOW),
        "notes": rel["notes"][:NOTES_CHARS], "last_covered": entry.get("last_covered"),
        "behind": n_behind, "flags": flags, "covered": bool(covered),
    }


def entry_title(it):
    tags = "".join(f"[{f}]" for f in it["flags"])
    covered = f" (covered {it['last_covered']}" + (f", {it['behind']} behind" if it["behind"] else "") + ")" \
        if it["last_covered"] else (" (covered, version not recorded)" if it.get("covered") else "")
    return f"{tags} {it['name']} {it['tag']}{covered}"


def entry_html(it):
    e = html.escape
    rows = [f"<p><b>{e(it['name'])}</b> · {e(it['kind'])} · status: {e(it['status'])} · "
            f"<a href=\"https://github.com/{e(it['repo'])}\">{e(it['repo'])}</a></p>"]
    if it["last_covered"]:
        rows.append(f"<p>Last covered: {e(it['last_covered'])}"
                    + (f" · {it['behind']} newer versions since" if it["behind"] else "") + "</p>")
    if it["status"] == "workshop":
        rows.append("<p>⚠ Has a workshop: check recorded lessons against this version.</p>")
    notes = it["notes"].strip() or "(no release notes)"
    rows.append(f'<pre style="white-space:pre-wrap">{e(notes)}</pre>')
    return "".join(rows)


def write_feed(items):
    os.makedirs(OUT_DIR, exist_ok=True)
    e = html.escape
    self_url = SITE + FEED_FILE
    parts = ['<?xml version="1.0" encoding="utf-8"?>', '<feed xmlns="http://www.w3.org/2005/Atom">',
             f"<title>{e(FEED_TITLE)}</title>", f'<link href="{e(self_url)}" rel="self"/>',
             f'<link href="{e(SITE)}"/>', f"<id>{e(self_url)}</id>", f"<updated>{iso(NOW)}</updated>"]
    for it in items:
        parts += ["<entry>", f"<title>{e(entry_title(it))}</title>", f'<link href="{e(it["url"])}"/>',
                  f"<id>{e(it['url'])}</id>", f"<updated>{it['found_at']}</updated>",
                  f"<published>{it['date']}</published>", f"<author><name>{e(it['repo'].split('/')[0])}</name></author>",
                  f'<content type="html">{e(entry_html(it))}</content>', "</entry>"]
    parts.append("</feed>")
    with open(os.path.join(OUT_DIR, FEED_FILE), "w", encoding="utf-8") as f:
        f.write("\n".join(parts))

    # Add a section to the index page radar.py wrote (if any).
    index = os.path.join(OUT_DIR, "index.html")
    if os.path.exists(index):
        with open(index, encoding="utf-8") as f:
            page = f.read()
        rows = "".join(f'<li><a href="{e(it["url"])}">{e(entry_title(it))}</a> <small>{it["date"][:10]}</small></li>'
                       for it in items[:100])
        section = (f'<h2>{e(FEED_TITLE)}</h2><p>Feed: <a href="{FEED_FILE}">{FEED_FILE}</a> · '
                   f'{len(items)} items</p><ul>{rows}</ul>')
        page = page.replace("</body>", section + "</body>", 1)
        with open(index, "w", encoding="utf-8") as f:
            f.write(page)


def main():
    watch = load_json(WATCH_PATH, {})
    patterns = watch.get("ignore_tag_patterns", [])
    seen = load_json(SEEN_PATH, {})
    items = load_json(ITEMS_PATH, [])
    # Drop entries a newer filter rule would have skipped (nightlies, test builds...).
    items = [it for it in items if not ignored(it["tag"], patterns)]
    known = {it["id"] for it in items}
    new = 0

    for entry in watch.get("repos", []):
        if entry.get("status") == "paused":
            continue
        repo = entry["repo"]
        rels = releases_for(entry, patterns)
        if not rels:
            log(f"{repo}: nothing found")
            continue
        n_behind = behind(rels, entry.get("last_covered"))
        last_seen = seen.get(repo)
        if last_seen is None:
            # First time this repo is watched: publish only its latest version,
            # and nothing if that is the version already covered.
            fresh = [] if n_behind == 0 else rels[:1]
        else:
            tags = [norm(r["tag"]) for r in rels]
            if norm(last_seen) in tags:
                fresh = rels[:tags.index(norm(last_seen))][:5]
            else:
                # Last seen tag is gone or now filtered out: just take the latest.
                fresh = rels[:1]
        for r in reversed(fresh):
            idx = rels.index(r)
            it = make_item(entry, r, None if n_behind is None else max(n_behind - idx, 0))
            if it["id"] not in known:
                items.insert(0, it)
                known.add(it["id"])
                new += 1
                log(f"{repo}: + {r['tag']}")
        seen[repo] = rels[0]["tag"]

    items = sorted(items, key=lambda it: it["found_at"], reverse=True)[:MAX_ITEMS]
    save_json(SEEN_PATH, seen)
    save_json(ITEMS_PATH, items)
    write_feed(items)
    log(f"Release watch: {new} new, {len(items)} in feed")


if __name__ == "__main__":
    main()
