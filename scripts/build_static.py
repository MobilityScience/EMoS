#!/usr/bin/env python3
"""
European Mobility Society (EMoS) — Static HTML Fallback Generator
-----------------------------------------------------------------
Pure Python standard library — zero external dependencies.

The site renders members, publications, symposia and KPI counters in the
browser with JavaScript. Search engines and LLM crawlers that do not run
JavaScript would otherwise see an empty member directory and "0" counters.
This script writes the same content as plain HTML into the pages, between
`<!-- static:begin NAME -->` and `<!-- static:end NAME -->` markers. When
JavaScript runs, the page scripts replace that markup with the interactive
version, so visitors see no difference.

Sources: assets/js/data.js, publications.json, symposia.json.
Run it after editing any of them (GitHub Actions also runs it):

  python3 scripts/build_static.py          # rewrite the pages
  python3 scripts/build_static.py --check  # exit 1 if the pages are stale

Copyright (c) 2026 European Mobility Society (EMoS)
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SITE_URL = "https://mobilityscience.github.io/EMoS"


# ---------------------------------------------------------------------------
# Reading assets/js/data.js (a plain JavaScript object literal)
# ---------------------------------------------------------------------------

def js_literal_to_json(src: str) -> str:
    """Convert a JavaScript object literal (comments, single quotes, bare keys, trailing commas) to JSON text."""
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c in "'\"":
            quote, i, buf = c, i + 1, []
            while src[i] != quote:
                if src[i] == "\\":
                    nxt = src[i + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt) if nxt in "ntr'\"\\" else "\\" + nxt)
                    i += 2
                    continue
                buf.append(src[i])
                i += 1
            out.append(json.dumps("".join(buf), ensure_ascii=False))
            i += 1
        elif src.startswith("//", i):
            i = src.index("\n", i)
        elif src.startswith("/*", i):
            i = src.index("*/", i) + 2
        elif c.isalpha() or c in "_$":
            m = re.match(r"[A-Za-z_$][\w$]*", src[i:])
            word = m.group(0)
            rest = src[i + len(word):].lstrip()
            out.append(json.dumps(word) if rest.startswith(":") and word not in ("true", "false", "null") else word)
            i += len(word)
        else:
            out.append(c)
            i += 1
    text = "".join(out)
    return re.sub(r",(\s*[}\]])", r"\1", text)


def load_site_data() -> dict:
    """Parse `window.EMOS_DATA = {...};` from assets/js/data.js into a Python dict."""
    src = (ROOT / "assets/js/data.js").read_text(encoding="utf-8")
    start = src.index("window.EMOS_DATA")
    body = src[src.index("{", start):src.rindex("}") + 1]
    try:
        return json.loads(js_literal_to_json(body))
    except (json.JSONDecodeError, ValueError) as err:
        sys.exit(f"build_static.py: could not parse assets/js/data.js ({err}). "
                 "Keep it a plain object literal (no functions or computed values).")


# ---------------------------------------------------------------------------
# Same derivations as assets/js/shared.js (so static numbers match the live page)
# ---------------------------------------------------------------------------

def slug(s: str) -> str:
    """Mirror shared.js slug(): strip accents, lowercase, collapse non-alphanumerics to '-'."""
    s = unicodedata.normalize("NFD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-")


def surname(name: str) -> str:
    """Mirror shared.js surname(): every token after the first given name."""
    parts = name.split()
    return " ".join(parts[1:]) or name


def sort_key(s: str) -> str:
    """Accent- and case-insensitive key approximating JavaScript localeCompare ordering."""
    s = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in s if not unicodedata.combining(ch)).casefold()


def build_context(data: dict, pubs_raw: dict) -> dict:
    """Recompute members, per-paper member matches and collaboration edges exactly as loadData() does."""
    institutions = data["INSTITUTIONS"]
    members = [{**m, "id": m.get("id") or slug(m["name"])} for m in data["MEMBERS"]]
    inst_by_id = {i["id"]: i for i in institutions}
    member_by_id = {m["id"]: m for m in members}
    name_key = lambda s: slug(s).replace("-", "")
    member_by_name = {}
    for m in members:
        for nm in [m["name"], *(m.get("aliases") or [])]:
            member_by_name[name_key(nm)] = m["id"]
    member_of_author = lambda a: member_by_name.get(name_key(a))

    pubs = [p for p in (pubs_raw.get("publications") or []) if p and p.get("title") and isinstance(p.get("authors"), list)]
    for p in pubs:
        explicit = [x if x in member_by_id else member_of_author(x) for x in (p.get("members") or [])]
        merged = [mid for mid in map(member_of_author, p["authors"]) if mid] + [x for x in explicit if x]
        p["members"] = list(dict.fromkeys(merged))

    edges = set()
    for p in pubs:
        ms = p["members"]
        for a_i in range(len(ms)):
            for b_i in range(a_i + 1, len(ms)):
                for a in member_by_id[ms[a_i]]["institutions"]:
                    for b in member_by_id[ms[b_i]]["institutions"]:
                        if a != b:
                            edges.add(tuple(sorted((a, b))))
    for c in data.get("EXTRA_CONNECTIONS") or []:
        if c["from"] != c["to"] and c.get("works"):
            edges.add(tuple(sorted((c["from"], c["to"]))))

    years = [p["year"] for p in pubs if p.get("year")]
    return {
        "institutions": institutions, "members": members, "inst_by_id": inst_by_id,
        "member_by_id": member_by_id, "member_of_author": member_of_author, "pubs": pubs,
        "connections": len(edges), "since": min(years) if years else 2021,
        "updated": pubs_raw.get("updated"), "topic_styles": data.get("TOPIC_STYLES") or {},
    }


def pubs_of(ctx: dict, mid: str) -> list:
    """All publications of member `mid`, newest first then by title (shared.js pubsOf)."""
    return sorted((p for p in ctx["pubs"] if mid in p["members"]), key=lambda p: (-(p.get("year") or 0), sort_key(p["title"])))


# ---------------------------------------------------------------------------
# HTML fragments (same markup as the page scripts, minus interactivity)
# ---------------------------------------------------------------------------

esc = lambda s: html.escape(str(s if s is not None else ""), quote=True)


def avatar_html(m: dict, size_class: str, shape_class: str = "rounded-2xl") -> str:
    """Member portrait, as shared.js avatarHtml()."""
    initials = "".join(w[0] for w in m["name"].split()[:2]).upper()
    if not m.get("photo"):
        return (f'<span class="avatar-fallback {size_class} {shape_class} shrink-0 bg-gradient-to-br from-brand-50 to-teal-50 '
                f'text-brand-700 ring-1 ring-brand-100 flex items-center justify-center font-semibold">{esc(initials)}</span>')
    return (f'<span class="relative {size_class} shrink-0 inline-flex items-center justify-center">'
            f'<img src="{esc(m["photo"])}" alt="{esc(m["name"])}" loading="lazy" class="h-full w-full {shape_class} object-cover '
            f'object-[center_20%] ring-2 ring-white shadow-sm" /></span>')


def inst_logo_html(i: dict, box_class: str) -> str:
    """Institution logo frame, as shared.js instLogoHtml()."""
    if not i.get("logo"):
        return f'<span class="{box_class} inst-logo-frame text-xs font-bold text-brand-700 bg-brand-50">{esc(i["short"])}</span>'
    return f'<span class="{box_class} inst-logo-frame" title="{esc(i["name"])}"><img src="{esc(i["logo"])}" alt="{esc(i["name"])} logo" loading="lazy" /></span>'


def authors_html(ctx: dict, p: dict, max_shown: int = 12) -> str:
    """Author list with EMoS members linked, collapsing long lists like shared.js authorsHtml()."""
    shown = [(i, a, ctx["member_of_author"](a)) for i, a in enumerate(p["authors"])]
    items = shown
    if len(shown) > max_shown:
        keep = {0, 1, 2, len(shown) - 1, *(i for i, _, m in shown if m)}
        items, gap = [], False
        for x in shown:
            if x[0] in keep:
                items.append(x)
                gap = False
            elif not gap:
                items.append(None)
                gap = True
    parts = []
    for x in items:
        if x is None:
            parts.append("…")
        elif x[2]:
            parts.append(f'<a href="members.html?member={esc(x[2])}" class="font-semibold text-ink-900 hover:text-brand-600 hover:underline">{esc(x[1])}</a>')
        else:
            parts.append(esc(x[1]))
    return ", ".join(parts)


def pub_html(ctx: dict, p: dict) -> str:
    """Bibliographic entry, as shared.js pubHtml() (topic pills rendered as plain labels)."""
    title = (f'<a href="{esc(p["url"])}" target="_blank" rel="noopener" class="hover:text-brand-600">{esc(p["title"])}</a>'
             if p.get("url") else esc(p["title"]))
    cites = p.get("cites") or 0
    meta = f'<em>{esc(p.get("venue"))}</em>' + (f' · {esc(p["year"])}' if p.get("year") else "") + (f' · {cites} cite{"" if cites == 1 else "s"}' if cites else "")
    pills = ""
    if p.get("topics"):
        tags = []
        for t in p["topics"]:
            st = ctx["topic_styles"].get(t, {"pill": "bg-slate-100 text-ink-700 ring-slate-300", "dot": "bg-slate-400"})
            tags.append(f'<span class="inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 text-[11px] font-medium ring-1 {st["pill"]}">'
                        f'<span class="h-1.5 w-1.5 rounded-full {st["dot"]}"></span>{esc(t)}</span>')
        pills = f'<div class="mt-2 flex flex-wrap gap-1.5">{"".join(tags)}</div>'
    return (f'<div><p class="font-semibold leading-snug text-ink-900">{title}</p>'
            f'<p class="mt-1 text-sm text-ink-700">{authors_html(ctx, p)}</p>'
            f'<p class="mt-0.5 text-sm text-ink-500">{meta}</p>{pills}</div>')


def members_grid(ctx: dict) -> str:
    """Closed member cards for members.html#members-grid (name, affiliation, full bio, paper count)."""
    cards = []
    for m in sorted(ctx["members"], key=lambda m: sort_key(surname(m["name"]))):
        insts = [ctx["inst_by_id"][i] for i in m["institutions"]]
        total = len(pubs_of(ctx, m["id"]))
        logos = "".join(inst_logo_html(i, "h-10 w-20 !p-1.5 !rounded-lg !border-slate-200/80") for i in insts)
        count = (f'<a href="publications.html?member={esc(m["id"])}" class="shrink-0 rounded-full bg-brand-50 px-2.5 py-1 text-[11px] '
                 f'font-semibold text-brand-700 tabular-nums">{total} paper{"" if total == 1 else "s"} ({ctx["since"]}+)</a>') if total else ""
        bio = f'<p class="mt-2 text-xs text-ink-600 leading-relaxed line-clamp-2">{esc(m["bio"])}</p>' if m.get("bio") else ""
        cards.append(
            f'<article id="member-{esc(m["id"])}" class="border-slate-200 card-lift rounded-2xl border bg-white shadow-sm scroll-mt-24 overflow-clip">'
            f'<div class="w-full p-5 text-left"><div class="flex items-start gap-4">{avatar_html(m, "h-24 w-24 text-xl")}'
            f'<div class="min-w-0 flex-1"><h2 class="font-display text-xl font-bold leading-tight text-ink-900">'
            f'<a href="members.html?member={esc(m["id"])}">{esc(m["name"])}</a></h2>'
            f'<p class="mt-1 text-sm font-medium text-brand-700 leading-snug">{" · ".join(esc(i["name"]) for i in insts)}</p>'
            f'<p class="mt-0.5 text-xs text-ink-500">{esc(insts[0]["city"])}, {esc(insts[0]["country"])}</p>{bio}</div></div>'
            f'<div class="mt-3.5 pt-3 border-t border-slate-100 flex items-center justify-between gap-3">'
            f'<div class="flex flex-wrap items-center gap-2 min-w-0">{logos}</div>{count}</div></div></article>')
    return "\n".join(cards)


