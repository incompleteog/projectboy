"""Night-shift radar: public, key-less research radar run by GitHub Actions.

Sources: arXiv daily RSS (cs.AI / cs.CL / cs.MA), Hacker News (Algolia public
API), GitHub release Atom feeds for watched repositories. No secrets, no model
calls, deterministic scoring. Run from the repository root:

    python -m radar.radar --out-dir radar
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

UA = "nightshift-radar/1.0 (+https://github.com/incompleteog/projectboy)"
ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_RSS = [
    "https://rss.arxiv.org/rss/cs.AI",
    "https://rss.arxiv.org/rss/cs.CL",
    "https://rss.arxiv.org/rss/cs.MA",
]


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def iso(d):
    return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_get(url, timeout=45, attempts=3):
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as exc:  # noqa: BLE001 - recorded per source by caller
            last = exc
            time.sleep(2 * (i + 1))
    raise last


_TRANS = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})


def norm(text):
    return re.sub(r"\s+", " ", (text or "").translate(_TRANS).lower()).strip()


def kw_hits(text, keywords):
    hits = []
    for kw in keywords:
        k = norm(kw)
        if not k:
            continue
        pat = r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])"
        if re.search(pat, text):
            hits.append(k)
    return hits


def parse_ts(text):
    t = (text or "").strip()
    if not t:
        return None
    for fmt in ("%a, %d %b %Y %H:%M:%S %z", "%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            d = dt.datetime.strptime(t, fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return d
        except ValueError:
            continue
    try:
        d = dt.datetime.fromisoformat(t.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        return None


def parse_arxiv_rss(xml_bytes):
    root = ET.fromstring(xml_bytes)
    out = []
    for it in root.findall("./channel/item"):
        link = (it.findtext("link") or "").strip()
        m = re.search(r"arxiv\.org/abs/([0-9]{4}\.[0-9]{4,5})", link)
        if not m:
            continue
        raw = it.findtext("description") or ""
        announce = ""
        am = re.search(r"Announce Type:\s*([^\n]+)", raw)
        if am:
            announce = am.group(1).strip().lower()
        abstract = raw.split("Abstract:", 1)[1].strip() if "Abstract:" in raw else raw
        cats = [c.text.strip() for c in it.findall("category") if c.text]
        out.append({
            "id": "arxiv:" + m.group(1),
            "source": "arxiv",
            "title": re.sub(r"\s+", " ", it.findtext("title") or "").strip(),
            "url": link,
            "abstract": re.sub(r"\s+", " ", abstract)[:1200],
            "published": (it.findtext("pubDate") or "").strip(),
            "meta": {"categories": cats[:4], "announce": announce},
        })
    return out


def parse_hn_hits(payload, topic_id, topic_weight):
    out = []
    for h in payload.get("hits", []) or []:
        oid = h.get("objectID")
        title = (h.get("title") or "").strip()
        if not oid or not title:
            continue
        out.append({
            "id": "hn:" + str(oid),
            "source": "hn",
            "title": title,
            "url": h.get("url") or ("https://news.ycombinator.com/item?id=" + str(oid)),
            "abstract": "",
            "published": h.get("created_at") or "",
            "meta": {"points": int(h.get("points") or 0),
                     "comments": int(h.get("num_comments") or 0),
                     "hn_url": "https://news.ycombinator.com/item?id=" + str(oid),
                     "topic": topic_id},
            "_pre_matched": [topic_id],
        })
    return out


def parse_releases_atom(xml_bytes, repo, topic_id, weight):
    root = ET.fromstring(xml_bytes)
    out = []
    name = repo.split("/")[-1]
    for e in root.findall(ATOM + "entry"):
        link_el = e.find(ATOM + "link")
        url = link_el.get("href") if link_el is not None else ""
        title = re.sub(r"\s+", " ", e.findtext(ATOM + "title") or "").strip()
        updated = e.findtext(ATOM + "updated") or ""
        if not title or not url:
            continue
        tag = title[len(name):].strip() if title.lower().startswith(name.lower()) else title
        out.append({
            "id": "gh:%s@%s" % (repo, tag or title),
            "source": "github-release",
            "title": "%s %s" % (repo, tag or title),
            "url": url,
            "abstract": "",
            "published": updated,
            "meta": {"repo": repo, "topic": topic_id},
            "_pre_matched": [topic_id],
            "_weight": weight,
        })
    return out


def classify(item, topics):
    title = norm(item.get("title", ""))
    abstract = norm(item.get("abstract", ""))
    matched = []
    for t in topics:
        kws = t.get("keywords", [])
        th = kw_hits(title, kws)
        ah = kw_hits(abstract, kws) if abstract else []
        if th or len(set(ah)) >= 2:
            matched.append({"topic": t["id"], "weight": float(t.get("weight", 1.0)),
                            "title_hits": len(th), "abstract_hits": len(ah)})
    for tid in item.get("_pre_matched", []):
        if not any(m["topic"] == tid for m in matched):
            w = float(item.get("_weight", 1.0))
            matched.append({"topic": tid, "weight": w, "title_hits": 1, "abstract_hits": 0})
    return matched


def score_item(item, matched, now, lookback_hours):
    if not matched:
        return 0.0
    best = max(m["weight"] for m in matched)
    src = item.get("source")
    if src == "arxiv":
        th = max(m["title_hits"] for m in matched)
        ah = max(m["abstract_hits"] for m in matched)
        s = 2.0 * best + 0.35 * min(th, 4) + 0.10 * min(ah, 6)
        if (item.get("meta") or {}).get("announce") == "new":
            s += 0.3
    elif src == "hn":
        meta = item.get("meta") or {}
        s = 1.6 * best + min(meta.get("points", 0), 150) / 25.0 + min(meta.get("comments", 0), 80) / 20.0
    elif src == "github-release":
        s = 2.2 * best
    else:
        s = 1.0 * best
    ts = parse_ts(item.get("published", ""))
    if ts is not None:
        age_h = max(0.0, (now - ts).total_seconds() / 3600.0)
        s += max(0.0, 0.4 * (1.0 - age_h / max(1.0, lookback_hours * 2.0)))
    return round(s + 0.15 * (len(matched) - 1), 3)


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def build_digest(raw, topics, state, now, lookback_hours, run_meta, source_health):
    seen = dict(state.get("seen", {}))
    dedup = {}
    for it in raw:
        key = it["id"]
        if key in dedup:
            cats = dedup[key].setdefault("meta", {}).setdefault("categories", [])
            for c in (it.get("meta") or {}).get("categories", []):
                if c not in cats:
                    cats.append(c)
            continue
        dedup[key] = it
    candidates = []
    for it in dedup.values():
        matched = classify(it, topics)
        if not matched:
            continue
        s = score_item(it, matched, now, lookback_hours)
        if s <= 0:
            continue
        best = max(matched, key=lambda m: (m["weight"], m["title_hits"], m["abstract_hits"]))
        candidates.append({
            "id": it["id"],
            "source": it["source"],
            "title": it["title"],
            "url": it["url"],
            "abstract": (it.get("abstract") or "")[:400],
            "published": it.get("published", ""),
            "score": s,
            "topics": [m["topic"] for m in matched],
            "primary_topic": best["topic"],
            "new": it["id"] not in seen,
            "triage": "read" if s >= 3.6 else ("skim" if s >= 2.6 else "low"),
            "meta": {k: v for k, v in (it.get("meta") or {}).items() if k != "weight"},
        })
    candidates.sort(key=lambda c: (-c["score"], c["id"]))
    kept, per_topic = [], {}
    for c in candidates:
        pt = c["primary_topic"]
        if per_topic.get(pt, 0) >= 10:
            continue
        per_topic[pt] = per_topic.get(pt, 0) + 1
        kept.append(c)
        if len(kept) >= 30:
            break
    now_iso = iso(now)
    fresh_ids = [c["id"] for c in candidates if c["new"]]
    for cid in fresh_ids:
        seen.setdefault(cid, now_iso)
    if len(seen) > 6000:
        seen = dict(list(seen.items())[-6000:])
    history = list(state.get("history", []))[-13:]
    history.append({"date": now.strftime("%Y-%m-%d"), "generated_at": now_iso,
                    "new": len(fresh_ids), "kept": len(kept), "fetched": len(raw)})
    digest = {
        "generated_at": now_iso,
        "run": run_meta,
        "window_hours": lookback_hours,
        "counts": {"fetched": len(raw), "unique": len(dedup), "matched": len(candidates),
                   "new": len(fresh_ids), "kept": len(kept)},
        "topics": [{"id": t["id"], "label": t.get("label", t["id"])} for t in topics],
        "items": kept,
        "history": history[-14:],
        "sources": source_health,
        "errors": [s for s in source_health if not s.get("ok")],
    }
    new_state = {"version": 1, "updated_at": now_iso, "seen": seen, "history": history[-14:]}
    return digest, new_state


def render_markdown(digest):
    c = digest["counts"]
    lines = ["# Night-shift radar digest", "",
             "Generated: %s · fetched %d · matched %d · new %d · kept %d" % (
                 digest["generated_at"], c["fetched"], c["matched"], c["new"], c["kept"]), ""]
    for t in digest["topics"]:
        items = [i for i in digest["items"] if i["primary_topic"] == t["id"]][:5]
        if not items:
            continue
        lines.append("## %s" % t["label"])
        for i in items:
            tag = "NEW" if i["new"] else "seen"
            lines.append("- [%s] **%s** (score %.2f, %s) — %s" % (
                tag, i["title"], i["score"], i["source"], i["url"]))
        lines.append("")
    if digest.get("errors"):
        lines.append("## Source errors")
        for e in digest["errors"]:
            lines.append("- %s: %s" % (e.get("name"), e.get("error")))
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def fetch_all(radar_dir, lookback_hours, now):
    cfg = load_json(os.path.join(radar_dir, "topics.json"), {})
    topics = cfg.get("topics", [])
    raw, health = [], []
    for url in ARXIV_RSS:
        name = "arxiv:" + url.rsplit("/", 1)[-1]
        try:
            items = parse_arxiv_rss(http_get(url))
            raw.extend(items)
            health.append({"name": name, "ok": True, "items": len(items)})
        except Exception as exc:  # noqa: BLE001
            health.append({"name": name, "ok": False, "error": str(exc)[:200]})
    cutoff = now - dt.timedelta(hours=lookback_hours)
    for t in topics:
        q = t.get("hn_query")
        if not q:
            continue
        name = "hn:" + q
        url = "https://hn.algolia.com/api/v1/search_by_date?" + urllib.parse.urlencode(
            {"query": q, "tags": "story", "hitsPerPage": 25})
        try:
            payload = json.loads(http_get(url).decode("utf-8"))
            items, kept = parse_hn_hits(payload, t["id"], float(t.get("weight", 1.0))), []
            for it in items:
                ts = parse_ts(it.get("published", ""))
                if ts is None or ts < cutoff:
                    continue
                if it["meta"]["points"] < 3 and it["meta"]["comments"] < 3:
                    continue
                kept.append(it)
            raw.extend(kept)
            health.append({"name": name, "ok": True, "items": len(kept)})
        except Exception as exc:  # noqa: BLE001
            health.append({"name": name, "ok": False, "error": str(exc)[:200]})
    for w in cfg.get("watch_repos", []):
        repo = w["repo"] if isinstance(w, dict) else w
        topic_id = w.get("topic", "tooling") if isinstance(w, dict) else "tooling"
        name = "releases:" + repo
        try:
            items = parse_releases_atom(http_get("https://github.com/%s/releases.atom" % repo),
                                        repo, topic_id, float(cfg.get("watch_weight", 0.9)))
            raw.extend(items)
            health.append({"name": name, "ok": True, "items": len(items)})
        except Exception as exc:  # noqa: BLE001
            health.append({"name": name, "ok": False, "error": str(exc)[:200]})
    return topics, raw, health


def run(out_dir, state_path, lookback_hours, now):
    topics, raw, health = fetch_all(out_dir, lookback_hours, now)
    state = load_json(state_path, {})
    run_meta = {
        "workflow": "radar",
        "run_id": os.environ.get("RADAR_RUN_ID", "local"),
        "run_number": os.environ.get("RADAR_RUN_NUMBER", "local"),
        "sha": os.environ.get("RADAR_SHA", ""),
        "repository": os.environ.get("RADAR_REPO", "incompleteog/projectboy"),
    }
    digest, new_state = build_digest(raw, topics, state, now, lookback_hours, run_meta, health)
    write_json(os.path.join(out_dir, "latest.json"), digest)
    write_json(os.path.join(out_dir, "archive", now.strftime("%Y-%m-%d") + ".json"), digest)
    write_json(state_path, new_state)
    with open(os.path.join(out_dir, "index.md"), "w", encoding="utf-8") as f:
        f.write(render_markdown(digest))
    any_ok = any(s.get("ok") for s in health)
    return digest, any_ok


def main(argv=None):
    p = argparse.ArgumentParser(prog="radar")
    p.add_argument("--out-dir", default="radar")
    p.add_argument("--state", default=None)
    p.add_argument("--lookback-hours", type=int, default=48)
    p.add_argument("--now", default="")
    args = p.parse_args(argv)
    now = parse_ts(args.now) if args.now else utcnow()
    state_path = args.state or os.path.join(args.out_dir, "state.json")
    digest, any_ok = run(args.out_dir, state_path, args.lookback_hours, now)
    print(json.dumps({"ok": any_ok, "generated_at": digest["generated_at"],
                      "counts": digest["counts"],
                      "errors": digest["errors"]}, sort_keys=True))
    return 0 if any_ok else 1


if __name__ == "__main__":
    sys.exit(main())
