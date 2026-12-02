# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""Walking a DocDB site into a tree of a git-annex repository.

``ingest`` takes URLs of a site's pages and brings the documents they name
into the tree (see :mod:`.tree`).  Each URL is a *selection*:

==============================================  =====================================================
URL                                             selects
==============================================  =====================================================
``ShowDocument?docid=N`` (``&version=V``)       the document (that version)
``ListBy?topicid=N``                            the documents of the topic, and of the topics below it
``ListBy?eventid=N``, ``DisplayMeeting?conferenceid=N``   the documents of an event
``ListBy?eventgroupid=N``                       the documents of the events of an event group
``ListBy?authorid=N``                           the documents of an author
``ListBy?typeid=N``                             the documents of a type
``Search?...``                                  what the search finds
``DocumentDatabase`` (the site), with --since   every document changed since then
==============================================  =====================================================

A selection other than a document is asked of the site as a search (in
XML), which gives each document's latest version and that version's date.
**A document is fetched only if that differs from what the tree has**: a
new version, or a version whose information was changed (DocDB changes its
date).  What each selection found is kept in ``selections.json``, and
``update`` asks each of them again.

The files of each version are either *registered* (``--files register``,
the default: annexed with a key made from the URL, nothing downloaded;
``git annex get`` downloads them), *downloaded* now (``--files download``:
the key is made from the content), or left out (``--files none``).

Nothing is committed unless a message is given; the changes are staged.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit

from . import auth, records, settings, share, tree
from . import repo as git
from .client import DocDBError

log = logging.getLogger(__name__)

FILES = ("register", "download", "none")
VERSIONS = ("latest", "all")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class IngestError(Exception):
    pass


@dataclass(frozen=True)
class Target:
    base: str
    #: "document" or "search"
    kind: str
    #: The URL as given: the selection's name in selections.json.
    url: str
    label: str
    docid: int | None = None
    version: int | None = None
    #: The search's parameters.
    params: tuple[tuple[str, str], ...] = ()


def _one(query: dict, name: str) -> int | None:
    try:
        return int(query[name][0])
    except (KeyError, ValueError, IndexError):
        return None


def target(url: str, subtopics: bool = True) -> Target:
    """What a URL of a site selects (see the module's docstring)."""
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise IngestError(f"not a URL: {url!r}")
    base = settings.normalize(url)
    script = parts.path.rstrip("/").rsplit("/", 1)[-1]
    q = parse_qs(parts.query)
    url = url.strip()

    def search(label: str, **params) -> Target:
        return Target(base, "search", url, label, params=tuple((k, str(v)) for k, v in params.items()))

    if script in ("ShowDocument", "RetrieveFile"):
        docid = _one(q, "docid")
        if docid is None:
            raise IngestError(f"{url}: no docid=")
        version = _one(q, "version")
        return Target(base, "document", url, f"document {docid}" + (f" v{version}" if version else ""),
                      docid=docid, version=version)
    if script in ("ListBy", "ListEventsBy", "DisplayMeeting", "Search"):
        if script == "Search":
            params = {k: v for k, v in q.items() if k != "outformat"}
            return Target(base, "search", url, "a search",
                          params=tuple((k, x) for k, vs in sorted(params.items()) for x in vs))
        if (n := _one(q, "topicid")) is not None:
            extra = {"includesubtopics": "on"} if subtopics else {}
            return search(f"topic {n}" + (" and those below it" if subtopics else ""), topics=n, **extra)
        if (n := _one(q, "conferenceid") if script == "DisplayMeeting" else _one(q, "eventid")) is not None:
            return search(f"event {n}", events=n)
        if (n := _one(q, "eventgroupid")) is not None:
            return search(f"event group {n}", eventgroups=n)
        if (n := _one(q, "authorid")) is not None:
            return search(f"author {n}", authors=n)
        if (n := _one(q, "typeid")) is not None:
            return search(f"document type {n}", doctypemulti=n)
    if script in ("DocumentDatabase", "") or parts.path.rstrip("/") == urlsplit(base).path:
        return Target(base, "search", url, "every document", params=())
    raise IngestError(f"{url}: not a URL of a document, topic, event, event group, author, document type or "
                      "search of a DocDB site")