def legend_grid(ctx: dict) -> str:
    """Institution cards for index.html#legend (same order and counts as home.js)."""
    cards = []
    for i in sorted(ctx["institutions"], key=lambda i: (sort_key(i["country"]), sort_key(i["name"]))):
        people = sum(1 for m in ctx["members"] if i["id"] in m["institutions"])
        n_pubs = sum(1 for p in ctx["pubs"] if any(i["id"] in ctx["member_by_id"][mid]["institutions"] for mid in p["members"]))
        cards.append(
            f'<article class="card-lift rounded-2xl border border-slate-200 bg-white p-4 shadow-sm flex flex-col justify-between gap-3">'
            f'<div class="text-left space-y-3"><div class="inst-logo-frame h-20 w-full !p-3 !bg-slate-50/40">'
            f'<img src="{esc(i["logo"])}" alt="{esc(i["name"])} logo" loading="lazy" /></div><div>'
            f'<div class="flex items-center justify-between gap-2"><span class="text-[11px] font-bold uppercase tracking-wider text-teal-700 '
            f'bg-teal-50 px-2 py-0.5 rounded-md ring-1 ring-teal-500/20">{esc(i["short"])}</span>'
            f'<span class="text-xs text-ink-500">{people} member{"" if people == 1 else "s"}</span></div>'
            f'<h4 class="mt-2 font-semibold text-ink-900 leading-snug">{esc(i["name"])}</h4>'
            f'<p class="mt-0.5 text-xs text-ink-500">{esc(i["city"])}, {esc(i["country"])}</p></div></div>'
            f'<footer class="pt-2.5 border-t border-slate-100 flex items-center justify-between text-xs">'
            f'<a href="index.html?inst={esc(i["id"])}#network" class="font-medium text-brand-600">Focus on map</a>'
            f'<a href="publications.html?inst={esc(i["id"])}&amp;group=institution" class="font-semibold text-teal-700">'
            f'{n_pubs} paper{"" if n_pubs == 1 else "s"} ({ctx["since"]}+) →</a></footer></article>')
    return "\n".join(cards)


