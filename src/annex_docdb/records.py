# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""What DocDB says, as JSON: its XML of documents, and its list of topics.

DocDB's XML (``outformat=xml``; ``XMLOutput.pm`` in DocDB) is::

    <docdb version="8.8.9" href="..." project="DUNE" shortproject="DUNE">
      <document id="12345" href="...ShowDocument?docid=12345">
        <docrevision docid="12345" version="4" modified="2024-03-01 12:00:00" href="...">
          <title>...</title>
          <doctype id="2"><name>Talks</name><description>...</description></doctype>
          <viewgroup id="5"><name>dune</name><description>...</description></viewgroup>
          <modifygroup id="5">...</modifygroup>
          <submitter id="77"><firstname/><lastname/><fullname/></submitter>
          <author id="77">...</author>                       (in order)
          <topic id="30" parentid="3"><name/><description/></topic>
          <event id="9" eventgroupid="2" start="..." end="..." href="..."><name/><fullname/>...</event>
          <abstract>...</abstract>
          <keyword>...</keyword>
          <note>...</note>
          <file id="1" href="...RetrieveFile?..." main="yes"><name/><description/></file>
          <xrefto docid="..." version="..." shortproject="..."/>
          <xrefby docid="..." shortproject="..."/>
          <reference href="..."><citation/><journal/><volume/><page/></reference>
          <publicationinfo>...</publicationinfo>
          <otherversions><docrevision docid=".." version=".." modified=".." href=".."/>...</otherversions>
        </docrevision>
      </document>
    </docdb>

A search gives the same, with only the title and authors of each document's
latest version.  :func:`revision` turns a ``docrevision`` into a dict that
keeps all of it, with names in lower case and numbers as numbers.

The tree of topics is HTML only (``ListTopics``): nested lists of links
``ListBy?topicid=N``.  :func:`topic_tree` reads it.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlsplit


class RecordError(Exception):
    pass


def _int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return value


def _text(elt, tag) -> str:
    found = elt.find(tag)
    return (found.text or "").strip() if found is not None and found.text else ""


def _person(elt) -> dict:
    out = {"id": _int(elt.get("id"))}
    for k in ("firstname", "lastname", "fullname"):
        out[k] = _text(elt, k)
    if not out["fullname"]:
        out["fullname"] = " ".join(x for x in (out["firstname"], out["lastname"]) if x)
    return out


def _named(elt, **extra) -> dict:
    out = {"id": _int(elt.get("id")), **extra, "name": _text(elt, "name")}
    description = _text(elt, "description")
    if description:
        out["description"] = description
    return out


def parse(body: bytes) -> ET.Element:
    try:
        root = ET.fromstring(body)
    except ET.ParseError as exc:
        raise RecordError(f"DocDB's XML could not be read: {exc}") from exc
    if root.tag != "docdb":
        raise RecordError(f"not DocDB's XML (the root is <{root.tag}>)")
    return root


def site_info(root: ET.Element) -> dict:
    return {k: root.get(k) for k in ("project", "shortproject", "version", "href") if root.get(k)}


def revision(elt: ET.Element) -> dict:
    """A ``docrevision`` element as a dict (see the module's docstring)."""
    rec: dict = {"docid": _int(elt.get("docid")), "version": _int(elt.get("version")),
                 "modified": elt.get("modified") or ""}
    title = _text(elt, "title")
    if title or elt.find("title") is not None:
        rec["title"] = title
    doctype = elt.find("doctype")
    if doctype is not None:
        rec["doctype"] = _named(doctype)
    groups = [_named(g) for g in elt.findall("viewgroup")]
    if groups:
        rec["viewgroups"] = groups
    groups = [_named(g) for g in elt.findall("modifygroup")]
    if groups:
        rec["modifygroups"] = groups
    submitter = elt.find("submitter")
    if submitter is not None:
        rec["submitter"] = _person(submitter)
    authors = [_person(a) for a in elt.findall("author")]
    if authors or elt.find("title") is not None:
        rec["authors"] = authors
    topics = [_named(t, parentid=_int(t.get("parentid"))) for t in elt.findall("topic")]
    for t in topics:
        if t["parentid"] is None:
            del t["parentid"]
    if topics:
        rec["topics"] = topics
    events = []
    for e in elt.findall("event"):
        event = {"id": _int(e.get("id")), "eventgroupid": _int(e.get("eventgroupid")),
                 "start": e.get("start") or "", "end": e.get("end") or ""}
        if e.get("href"):
            event["href"] = e.get("href")
        for k in ("name", "fullname", "location", "description"):
            if _text(e, k):
                event[k] = _text(e, k)
        events.append(event)
    if events:
        rec["events"] = events
    for k in ("abstract", "note", "publicationinfo"):
        if _text(elt, k):
            rec[k] = _text(elt, k)
    keywords = [(k.text or "").strip() for k in elt.findall("keyword") if (k.text or "").strip()]
    if keywords:
        rec["keywords"] = keywords
    files = []
    for f in elt.findall("file"):
        one = {"id": _int(f.get("id")), "name": _text(f, "name"), "main": f.get("main") == "yes"}
        if _text(f, "description"):
            one["description"] = _text(f, "description")
        if f.get("href"):
            one["href"] = f.get("href")
        files.append(one)
    if files:
        rec["files"] = files
    for tag in ("xrefto", "xrefby"):
        refs = [{k: _int(v) for k, v in x.attrib.items()} for x in elt.findall(tag)]
        if refs:
            rec[tag] = refs
    references = []
    for r in elt.findall("reference"):
        ref = {k: _text(r, k) for k in ("citation", "journal", "volume", "page") if _text(r, k)}
        if r.get("href"):
            ref["href"] = r.get("href")
        references.append(ref)
    if references:
        rec["references"] = references
    others = elt.find("otherversions")
    if others is not None:
        rec["otherversions"] = [{"version": _int(o.get("version")), "modified": o.get("modified") or ""}
                                for o in others.findall("docrevision")]
    return rec


