# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Where a DocDB site's things go in the repository, and what is written for them.

The tree of one site, below its *prefix* (the site's host name unless
another is given)::

    docs.dunescience.org/
      index.html                      the topics, and the documents here
      taxonomy.json                   the site's topics (and events, types) as far as seen
      selections.json                 what was asked to be ingested, and what each found
      topic/30/index.html             a topic: those below it, and its documents here
      doc/12345/document.json         the document: each version seen, as DocDB's XML gives it
      doc/12345/index.html
      doc/12345/v4/slides.pdf         the files of version 4 (annexed)
      doc/12345/v3/slides.pdf

**Versions are directories.**  DocDB numbers a document's versions, and each
version has its own set of files, which DocDB keeps: a file of version 3
stays there when version 4 is made.  So a new version adds a directory,
and nothing is replaced.  DocDB can change a version's information without
making a new one (its date changes): ``document.json`` keeps what was seen
last, and git's history keeps the rest.

**Files are annexed** and got with ``git annex get`` from the site's special
remote.  DocDB gives no checksum, so a file is either *registered* (its key
made from its URL, which names the document, version and file) or
*downloaded* once to make a key from its content (see :mod:`.ingest`).

**Records and pages are text in git.**  ``document.json`` is the record;
the HTML is made from the JSON alone and the files present, so it can be
made again at any time (``git docdb html``).  It links to what is in the
tree by relative paths and to the site for what is not.
"""

from __future__ import annotations

import html
import json
import os
import posixpath
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from . import records

DOCUMENT_JSON, TAXONOMY_JSON, SELECTIONS_JSON, INDEX = "document.json", "taxonomy.json", "selections.json", "index.html"


class TreeError(Exception):
    pass


# -- paths ---------------------------------------------------------------------


def site_prefix(url: str) -> str:
    """The default prefix of a site: its host (and port, if it has one)."""
    return urlsplit(url).netloc.replace(":", "_")


def doc_dir(docid) -> PurePosixPath:
    return PurePosixPath("doc", str(int(docid)))


def topic_dir(number) -> PurePosixPath:
    return PurePosixPath("topic", str(int(number)))


def version_dir(docid, version) -> PurePosixPath:
    return doc_dir(docid) / f"v{int(version)}"


def file_name(name: str) -> str:
    """A DocDB file name as a file name here (DocDB refuses '/' in them already)."""
    name = name.strip().replace("/", "_").replace("\0", "_")
    if name in ("", ".", ".."):
        raise TreeError(f"{name!r} cannot be a file name")
    return name


def file_path(docid, version, name: str) -> PurePosixPath:
    return version_dir(docid, version) / file_name(name)


def file_url(base: str, docid, version, name: str) -> str:
    """The URL the site gives a file of a version at (the one the special remote claims)."""
    return f"{base}/RetrieveFile?docid={int(docid)}&version={int(version)}&filename={quote(name)}"


def document_url(base: str, docid, version=None) -> str:
    return f"{base}/ShowDocument?docid={int(docid)}" + (f"&version={int(version)}" if version else "")


def topic_url(base: str, number) -> str:
    return f"{base}/ListBy?topicid={int(number)}"


def handle(project: str | None, docid, version=None) -> str:
    """DocDB's own name of a document (``DUNE-doc-12345-v4``)."""
    name = f"{project or 'DocDB'}-doc-{int(docid)}"
    return f"{name}-v{int(version)}" if version is not None else name


# -- records -------------------------------------------------------------------