def publications_list(ctx: dict) -> str:
    """All publications grouped by year for publications.html#pub-list."""
    by_year: dict = {}
    for p in sorted(ctx["pubs"], key=lambda p: (-(p.get("year") or 0), sort_key(p["title"]))):
        by_year.setdefault(p.get("year") or "Unknown", []).append(p)
    sections = []
    for year, items in by_year.items():
        lis = "".join(f'<li class="py-4">{pub_html(ctx, p)}</li>' for p in items)
        sections.append(
            f'<section><h2 class="sticky top-[4.25rem] z-10 -mx-2 bg-[#fbfcfe]/95 backdrop-blur px-2 py-2.5 font-display text-2xl font-bold '
            f'border-b border-slate-200">{esc(year)}</h2><ol class="mt-2 divide-y divide-slate-200 border-b border-slate-200">{lis}</ol></section>')
    return "\n".join(sections)


def symposia_cards(symposia: dict, status: str) -> str:
    """Plain symposium entries (edition, dates, place, summary, archive link) for symposia.html."""
    items = sorted((s for s in symposia.get("symposia", []) if (s.get("status") == "upcoming") == (status == "upcoming")),
                   key=lambda s: -(s.get("year") or 0))
    out = []
    for s in items:
        m = re.search(r"symposia/([^/]+)/", s.get("archiveUrl") or "")
        href = f"symposium-archive.html?edition={m.group(1)}" if m else (s.get("archiveUrl") or "")
        title = f'<a href="{esc(href)}" class="hover:text-brand-600">{esc(s["edition"])}</a>' if href else esc(s["edition"])
        venue = f'<p class="mt-2 text-xs text-ink-500">Venue: {esc(s["venue"])}</p>' if s.get("venue") else ""
        out.append(
            f'<article class="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">'
            f'<p class="text-xs font-semibold uppercase tracking-wider text-teal-700">{esc(s.get("dates"))} · {esc(s.get("city"))}, {esc(s.get("country"))}</p>'
            f'<h3 class="mt-1 font-display text-xl font-bold text-ink-900">{title}</h3>'
            f'<p class="mt-2.5 text-sm text-ink-700 leading-relaxed">{esc(s.get("summary"))}</p>{venue}</article>')
    return "\n".join(out)


