"""A fake DocDB site on localhost, behind a fake single sign-on, and real git-annex repositories.

The site (on 127.0.0.1) answers ShowDocument and Search in DocDB's XML, ListTopics in HTML and
RetrieveFile with the file, from a model a test may change (a new version, a changed date).  Its
scripts under /cgi-bin/sso/ want a session cookie; without one they redirect, as mod_auth_mellon
does, to an identity provider (on "localhost", another host as cookies go) that asks, as
Fermilab's does, how to sign in, then for a username and password, then hands a SAML response
back for the browser to post.  Under /cgi-bin/private/ the same site wants HTTP basic
authentication, and under /cgi-bin/public/ nothing.
"""

import base64
import html
import os
import secrets
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest

USER, PASSWORD = "jdoe", "s3cret-pass"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def git(root: Path, *args, input=None) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True,
                          input=input).stdout


@dataclass
class Version:
    title: str
    modified: str
    files: dict[str, bytes] = field(default_factory=dict)
    topics: list[int] = field(default_factory=list)
    authors: list[str] = field(default_factory=lambda: ["Jane Doe"])
    abstract: str = ""
    keywords: list[str] = field(default_factory=list)
    groups: list[str] = field(default_factory=lambda: ["dune"])
    doctype: str = "Talks"
    events: list[int] = field(default_factory=list)
    xrefto: list[int] = field(default_factory=list)


class Site:
    """What the fake site holds, and what it saw."""

    def __init__(self, port: int):
        self.port = port
        self.base = f"http://127.0.0.1:{port}/cgi-bin/sso"
        self.idp = f"http://localhost:{port}"
        self.topics: dict[int, tuple[str, int | None]] = {}
        self.docs: dict[int, dict[int, Version]] = {}
        self.sessions: set[str] = set()
        self.log: list[str] = []
        self.captcha = False
        self.cloudflare = False

    def url(self, kind: str = "sso") -> str:
        return f"http://127.0.0.1:{self.port}/cgi-bin/{kind}"

    def add(self, docid: int, version: int, title: str, day: str, **kw) -> Version:
        v = Version(title, f"{day} 10:00:00", **kw)
        self.docs.setdefault(docid, {})[version] = v
        return v

    def count(self, what: str) -> int:
        return sum(1 for line in self.log if what in line)

    # -- DocDB's XML

    def person(self, tag: str, name: str, number: int) -> str:
        first, _, last = name.partition(" ")
        return (f'<{tag} id="{number}"><firstname>{html.escape(first)}</firstname>'
                f'<lastname>{html.escape(last)}</lastname><fullname>{html.escape(name)}</fullname></{tag}>')

    def revision(self, base: str, docid: int, version: int, full: bool) -> str:
        v = self.docs[docid][version]
        out = [f'<docrevision docid="{docid}" version="{version}" modified="{v.modified}" '
               f'href="{base}/ShowDocument?docid={docid}&amp;version={version}">',
               f"<title>{html.escape(v.title)}</title>"]
        if full:
            out.append(f'<doctype id="2"><name>{v.doctype}</name><description>Slides of talks</description></doctype>')
            out += [f'<viewgroup id="{i}"><name>{g}</name><description>{g} group</description></viewgroup>'
                    for i, g in enumerate(v.groups, 1)]
            out.append(self.person("submitter", v.authors[0], 1))
        out += [self.person("author", a, i) for i, a in enumerate(v.authors, 1)]
        if not full:
            return "".join(out) + "</docrevision>"
        for t in v.topics:
            name, parent = self.topics[t]
            out.append(f'<topic id="{t}"' + (f' parentid="{parent}"' if parent else "")
                       + f"><name>{html.escape(name)}</name><description>{html.escape(name)} long</description></topic>")
        for e in v.events:
            out.append(f'<event id="{e}" eventgroupid="3" start="2026-10-01" end="2026-10-03" '
                       f'href="https://indico.example/event/{e}/"><name>Collaboration meeting</name>'
                       f"<fullname>DUNE collaboration meeting</fullname><location>FNAL</location></event>")
        out.append(f"<abstract>{html.escape(v.abstract)}</abstract>")
        out += [f"<keyword>{html.escape(k)}</keyword>" for k in v.keywords]
        out.append("<note></note>")
        for i, name in enumerate(v.files):
            out.append(f'<file href="{base}/RetrieveFile?docid={docid}&amp;version={version}&amp;'
                       f'filename={quote(name)}" id="{i + 1}" main="{"yes" if i == 0 else "no"}">'
                       f"<name>{html.escape(name)}</name></file>")
        out += [f'<xrefto docid="{x}" shortproject="DUNE"/>' for x in v.xrefto]
        out.append("<publicationinfo></publicationinfo><otherversions>")
        out += [f'<docrevision docid="{docid}" version="{n}" modified="{w.modified}" href="x"/>'
                for n, w in sorted(self.docs[docid].items())]
        out.append("</otherversions></docrevision>")
        return "".join(out)

    def xml(self, base: str, docs: list[tuple[int, int]], full: bool) -> bytes:
        body = "".join(f'<document id="{d}" href="{base}/ShowDocument?docid={d}">{self.revision(base, d, v, full)}'
                       f"</document>" for d, v in docs)
        return (f'<?xml version="1.0" encoding="ISO-8859-1"?>\n<docdb version="8.8.9" href="{base}/" '
                f'project="Deep Underground Neutrino Experiment" shortproject="DUNE">{body}</docdb>').encode("latin-1")

    def below(self, topic: int) -> set[int]:
        out, todo = set(), [topic]
        while todo:
            t = todo.pop()
            out.add(t)
            todo += [k for k, (_, p) in self.topics.items() if p == t]
        return out

    def topic_list(self, base: str) -> bytes:
        def tree(parent, depth) -> str:
            kids = sorted(k for k, (_, p) in self.topics.items() if p == parent)
            if not kids:
                return ""
            items = "".join(f'<li><a href="{base}/ListBy?topicid={k}" title="x">{html.escape(self.topics[k][0])}</a>'
                            f"{tree(k, depth + 1)}</li>" for k in kids)
            return f'<ul class="{depth}-deep">{items}</ul>'
        tops = sorted(k for k, (_, p) in self.topics.items() if p is None)
        cells = "".join(f'<td><strong><a href="{base}/ListBy?topicid={k}" title="{self.topics[k][0]}">'
                        f"{html.escape(self.topics[k][0])}</a></strong>{tree(k, 2)}</td>" for k in tops)
        return (f'<html><head><title>List of Topics</title></head><body><div id="nav"><ul><li>Home</li></ul></div>'
                f"<table><tr>{cells}</tr></table></body></html>").encode()