def dumps(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def document_record(base: str, rev: dict, old: dict | None = None, extra: list[dict] = ()) -> dict:
    """What ``document.json`` holds after seeing ``rev`` (and ``extra``: other versions fetched now).

    Versions seen before are kept; the latest is the highest version seen.
    """
    record = {"site": base, "project": rev.get("project") or (old or {}).get("project"), "docid": rev["docid"],
              "latest": rev["version"], "history": [], "versions": dict((old or {}).get("versions") or {})}
    for r in (rev, *extra):
        keep = {k: v for k, v in r.items() if k not in ("otherversions", "project", "relevance")}
        record["versions"][str(r["version"])] = keep
    history = {h["version"]: h for h in (old or {}).get("history") or ()}
    for h in rev.get("otherversions") or ():
        history[h["version"]] = {"version": h["version"], "modified": h.get("modified", "")}
    for v in record["versions"].values():
        history[v["version"]] = {"version": v["version"], "modified": v.get("modified", "")}
    record["history"] = [history[k] for k in sorted(history)]
    record["latest"] = max(int(k) for k in record["versions"])
    record["versions"] = {k: record["versions"][k] for k in sorted(record["versions"], key=int, reverse=True)}
    if not record["project"]:
        del record["project"]
    return record


def latest(record: dict) -> dict:
    return record["versions"][str(record["latest"])]


def taxonomy_record(base: str, old: dict | None, topics: dict[str, dict] | None, docs: list[dict]) -> dict:
    """What ``taxonomy.json`` holds: topics (from the site's list, else from documents), events and
    document types, as far as seen."""
    old = old or {}
    out = {"site": base, "topics": dict(old.get("topics") or {}), "events": dict(old.get("events") or {}),
           "doctypes": dict(old.get("doctypes") or {})}
    if topics:
        for k, t in topics.items():
            out["topics"][k] = {**out["topics"].get(k, {}), **t}
    for rev in docs:
        for t in rev.get("topics") or ():
            have = out["topics"].setdefault(str(t["id"]), {"id": t["id"], "name": t.get("name", "")})
            if t.get("description"):
                have["description"] = t["description"]
            if t.get("parentid") is not None and "parentid" not in have:
                have["parentid"] = t["parentid"]
        for e in rev.get("events") or ():
            out["events"][str(e["id"])] = e
        if rev.get("doctype"):
            out["doctypes"][str(rev["doctype"]["id"])] = rev["doctype"]
    for k in out:
        if isinstance(out[k], dict):
            out[k] = {i: out[k][i] for i in sorted(out[k], key=lambda x: int(x) if str(x).isdigit() else 0)}
    return out


# -- HTML ----------------------------------------------------------------------

STYLE = """
:root { color-scheme: light dark; --fg: #222; --bg: #fff; --dim: #666; --line: #ddd; --link: #0645ad; }
@media (prefers-color-scheme: dark) { :root { --fg: #ddd; --bg: #161616; --dim: #999; --line: #333; --link: #8ab4f8; } }
body { font-family: system-ui, sans-serif; max-width: 60rem; margin: 2rem auto; padding: 0 1rem;
       line-height: 1.45; color: var(--fg); background: var(--bg); }
a { color: var(--link); }
nav, .meta { color: var(--dim); font-size: 0.92em; }
h1 { margin-bottom: 0.2rem; }
ul.files { list-style: none; padding-left: 0.5rem; }
ul.files li::before { content: "📄 "; }
.remote { color: var(--dim); font-size: 0.85em; }
.when { color: var(--dim); font-variant-numeric: tabular-nums; white-space: nowrap; }
.abstract { margin: 0.6rem 0; white-space: pre-wrap; }
table { border-collapse: collapse; } td { padding: 0.15rem 0.6rem 0.15rem 0; vertical-align: top; }
tr + tr td { border-top: 1px solid var(--line); }
"""


class Linker:
    """Makes the links of one page: to what is in the tree by a relative path, else to the site."""

    def __init__(self, base: str, page: PurePosixPath, have: Callable[[PurePosixPath], bool]) -> None:
        self.base = base
        self.page = page
        self.have = have

    def rel(self, target: PurePosixPath) -> str:
        return posixpath.relpath(str(target), str(self.page.parent))

    def doc(self, docid, version=None) -> tuple[str, bool]:
        page = doc_dir(docid) / INDEX
        if self.have(page):
            return self.rel(page) + (f"#v{int(version)}" if version else ""), True
        return document_url(self.base, docid, version), False

    def topic(self, number) -> tuple[str, bool]:
        page = topic_dir(number) / INDEX
        if self.have(page):
            return self.rel(page), True
        return topic_url(self.base, number), False

    def file(self, docid, version, name) -> tuple[str, bool]:
        path = file_path(docid, version, name)
        if self.have(path):
            return quote(self.rel(path)), True
        return file_url(self.base, docid, version, name), False


def _a(href: str, text: str, here: bool = True) -> str:
    remote = "" if here else " <span class=\"remote\">(on the site)</span>"
    return f"<a href=\"{html.escape(href)}\">{html.escape(text)}</a>{remote}"


def _page(title: str, nav: str, body: str) -> str:
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{html.escape(title)}</title>\n<style>{STYLE}</style>\n</head>\n<body>\n"
        f"<nav>{nav}</nav>\n{body}\n</body>\n</html>\n"
    )