def members_jsonld(ctx: dict) -> str:
    """Schema.org ItemList of members (Person + affiliation) for search engines and LLM crawlers."""
    people = []
    for pos, m in enumerate(sorted(ctx["members"], key=lambda m: sort_key(surname(m["name"]))), start=1):
        person = {
            "@type": "Person",
            "name": m["name"],
            "url": f"{SITE_URL}/members.html?member={m['id']}",
            "affiliation": [{"@type": "Organization", "name": ctx["inst_by_id"][i]["name"],
                             "address": f'{ctx["inst_by_id"][i]["city"]}, {ctx["inst_by_id"][i]["country"]}'} for i in m["institutions"]],
            "memberOf": {"@id": f"{SITE_URL}/#organization"},
        }
        if m.get("photo"):
            person["image"] = f"{SITE_URL}/{m['photo']}"
        if m.get("bio"):
            person["description"] = m["bio"]
        people.append({"@type": "ListItem", "position": pos, "item": person})
    doc = {"@context": "https://schema.org", "@type": "ItemList",
           "name": "Members of the European Mobility Society", "numberOfItems": len(people), "itemListElement": people}
    return json.dumps(doc, ensure_ascii=False, indent=2).replace("</", "<\\/")


# ---------------------------------------------------------------------------
# Writing into the pages
# ---------------------------------------------------------------------------