class Handler(BaseHTTPRequestHandler):
    site: Site

    def log_message(self, *args):
        pass

    def _send(self, status, body: bytes = b"", kind="text/html; charset=utf-8", headers=()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _redirect(self, where: str, headers=()):
        self._send(303, b"<html><title>303 See Other</title></html>", headers=[("Location", where), *headers])

    def _cookies(self) -> dict[str, str]:
        out = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k:
                out[k] = v
        return out

    def _host(self) -> str:
        return (self.headers.get("Host") or "").split(":")[0]

    def do_GET(self):
        self._handle(None)

    def do_POST(self):
        size = int(self.headers.get("Content-Length") or 0)
        self._handle({k: v[0] for k, v in parse_qs(self.rfile.read(size).decode()).items()})

    def _handle(self, form):
        s = self.site
        parts = urlsplit(self.path)
        path, query = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        s.log.append(f"{self.command} {self._host()} {self.path}")
        if s.cloudflare:
            return self._send(403, b"<html><head><title>Just a moment...</title></head></html>",
                              headers=[("cf-mitigated", "challenge"), ("Server", "cloudflare")])
        if self._host() == "localhost":
            return self._idp(path, query, form)
        if path == "/mellon/login":
            target = s.idp + "/idp/SSO.saml2?" + urlencode({"SAMLRequest": "req", "RelayState": query["ReturnTo"]})
            return self._redirect(target, [("Set-Cookie", "mellon-cookie=cookietest; Path=/")])
        if path == "/mellon/postResponse":
            if not form or not form.get("SAMLResponse", "").startswith("ok-"):
                return self._send(400, b"<html><title>Bad SAML</title></html>")
            session = secrets.token_hex(8)
            s.sessions.add(session)
            return self._redirect(form["RelayState"], [("Set-Cookie", f"mellon-sso={session}; Path=/; HttpOnly")])
        if path.startswith("/cgi-bin/sso/"):
            if self._cookies().get("mellon-sso") not in s.sessions:
                here = f"http://127.0.0.1:{s.port}{self.path}"
                return self._redirect(f"/mellon/login?{urlencode({'ReturnTo': here, 'IdP': s.idp + '/idp'})}")
            return self._docdb(path.split("/", 3)[2], path.rsplit("/", 1)[1], query)
        if path.startswith("/cgi-bin/private/"):
            expected = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
            if self.headers.get("Authorization") != expected:
                return self._send(401, b"<html><title>401 Unauthorized</title></html>",
                                  headers=[("WWW-Authenticate", 'Basic realm="DocDB"')])
            return self._docdb("private", path.rsplit("/", 1)[1], query)
        if path.startswith("/cgi-bin/public/"):
            return self._docdb("public", path.rsplit("/", 1)[1], query)
        return self._send(404, b"<html><title>Not Found</title></html>")

    def _idp(self, path, query, form):
        s = self.site
        captcha = f'<div id="captchaEnabled" hidden>{"true" if s.captcha else "false"}</div>'
        if path == "/idp/SSO.saml2":
            options = "".join(f'<option value="{v}">{t}</option>' for v, t in (
                ("ad..FormBased", "a. Services Username and Password"), ("ad..KrbOrForm", "c. Kerberos")))
            page = (f'<html><head><title>Select Authentication System</title></head><body>'
                    f'<form method="GET" action="/idp/x1/resumeSAML20/idp/SSO.ping">'
                    f'<select name="pfidpadapterid">{options}</select>'
                    f'<input type="checkbox" name="rememberChoice" value="true" unchecked />'
                    f'<input type="submit" value="Continue"/></form></body></html>')
            relay = query.get("RelayState", "")
            return self._send(200, page.encode(), headers=[("Set-Cookie", f"PF={quote(relay)}; Path=/")])
        if path == "/idp/x1/resumeSAML20/idp/SSO.ping":
            relay = parse_qs("r=" + self._cookies().get("PF", ""))["r"][0]
            login = (f'<html><head><title>Sign On</title></head><body>{captcha}{{error}}'
                     f'<form method="POST" action="/idp/x1/resumeSAML20/idp/SSO.ping" autocomplete="off">'
                     f'<input id="username" type="text" name="pf.username" value=""/>'
                     f'<input id="password" type="password" name="pf.pass"/>'
                     f'<input type="hidden" name="pf.ok" value=""/><input type="hidden" name="pf.cancel" value=""/>'
                     f'<input type="hidden" name="pf.adapterId" value="FormBased"/></form></body></html>')
            if form is None:
                if query.get("pfidpadapterid") != "ad..FormBased":
                    return self._send(200, b"<html><title>Kerberos</title><body>no form here</body></html>")
                return self._send(200, login.replace("{error}", "").encode())
            if form.get("pf.ok") != "clicked" or (form.get("pf.username"), form.get("pf.pass")) != (USER, PASSWORD):
                error = ('<div class="ping-messages"><div class="ping-error">We didn\'t recognize the username '
                         'or password you entered. Please try again.</div></div>')
                return self._send(200, login.replace("{error}", error).encode())
            page = (f'<html><head><title>Submit Form</title></head><body onload="document.forms[0].submit()">'
                    f'<form method="post" action="http://127.0.0.1:{s.port}/mellon/postResponse">'
                    f'<input type="hidden" name="SAMLResponse" value="ok-{secrets.token_hex(4)}"/>'
                    f'<input type="hidden" name="RelayState" value="{html.escape(relay)}"/>'
                    f'<noscript><input type="submit" value="Resume"/></noscript></form></body></html>')
            return self._send(200, page.encode())
        return self._send(404, b"<html><title>IdP: not found</title></html>")

    def _docdb(self, kind, script, q):
        s = self.site
        base = s.url(kind)
        if script == "DocumentDatabase":
            return self._send(200, b"<html><head><title>DUNE DocDB</title></head><body>DocDB</body></html>")
        if script == "ListTopics":
            return self._send(200, s.topic_list(base))
        if script == "ShowDocument" and q.get("outformat", "").lower() == "xml":
            d = int(q["docid"])
            versions = s.docs.get(d, {})
            v = int(q["version"]) if "version" in q else (max(versions) if versions else 0)
            found = [(d, v)] if v in versions else []
            return self._send(200, s.xml(base, found, True), "text/xml")
        if script == "Search" and q.get("outformat", "").lower() == "xml":
            wanted = set()
            for k in ("topics",):
                if k in q:
                    t = int(q[k])
                    wanted |= s.below(t) if q.get("includesubtopics") else {t}
            found = []
            for d, versions in sorted(s.docs.items()):
                v = max(versions)
                rev = versions[v]
                if wanted and not set(rev.topics) & wanted:
                    continue
                if "events" in q and int(q["events"]) not in rev.events:
                    continue
                if "afteryear" in q:
                    after = f"{q['afteryear']}-{MONTHS.index(q['aftermonth']) + 1:02d}-{int(q['afterday']):02d}"
                    if max(w.modified for w in versions.values()) <= after:
                        continue
                found.append((d, v))
            return self._send(200, s.xml(base, found, False), "text/xml")
        if script == "RetrieveFile":
            d, v, name = int(q["docid"]), int(q["version"]), q.get("filename", "")
            data = s.docs.get(d, {}).get(v)
            if data is None or name not in data.files:
                return self._send(200, b"<html><title>File Retrieve Results</title><body>DocDB "
                                       b'<dl class="warning"><dt>No appropriate file was found.</dt></dl></body></html>')
            return self._send(200, data.files[name], "application/pdf")
        return self._send(404, b"<html><title>DocDB: no such script</title></html>")


@pytest.fixture
def site():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    s = Site(server.server_address[1])
    server.RequestHandlerClass = type("H", (Handler,), {"site": s})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield s
    server.shutdown()


@pytest.fixture
def dune(site):
    """A small DUNE: two topics (one below the other), three documents, one with two versions."""
    site.topics.update({1: ("Far Detector", None), 2: ("TPC", 1), 3: ("Computing", None)})
    site.add(100, 1, "TPC noise", "2026-09-01", topics=[2], files={"noise.pdf": b"noise v1"},
             abstract="Noise in the TPC.", keywords=["noise", "tpc"])
    site.add(100, 2, "TPC noise, revised", "2026-10-01", topics=[2], files={"noise.pdf": b"noise v2",
             "data.csv": b"a,b\n1,2\n"}, abstract="Noise in the TPC, again.", keywords=["noise", "tpc"],
             events=[7], xrefto=[200])
    site.add(200, 1, "Far detector overview", "2026-08-01", topics=[1], files={"overview.pptx": b"pptx bytes"},
             groups=["dune", "Public"])
    site.add(300, 1, "Computing model", "2026-07-01", topics=[3], files={"model.pdf": b"model"})
    return site


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path_factory):
    """No user git config, a fixed author, this package's programs on PATH, sessions kept in a scratch place."""
    home = tmp_path_factory.mktemp("home")
    (home / "gitconfig").touch()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "gitconfig"))
    for k, v in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.org"),
                 ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.org")):
        monkeypatch.setenv(k, v)
    for k in [k for k in os.environ if k.startswith("DOCDB_")]:
        monkeypatch.delenv(k)
    for k in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])


@pytest.fixture
def signed(site):
    """The test user's username and password, set as a user would (git config and $DOCDB_PASSWORD_...)."""
    subprocess.run(["git", "config", "--global", f"docdb.http://127.0.0.1:{site.port}.username", USER], check=True)
    os.environ["DOCDB_PASSWORD_127_0_0_1"] = PASSWORD
    yield
    os.environ.pop("DOCDB_PASSWORD_127_0_0_1", None)


@pytest.fixture
def repo(tmp_path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    git(r, "init", "-q")
    git(r, "annex", "init", "-q", "test")
    return r