def _dates(since: date | None, until: date | None) -> list[tuple[str, str]]:
    out = []
    if since:
        out += [("afteryear", str(since.year)), ("aftermonth", _MONTHS[since.month - 1]),
                ("afterday", str(since.day))]
    if until:
        out += [("beforeyear", str(until.year)), ("beforemonth", _MONTHS[until.month - 1]),
                ("beforeday", str(until.day))]
    return out


@dataclass
class Options:
    prefix: str | None = None
    remote: str | None = None
    since: date | None = None
    until: date | None = None
    #: For a topic: also the topics below it.
    subtopics: bool = True
    versions: str = "latest"
    files: str = "register"
    #: Only files of these kinds: extensions (``pdf``).
    types: tuple[str, ...] = ()
    #: At most this many documents per selection (the most recently changed).
    limit: int | None = None
    user: str | None = None
    auth: str | None = None
    dry_run: bool = False


@dataclass
class Report:
    site: str = ""
    prefix: str = ""
    remote: str = ""
    selections: int = 0
    #: Documents by what became of them: new, changed, same.
    documents: dict[str, int] = field(default_factory=dict)
    #: Files by what became of them: new, same, skipped (why), failed.
    files: dict[str, int] = field(default_factory=dict)
    #: The documents fetched now (new or changed), by number.
    fetched: list[int] = field(default_factory=list)
    written: list[str] = field(default_factory=list)
    denied: dict[str, str] = field(default_factory=dict)
    requests: int = 0
    warnings: list[str] = field(default_factory=list)

    def count(self, table: dict, what: str, n: int = 1) -> None:
        table[what] = table.get(what, 0) + n

    def summary(self) -> str:
        def show(d):
            return ", ".join(f"{n} {k}" for k, n in sorted(d.items())) or "none"
        line = (f"{self.site} → {self.prefix}/ (remote {self.remote or '-'}): {self.selections} selections; "
                f"documents: {show(self.documents)}; files: {show(self.files)}; "
                f"{len(self.written)} text files written; {self.requests} requests")
        if self.denied:
            line += f"; {len(self.denied)} documents refused: {', '.join(sorted(self.denied, key=int)[:20])}"
        return line


def wanted(name: str, options: Options) -> str | None:
    """Why a file is not taken, or None if it is."""
    if options.files == "none":
        return "files none"
    if options.types:
        extension = Path(name).suffix.lstrip(".").lower()
        if extension not in {t.lower().lstrip(".") for t in options.types}:
            return "other kind"
    return None


def ingest(
    where: Path,
    urls: list[str],
    options: Options | None = None,
    progress: Callable[[str], None] = lambda message: None,
) -> list[Report]:
    """Bring what the URLs select into the repository at (or above) ``where``; one report per site."""
    options = options or Options()
    if options.files not in FILES:
        raise IngestError(f"files: one of {', '.join(FILES)}")
    if options.versions not in VERSIONS:
        raise IngestError(f"versions: one of {', '.join(VERSIONS)}")
    top = git.toplevel(where)
    by_site: dict[str, list[Target]] = {}
    for url in urls:
        t = target(url, options.subtopics)
        if t.kind == "search" and not t.params and not options.since:
            raise IngestError(f"{url} selects every document of the site: give --since (a day), or the URL "
                              "of a topic, event, author ... (git docdb topics URL lists the topics)")
        by_site.setdefault(t.base, []).append(t)
    if options.prefix and len(by_site) > 1:
        raise IngestError("--prefix is for one site at a time")
    origin = share.origin_of(top)
    umask = os.umask(0)
    os.umask(umask & ~0o070 if share.shared_config(top) and not origin else umask)
    try:
        reports = [_site(top, base, targets, options, progress) for base, targets in by_site.items()]
    finally:
        os.umask(umask)
    if origin:
        for r in reports:
            r.warnings.append(f"this is a shared clone of {origin}: what is ingested here stays here; "
                              f"to share it, ingest in {origin}")
    return reports