def fill_block(text: str, name: str, content: str, page: str) -> str:
    """Replace the markup between `<!-- static:begin name -->` and `<!-- static:end name -->`."""
    pat = re.compile(rf"(<!-- static:begin {re.escape(name)} -->)(.*?)(<!-- static:end {re.escape(name)} -->)", re.S)
    if not pat.search(text):
        sys.exit(f"build_static.py: marker '{name}' not found in {page}")
    return pat.sub(lambda m: f"{m.group(1)}\n{content}\n{m.group(3)}", text, count=1)


def fill_text(text: str, element_id: str, value: str, page: str) -> str:
    """Set the plain-text content of the element with id `element_id` (no nested tags)."""
    pat = re.compile(rf'(<[a-z0-9]+ [^>]*id="{re.escape(element_id)}"[^>]*>)[^<]*(</)')
    if not pat.search(text):
        sys.exit(f"build_static.py: element #{element_id} not found in {page}")
    return pat.sub(lambda m: f"{m.group(1)}{esc(value)}{m.group(2)}", text, count=1)


def render_pages(ctx: dict, symposia: dict) -> dict:
    """Return {page: new_html} for every page that carries static fallbacks."""
    pages = {}
    since, n_pubs, n_members = ctx["since"], len(ctx["pubs"]), len(ctx["members"])

    t = (ROOT / "index.html").read_text(encoding="utf-8")
    for el, val in (("stat-members", n_members), ("stat-inst", len(ctx["institutions"])),
                    ("stat-links", ctx["connections"]), ("stat-pubs", n_pubs),
                    ("stat-pubs-label", f"Papers ({since}+)"), ("hero-since-year", since)):
        t = fill_text(t, el, str(val), "index.html")
    pages["index.html"] = fill_block(t, "legend", legend_grid(ctx), "index.html")

    t = (ROOT / "members.html").read_text(encoding="utf-8")
    t = fill_text(t, "member-count", f"{n_members} of {n_members} members", "members.html")
    t = fill_block(t, "members", members_grid(ctx), "members.html")
    pages["members.html"] = fill_block(t, "members-jsonld", f'<script type="application/ld+json">\n{members_jsonld(ctx)}\n</script>', "members.html")

    t = (ROOT / "publications.html").read_text(encoding="utf-8")
    count = f"{n_pubs} publication{'' if n_pubs == 1 else 's'}" + (f" · list updated {ctx['updated']}" if ctx["updated"] else "")
    t = fill_text(t, "pub-count", count, "publications.html")
    pages["publications.html"] = fill_block(t, "publications", publications_list(ctx), "publications.html")

    t = (ROOT / "symposia.html").read_text(encoding="utf-8")
    t = fill_block(t, "symposia-upcoming", symposia_cards(symposia, "upcoming"), "symposia.html")
    pages["symposia.html"] = fill_block(t, "symposia-past", symposia_cards(symposia, "past"), "symposia.html")
    return pages


def main() -> int:
    """CLI entrypoint: regenerate static fallbacks, or with --check report whether they are stale."""
    ap = argparse.ArgumentParser(description="Write static HTML fallbacks of the JS-rendered content into the site pages.")
    ap.add_argument("--check", action="store_true", help="Do not write; exit 1 if any page is out of date")
    args = ap.parse_args()

    data = load_site_data()
    pubs_raw = json.loads((ROOT / "publications.json").read_text(encoding="utf-8"))
    symposia = json.loads((ROOT / "symposia.json").read_text(encoding="utf-8"))
    ctx = build_context(data, pubs_raw)
    pages = render_pages(ctx, symposia)

    stale = [p for p, t in pages.items() if (ROOT / p).read_text(encoding="utf-8") != t]
    if args.check:
        if stale:
            print("Static fallbacks are out of date in: " + ", ".join(stale) + ". Run: python3 scripts/build_static.py")
            return 1
        print("Static fallbacks are up to date.")
        return 0
    for p in stale:
        (ROOT / p).write_text(pages[p], encoding="utf-8")
    print(f"Members {len(ctx['members'])} · Institutions {len(ctx['institutions'])} · "
          f"Collaborations {ctx['connections']} · Papers {len(ctx['pubs'])} ({ctx['since']}+)")
    print("Updated: " + (", ".join(stale) if stale else "nothing (already up to date)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