def _people(people) -> str:
    return ", ".join(html.escape(p.get("fullname") or "") for p in people or () if p.get("fullname"))


def _site_nav(link: Linker) -> str:
    index = PurePosixPath(INDEX)
    return _a(link.rel(index), link.base) if link.have(index) else html.escape(link.base)


def _crumbs(link: Linker, topics: dict, number) -> str:
    return " › ".join(_a(*link.topic(t["id"])[:1], t["name"] or str(t["id"]))
                      for t in records.topic_path(topics, number))


def _files(link: Linker, rev: dict) -> str:
    items = []
    for f in sorted(rev.get("files") or (), key=lambda f: (not f.get("main"), f.get("name", ""))):
        href, here = link.file(rev["docid"], rev["version"], f["name"])
        what = f" — {html.escape(f['description'])}" if f.get("description") else ""
        main = " <span class=\"meta\">(main)</span>" if f.get("main") else ""
        items.append(f"<li>{_a(href, f['name'], here)}{main}{what}</li>")
    return f"<ul class=\"files\">{''.join(items)}</ul>" if items else "<p class=\"meta\">No files.</p>"


def document_html(record: dict, link: Linker, topics: dict) -> str:
    rev = latest(record)
    docid, project = record["docid"], record.get("project")
    name = handle(project, docid, rev["version"])
    crumbs = [_crumbs(link, topics, t["id"]) for t in rev.get("topics") or ()]
    nav = _site_nav(link)
    title = rev.get("title") or name
    body = [f"<h1>{html.escape(title)}</h1>"]
    meta = [html.escape(name), html.escape((rev.get("modified") or "")[:10]),
            html.escape((rev.get("doctype") or {}).get("name", ""))]
    body.append(f"<p class=\"meta\">{' · '.join(m for m in meta if m)}</p>")
    if rev.get("authors"):
        body.append(f"<p>{_people(rev['authors'])}</p>")
    origin = document_url(link.base, docid)
    body.append(f"<p class=\"meta\">On the site: {_a(origin, origin)} · record: "
                f"<a href=\"{DOCUMENT_JSON}\">{DOCUMENT_JSON}</a></p>")
    if rev.get("abstract"):
        body.append(f"<div class=\"abstract\">{html.escape(rev['abstract'])}</div>")
    rows = []
    if crumbs:
        rows.append(("Topics", "<br>".join(crumbs)))
    if rev.get("events"):
        rows.append(("Events", "<br>".join(
            (_a(e["href"], e.get("name") or e.get("fullname") or str(e["id"])) if e.get("href")
             else html.escape(e.get("name") or str(e["id"]))) + f" <span class=\"when\">{html.escape(e.get('start', '')[:10])}</span>"
            for e in rev["events"])))
    if rev.get("keywords"):
        rows.append(("Keywords", html.escape(", ".join(rev["keywords"]))))
    if rev.get("submitter"):
        rows.append(("Submitted by", html.escape(rev["submitter"].get("fullname", ""))))
    if rev.get("viewgroups"):
        rows.append(("Viewable by", html.escape(", ".join(g["name"] for g in rev["viewgroups"]))))
    for tag, label in (("xrefto", "Refers to"), ("xrefby", "Referred to by")):
        refs = []
        for x in rev.get(tag) or ():
            if x.get("shortproject") and project and x["shortproject"] != project:
                refs.append(html.escape(handle(x["shortproject"], x["docid"], x.get("version"))))
            else:
                refs.append(_a(*link.doc(x["docid"], x.get("version"))[:1],
                               handle(project, x["docid"], x.get("version"))))
        if refs:
            rows.append((label, ", ".join(refs)))
    if rev.get("references"):
        rows.append(("Published", "<br>".join(
            _a(r["href"], r.get("citation") or r["href"]) if r.get("href") else html.escape(r.get("citation", ""))
            for r in rev["references"])))
    if rev.get("publicationinfo"):
        rows.append(("Publication", html.escape(rev["publicationinfo"])))
    if rev.get("note"):
        rows.append(("Note", f"<span class=\"abstract\">{html.escape(rev['note'])}</span>"))
    if rows:
        body.append("<table>" + "".join(f"<tr><td class=\"meta\">{k}</td><td>{v}</td></tr>" for k, v in rows)
                    + "</table>")
    body.append(f"<h2 id=\"v{rev['version']}\">Files of version {rev['version']}</h2>")
    body.append(_files(link, rev))
    older = [h for h in reversed(record.get("history") or []) if h["version"] != rev["version"]]
    if older:
        body.append("<h2>Other versions</h2><table>")
        for h in older:
            seen = record["versions"].get(str(h["version"]))
            files = _files(link, seen) if seen else _a(document_url(link.base, docid, h["version"]), "on the site", True)
            body.append(f"<tr id=\"v{h['version']}\"><td>v{h['version']}</td>"
                        f"<td class=\"when\">{html.escape((h.get('modified') or '')[:10])}</td>"
                        f"<td>{html.escape((seen or {}).get('title', '')) if seen and seen.get('title') != title else ''}"
                        f"{files}</td></tr>")
        body.append("</table>")
    return _page(f"{name}: {title}", nav, "\n".join(body))