def _site(top: Path, base: str, targets: list[Target], options: Options, progress) -> Report:
    site = settings.site(base, cwd=top, username=options.user, auth=options.auth)
    report = Report(site=base, prefix=options.prefix or tree.site_prefix(base))
    client = site.client()
    root = top / report.prefix
    remote = None
    if not options.dry_run:
        remote = git.remote_for(top, base, options.remote)
        report.remote = remote.name
    texts: dict[PurePosixPath, str] = {}
    selections = tree.read_json(root / tree.SELECTIONS_JSON) or {"site": base, "selections": {}}
    # docid -> (version, modified) as a search listed it; (version or None, None) for a document asked for
    wanted_docs: dict[int, tuple[int | None, str | None]] = {}
    fresh: list[dict] = []
    records_now: dict[int, dict] = {}
    try:
        for t in targets:
            report.selections += 1
            if t.kind == "document":
                wanted_docs[t.docid] = (t.version, None)
                found = [t.docid]
            else:
                progress(f"{t.label}: searching")
                rows = client.search(dict(_pairs(t.params + tuple(_dates(options.since, options.until)))))
                rows.sort(key=lambda r: r.get("modified", ""), reverse=True)
                if options.limit is not None:
                    rows = rows[:options.limit]
                for r in rows:
                    wanted_docs.setdefault(r["docid"], (r.get("version"), r.get("modified")))
                found = [r["docid"] for r in rows]
                progress(f"{t.label}: {len(rows)} documents")
            sel = {"label": t.label, "kind": t.kind, "seen": date.today().isoformat(), "docids": sorted(found),
                   "options": {k: v for k, v in (("subtopics", options.subtopics),
                                                 ("since", options.since and options.since.isoformat()),
                                                 ("until", options.until and options.until.isoformat()),
                                                 ("limit", options.limit)) if v not in (None, True)}}
            selections["selections"][t.url] = sel
        for count, (docid, (version, modified)) in enumerate(sorted(wanted_docs.items()), 1):
            path = tree.doc_dir(docid) / tree.DOCUMENT_JSON
            old = tree.read_json(root / path)
            if old and version is not None and modified is not None and _seen(old, version, modified, options):
                report.count(report.documents, "same")
                records_now[docid] = old
                continue
            progress(f"document {docid} ({count} of {len(wanted_docs)})")
            rev = client.document(docid, version)
            if rev is None:
                continue
            extra = []
            if options.versions == "all":
                for h in rev.get("otherversions") or ():
                    have = (old or {}).get("versions", {}).get(str(h["version"]))
                    if have and have.get("modified") == h.get("modified"):
                        continue
                    if h["version"] == rev["version"]:
                        continue
                    other = client.document(docid, h["version"])
                    if other is not None:
                        extra.append(other)
            record = tree.document_record(base, rev, old, extra)
            if old and _same(old, record):
                report.count(report.documents, "same")
            else:
                report.count(report.documents, "changed" if old else "new")
                report.fetched.append(docid)
            texts[path] = tree.dumps(record)
            records_now[docid] = record
            fresh.extend([rev, *extra])
        progress("the list of topics")
        try:
            topics = client.topics()
        except (DocDBError, records.RecordError) as exc:
            report.warnings.append(f"the list of topics could not be had ({exc}); topics are those of the "
                                   "documents only")
            topics = None
    except (DocDBError, records.RecordError, auth.AuthError) as exc:
        raise IngestError(str(exc)) from exc
    finally:
        report.denied = dict(client.denied)
        report.requests = client.requests
        report.warnings.extend(client.warnings)
        if client.logged_in:
            client.save_session()

    taxonomy = tree.taxonomy_record(base, tree.read_json(root / tree.TAXONOMY_JSON), topics, fresh)
    texts[PurePosixPath(tree.TAXONOMY_JSON)] = tree.dumps(taxonomy)
    texts[PurePosixPath(tree.SELECTIONS_JSON)] = tree.dumps(selections)
    files = _files(top, report, base, records_now.values(), options)
    if options.dry_run:
        for file, text in texts.items():
            if tree.read_json(root / file) != _loads(text):
                report.written.append(str(PurePosixPath(report.prefix) / file))
        return report

    for file, text in texts.items():
        _write(root / file, text, report, top)
    extra = {PurePosixPath(p).relative_to(report.prefix) for p, _ in files}
    for page, text in tree.render(root, base, extra).items():
        _write(root / page, text, report, top)
    git.add_small(top, report.written)
    if files:
        progress(f"{len(files)} files: " + ("downloading" if options.files == "download" else "registering"))
        failed = git.addurls(top, files, download=options.files == "download")
        for path, why in failed.items():
            report.warnings.append(f"{path}: {why}")
        if failed:
            report.count(report.files, "failed", len(failed))
        if len(files) > len(failed):
            report.count(report.files, "new", len(files) - len(failed))
        if failed:  # pages link the files that are here
            for page, text in tree.render(root, base).items():
                _write(root / page, text, report, top)
            git.add_small(top, report.written)
    return report