def documents(body: bytes) -> list[dict]:
    """The revisions in DocDB's XML (one per document), each with the site's project."""
    root = parse(body)
    info = site_info(root)
    out = []
    for d in root.findall("document"):
        r = d.find("docrevision")
        if r is None:
            continue
        rec = revision(r)
        if info.get("shortproject"):
            rec["project"] = info["shortproject"]
        if d.get("relevance"):
            rec["relevance"] = _int(d.get("relevance"))
        out.append(rec)
    return out


def listing(body: bytes) -> list[dict]:
    """What a search found: each document's number, latest version and its date, title and authors."""
    out = []
    for rec in documents(body):
        out.append({k: rec[k] for k in ("docid", "version", "modified", "title", "authors", "project") if k in rec})
    return out


# -- the tree of topics (HTML) ---------------------------------------------------


class _Topics(HTMLParser):
    """Links ``ListBy?topicid=N`` and how deep in nested lists each is."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.found: list[tuple[int, int, str, str]] = []  # (depth, id, name, title)
        self._link: tuple[int, str] | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag in ("ul", "ol"):
            self.depth += 1
        elif tag == "a":
            href = a.get("href") or ""
            query = parse_qs(urlsplit(href).query)
            if re.search(r"/(ListBy|ListEventsBy)$", urlsplit(href).path) and "topicid" in query:
                number = _int(query["topicid"][0])
                if isinstance(number, int):
                    self._link = (number, a.get("title") or "")
                    self._text = []

    def handle_endtag(self, tag):
        if tag in ("ul", "ol"):
            self.depth = max(0, self.depth - 1)
        elif tag == "a" and self._link is not None:
            name = " ".join("".join(self._text).split())
            self.found.append((self.depth, self._link[0], name, self._link[1]))
            self._link = None

    def handle_data(self, data):
        if self._link is not None:
            self._text.append(data)


def topic_tree(html_text: str, url: str = "") -> dict[str, dict]:
    """The topics of a ``ListTopics`` page: ``{id: {"id", "name", "parentid"?}}`` (ids as strings, for JSON).

    A topic's parent is the last topic seen one list less deep.  A topic listed twice (DocDB lists
    a topic under each of its parents, rarely) keeps the first parent.
    """
    p = _Topics()
    p.feed(html_text)
    p.close()
    if not p.found:
        raise RecordError(f"{url or 'the list of topics'}: no topics found in it")
    tree: dict[str, dict] = {}
    last_at: dict[int, int] = {}
    for depth, number, name, _title in p.found:
        parent = next((last_at[d] for d in range(depth - 1, -1, -1) if d in last_at), None)
        for d in [d for d in last_at if d >= depth]:
            del last_at[d]
        last_at[depth] = number
        if str(number) in tree:
            continue
        tree[str(number)] = {"id": number, "name": name, **({"parentid": parent} if parent is not None else {})}
    return tree


def topic_path(topics: dict[str, dict], number) -> list[dict]:
    """The topic and those above it, from the top: ``[{"id", "name"}, ...]``."""
    path, seen = [], set()
    current = topics.get(str(number))
    while current is not None and current["id"] not in seen:
        seen.add(current["id"])
        path.insert(0, {"id": current["id"], "name": current.get("name", "")})
        parent = current.get("parentid")
        current = topics.get(str(parent)) if parent is not None else None
    return path


def below(topics: dict[str, dict], number) -> set[int]:
    """The topic and every topic below it."""
    children: dict = {}
    for t in topics.values():
        if t.get("parentid") is not None:
            children.setdefault(t["parentid"], []).append(t["id"])
    out, todo = set(), [_int(number)]
    while todo:
        n = todo.pop()
        if n in out:
            continue
        out.add(n)
        todo.extend(children.get(n, ()))
    return out