def _doc_rows(link: Linker, docs: list[dict]) -> str:
    rows = []
    for rec in sorted(docs, key=lambda r: latest(r).get("modified", ""), reverse=True):
        rev = latest(rec)
        href, here = link.doc(rec["docid"])
        rows.append(f"<tr><td class=\"when\">{html.escape(rev.get('modified', '')[:10])}</td>"
                    f"<td>{_a(href, rev.get('title') or str(rec['docid']), here)}"
                    f" <span class=\"meta\">{html.escape(handle(rec.get('project'), rec['docid'], rev['version']))}"
                    f"{(' · ' + _people(rev.get('authors')[:3])) if rev.get('authors') else ''}</span></td></tr>")
    return "<table>" + "".join(rows) + "</table>"


def topic_html(base: str, number, topics: dict, docs: list[dict], counts: dict[int, int], link: Linker) -> str:
    t = topics.get(str(number), {"id": number, "name": f"topic {number}"})
    path = records.topic_path(topics, number)
    nav = _site_nav(link) + " · " + " › ".join(_a(*link.topic(p["id"])[:1], p["name"] or str(p["id"]))
                                               for p in path[:-1])
    body = [f"<h1>{html.escape(t.get('name') or str(number))}</h1>"]
    if t.get("description"):
        body.append(f"<p>{html.escape(t['description'])}</p>")
    origin = topic_url(base, number)
    body.append(f"<p class=\"meta\">On the site: {_a(origin, origin)}</p>")
    subs = sorted((s for s in topics.values() if s.get("parentid") == t["id"]), key=lambda s: s.get("name", ""))
    if subs:
        items = []
        for s in subs:
            href, here = link.topic(s["id"])
            count = f" ({counts[s['id']]})" if counts.get(s["id"]) else ""
            items.append(f"<li>{_a(href, s.get('name') or str(s['id']), here)}{count}</li>")
        body.append("<h2>Below it</h2><ul>" + "".join(items) + "</ul>")
    mine = [d for d in docs if any(x["id"] == t["id"] for x in latest(d).get("topics") or ())]
    if mine:
        body.append(f"<h2>Documents here ({len(mine)})</h2>" + _doc_rows(link, mine))
    return _page(t.get("name") or f"topic {number}", nav, "\n".join(body))