def _pairs(params):
    out: dict[str, list[str]] = {}
    for k, v in params:
        out.setdefault(k, []).append(v)
    return {k: v[0] if len(v) == 1 else v for k, v in out.items()}.items()


def _loads(text: str):
    import json
    return json.loads(text)


def _seen(old: dict, version: int, modified: str, options: Options) -> bool:
    """Whether the tree has this version as listed (and, for all versions, every other version listed)."""
    have = old.get("versions", {}).get(str(version))
    if not have or have.get("modified") != modified:
        return False
    if options.versions == "all":
        return all(str(h["version"]) in old.get("versions", {}) for h in old.get("history") or ())
    return True


def _same(old: dict, new: dict) -> bool:
    return old.get("versions") == new.get("versions")


def _files(top: Path, report: Report, base: str, docs, options: Options) -> list[tuple[str, str]]:
    """The files to annex now, ``(path, url)``: those of every version recorded, not yet in place."""
    found: list[tuple[str, str]] = []
    for record in docs:
        for rev in record.get("versions", {}).values():
            for f in rev.get("files") or ():
                why = wanted(f.get("name", ""), options)
                if why:
                    report.count(report.files, f"skipped ({why})")
                    continue
                try:
                    path = PurePosixPath(report.prefix) / tree.file_path(record["docid"], rev["version"], f["name"])
                except tree.TreeError as exc:
                    report.warnings.append(f"document {record['docid']} v{rev['version']}: {exc}")
                    report.count(report.files, "skipped (odd name)")
                    continue
                found.append((str(path), tree.file_url(base, record["docid"], rev["version"], f["name"])))
    keys = git.lookupkeys(top, [p for p, _ in found])
    out = []
    for path, url in found:
        # in place only if it is in the work tree too (datalad rerun removes a run's files first)
        if keys.get(path) and os.path.lexists(top / path):
            report.count(report.files, "same")
            continue
        out.append((path, url))
    return out


def _read_text(path: Path) -> str | None:
    try:
        with open(path, encoding="utf-8", newline="") as f:
            return f.read()
    except OSError:
        return None


def _write(path: Path, text: str, report: Report, top: Path) -> None:
    if _read_text(path) == text:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    report.written.append(str(path.relative_to(top)))


def prefixes(top: Path) -> list[str]:
    """The site trees of the repository: directories with a selections.json or taxonomy.json."""
    return sorted({p.parent.name for name in (tree.SELECTIONS_JSON, tree.TAXONOMY_JSON)
                   for p in top.glob(f"*/{name}")})


def update(where: Path, which: list[str] | None = None, options: Options | None = None,
           progress: Callable[[str], None] = lambda message: None) -> list[Report]:
    """Ask each selection recorded in the trees (those named, else every one) again."""
    top = git.toplevel(where)
    options = options or Options()
    reports = []
    for prefix in which or prefixes(top):
        recorded = tree.read_json(top / prefix / tree.SELECTIONS_JSON)
        if not recorded or not recorded.get("selections"):
            raise IngestError(f"{prefix}: no selections.json (nothing ingested there yet)")
        # selections asked with the same options go together
        groups: dict[tuple, list[str]] = {}
        for url, sel in recorded["selections"].items():
            o = sel.get("options") or {}
            groups.setdefault((o.get("subtopics", True), o.get("since"), o.get("until"), o.get("limit")),
                              []).append(url)
        for (subtopics, since, until, limit), urls in groups.items():
            each = Options(**{**options.__dict__, "prefix": prefix, "subtopics": subtopics,
                              "since": since and date.fromisoformat(since),
                              "until": until and date.fromisoformat(until), "limit": limit})
            reports.extend(ingest(top, urls, each, progress))
    return reports


def rerender(where: Path, which: list[str] | None = None) -> list[str]:
    """Make the pages of the sites' trees again; the trees are those named, or every one found."""
    top = git.toplevel(where)
    report = Report()
    for prefix in which or prefixes(top):
        root = top / prefix
        taxonomy, docs = tree.load(root)
        base = taxonomy.get("site") or next((d.get("site") for d in docs), None)
        if not base:
            raise IngestError(f"{prefix}: no taxonomy.json or document.json saying which site it is")
        for page, text in tree.render(root, base, taxonomy=taxonomy, docs=docs).items():
            _write(root / page, text, report, top)
    git.add_small(top, report.written)
    return report.written