def site_html(base: str, topics: dict, docs: list[dict], counts: dict[int, int], link: Linker) -> str:
    body = [f"<h1>{html.escape(base)}</h1>"]
    children: dict = {}
    for t in topics.values():
        children.setdefault(t.get("parentid"), []).append(t)

    def tree(parent) -> str:
        items = []
        for t in sorted(children.get(parent, ()), key=lambda t: t.get("name", "")):
            if not counts.get(t["id"]):
                continue
            href, here = link.topic(t["id"])
            items.append(f"<li>{_a(href, t.get('name') or str(t['id']), here)} ({counts[t['id']]}){tree(t['id'])}</li>")
        return f"<ul>{''.join(items)}</ul>" if items else ""

    roots = [t for t in topics.values() if t.get("parentid") is None or str(t["parentid"]) not in topics]
    for t in roots:
        children.setdefault(None, [])
        if t not in children[None]:
            children[None].append(t)
    if counts:
        body.append("<h2>Topics</h2>" + tree(None))
    if docs:
        body.append(f"<h2>Documents ({len(docs)})</h2>" + _doc_rows(link, docs))
    return _page(base, f"<a href=\"{html.escape(base)}/DocumentDatabase\">{html.escape(base)}</a>", "\n".join(body))


# -- the pages of a whole tree ---------------------------------------------------


def read_json(path: Path) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def load(root: Path) -> tuple[dict, list[dict]]:
    """The taxonomy and every document record of the site's tree at ``root``."""
    taxonomy = read_json(root / TAXONOMY_JSON) or {}
    docs = []
    for file in sorted((root / "doc").glob(f"*/{DOCUMENT_JSON}")) if (root / "doc").is_dir() else ():
        record = read_json(file)
        if record is None:
            raise TreeError(f"{file}: not readable JSON")
        docs.append(record)
    return taxonomy, docs


def render(root: Path, base: str, extra: set[PurePosixPath] = frozenset(),
           taxonomy: dict | None = None, docs: list[dict] | None = None) -> dict[PurePosixPath, str]:
    """Every ``index.html`` of the site's tree at ``root``, made from its JSON.

    ``extra`` are paths that will be in the tree though they are not yet (files about to be added).
    """
    if taxonomy is None or docs is None:
        taxonomy, docs = load(root)
    topics = taxonomy.get("topics") or {}
    # each document counts in its topics and every topic above them
    counts: dict[int, int] = {}
    for d in docs:
        seen: set[int] = set()
        for t in latest(d).get("topics") or ():
            seen.update(p["id"] for p in records.topic_path(topics, t["id"]) or [{"id": t["id"]}])
        for n in seen:
            counts[n] = counts.get(n, 0) + 1
    pages: set[PurePosixPath] = {PurePosixPath(INDEX)}
    pages |= {doc_dir(d["docid"]) / INDEX for d in docs}
    pages |= {topic_dir(n) / INDEX for n in counts}

    def have(path: PurePosixPath) -> bool:
        return path in pages or path in extra or os.path.lexists(root / path)

    out: dict[PurePosixPath, str] = {}
    for d in docs:
        page = doc_dir(d["docid"]) / INDEX
        out[page] = document_html(d, Linker(base, page, have), topics)
    by_topic: dict[int, list[dict]] = {}
    for d in docs:
        for t in latest(d).get("topics") or ():
            by_topic.setdefault(t["id"], []).append(d)
    for n in counts:
        page = topic_dir(n) / INDEX
        out[page] = topic_html(base, n, topics, by_topic.get(n, []), counts, Linker(base, page, have))
    out[PurePosixPath(INDEX)] = site_html(base, topics, docs, counts, Linker(base, PurePosixPath(INDEX), have))
    return out
