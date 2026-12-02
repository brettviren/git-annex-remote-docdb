# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""A client of one DocDB site: its XML, its pages, its files, signed in.

DocDB has no API as such, but two of its scripts answer in XML when asked
with ``outformat=xml``, and that covers most of what is needed:

``ShowDocument?docid=N[&version=V]``
    One version of a document, all there is to say of it: title, type,
    authors, submitter, topics (each with its parent), events, abstract,
    keywords, note, files (with their URLs), references to and from other
    documents, journal references, the groups that may see it, and the list
    of its other versions with their dates.
``Search?...``
    The documents that match, each with its latest version (the last the
    user may see), the version's date, title and authors: what is needed to
    tell whether a document changed since it was last seen.  It takes
    topics (with those below them), events, event groups, authors, document
    types and dates.

Only the tree of topics needs a page of HTML (``ListTopics``; see
:mod:`.records`).  Files are got with ``RetrieveFile``, which sends the file
or redirects to it.

**Signing in.**  A request that the site answers with a login (a 401, or a
redirect to an identity provider) is answered by logging in (see
:mod:`.auth`) and asked again.  The cookies a login gives are kept for the
next run, in a file only the user may read (``settings.session_file``).
Credentials go to the site's own host only: a redirect to another host drops
the ``Authorization`` header, and cookies are sent by the rules of the
cookie jar (to the hosts that set them).
"""

from __future__ import annotations

import logging
import os
import re
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.cookiejar import LoadError, MozillaCookieJar
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

from . import __version__, auth, forms, records, settings

log = logging.getLogger(__name__)

USER_AGENT = f"git-annex-remote-docdb/{__version__}"

#: HTTP statuses worth another try: too many requests, and a server having a bad moment.
RETRY = frozenset({429, 500, 502, 503, 504})

#: Seconds after a login within which a request sent to a login again is an error, not an expired session.
RELOGIN = 300.0

#: Asks for a file's first byte only: whether it is there, without HEAD.
_FIRST_BYTE = {"Range": "bytes=0-0"}


class DocDBError(Exception):
    """The site could not be asked, or did not answer in a way that makes sense.

    ``status`` is the HTTP status it answered with, or None if it did not answer.
    """

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Response:
    """What a request came to, after redirects."""

    url: str
    status: int
    headers: Any
    body: bytes = b""
    #: The URLs it was redirected through.
    history: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        kind = self.headers.get("Content-Type") or ""
        m = re.search(r"charset=([\w.-]+)", kind)
        try:
            return self.body.decode(m.group(1) if m else "utf-8", "replace")
        except LookupError:
            return self.body.decode("utf-8", "replace")

    @property
    def html(self) -> bool:
        return "html" in (self.headers.get("Content-Type") or "").lower()


class _Redirect(HTTPRedirectHandler):
    """Follow redirects, remembering them, but keep the Authorization header to its own host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None:
            redirected.history = [*getattr(req, "history", []), newurl]
            if urlsplit(newurl).netloc != urlsplit(req.full_url).netloc:
                for name in list(redirected.headers):
                    if name.lower() == "authorization":
                        del redirected.headers[name]
                redirected.unredirected_hdrs.pop("Authorization", None)
        return redirected


class Client:
    """Asks one DocDB site for XML, pages and files, logging in when it must.

    ``pause`` is kept before every request, to be kind to the site.  ``sleep`` is the clock
    to wait with, so a test need not wait.  ``keep_session``: whether the cookies of a login are
    kept for later runs (and those of earlier runs used).
    """

    def __init__(
        self,
        site: settings.Site,
        *,
        timeout: float = 60.0,
        retries: int = 4,
        pause: float = 0.2,
        user_agent: str | None = None,
        sleep: Callable[[float], None] = time.sleep,
        keep_session: bool = True,
    ) -> None:
        self.site = site
        self.base = site.url.rstrip("/")
        self.timeout = timeout
        self.retries = retries
        self.pause = pause
        self.user_agent = user_agent or USER_AGENT
        self._sleep = sleep
        self.auth = site.auth
        self._basic: str | None = None
        self._credentials: settings.Credentials | None = None
        self.session = settings.session_file(self.base) if keep_session else None
        self.jar = MozillaCookieJar()
        if self.session and self.session.exists():
            self._load(self.session, "the saved session")
        if site.cookiefile:
            self._load(site.cookiefile, "docdb.cookiefile")
        self._opener = build_opener(HTTPCookieProcessor(self.jar), _Redirect)
        self.logged_in = False  # by this client, in this run
        self._login_at = 0.0
        self.requests = 0
        #: Documents that could not be had, by number, and why.
        self.denied: dict[str, str] = {}
        self.warnings: list[str] = []

    # -- where things are

    @property
    def host(self) -> str:
        return urlsplit(self.base).netloc

    def url(self, script: str, **params: Any) -> str:
        """The URL of one of the site's scripts, with ``params`` encoded (None is left out)."""
        wanted = [(k, v) for k, v in params.items() if v is not None]
        url = f"{self.base}/{script}"
        if wanted:
            url += "?" + urlencode(list(_flatten(wanted)), quote_via=quote)
        return url

    def owns(self, url: str) -> bool:
        """Whether ``url`` is on this site's host (and so may be sent the credentials)."""
        mine, theirs = urlsplit(self.base), urlsplit(url)
        return (theirs.scheme, theirs.netloc) == (mine.scheme, mine.netloc)

    def signed_in(self, response: Response) -> bool:
        """Whether a response is the site's own answer, not a step of a login."""
        if not self.owns(response.url) or response.status == 401:
            return False
        path = urlsplit(response.url).path
        return not any(path.startswith(p) for p in auth.LOGIN_PATHS)

    # -- credentials

    def credentials(self) -> settings.Credentials:
        if self._credentials is None:
            self._credentials = self.site.credentials()
            for w in self._credentials.warnings:
                log.warning("%s", w)
                self.warnings.append(w)
        return self._credentials

    def _load(self, path: Path, what: str) -> None:
        try:
            self.jar.load(str(path), ignore_discard=True, ignore_expires=False)
        except (OSError, LoadError) as exc:
            log.warning("%s (%s) could not be read: %s", path, what, exc)

    def save_session(self) -> None:
        """Keep the cookies (those of a login above all) for the next run; only the user may read them."""
        if not self.session:
            return
        self.session.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        handle, temporary = tempfile.mkstemp(prefix=".session.", dir=self.session.parent)
        os.close(handle)
        try:
            os.chmod(temporary, 0o600)
            self.jar.save(temporary, ignore_discard=True, ignore_expires=False)
            os.replace(temporary, self.session)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def forget_session(self) -> bool:
        """Drop the kept cookies (log out here; the site's session may live on until it expires)."""
        self.jar.clear()
        if self.session and self.session.exists():
            self.session.unlink()
            return True
        return False

    # -- one request

    def _open(
        self,
        url: str,
        consume: Callable[[Any], Any] | None = None,
        data: bytes | None = None,
        method: str | None = None,
        extra: dict[str, str] | None = None,
        retries: int | None = None,
    ) -> tuple[Response, Any]:
        """One request, after redirects, with retries for passing failures.

        Returns the response (its body read, unless ``consume`` reads it) and what ``consume`` gave.
        HTTP errors are responses too: the caller decides.
        """
        retries = self.retries if retries is None else retries
        headers = {"User-Agent": self.user_agent, "Accept": "*/*", **(extra or {})}
        if self._basic and self.owns(url):
            headers["Authorization"] = self._basic
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        for attempt in range(retries + 1):
            if self.requests:
                self._sleep(self.pause)
            self.requests += 1
            log.debug("%s %s", method or ("POST" if data is not None else "GET"), url)
            request = Request(url, data=data, headers=headers, method=method)
            request.history = []
            try:
                with self._opener.open(request, timeout=self.timeout) as r:
                    final = Response(r.geturl(), r.status, r.headers, history=list(request.history))
                    if consume is not None and self.signed_in(final) and not _is_page(final, url):
                        return final, consume(r)
                    final.body = r.read()
                    return final, None
            except HTTPError as exc:
                body = b""
                try:
                    body = exc.read()
                except OSError:
                    pass
                final = Response(exc.geturl() or url, exc.code, exc.headers, body, list(request.history))
                if exc.code in RETRY and attempt < retries and not auth.challenge(final):
                    wait = _retry_after(exc, attempt)
                    log.info("%s answered %d; waiting %.1fs", url, exc.code, wait)
                    self._sleep(wait)
                    continue
                return final, None
            except (URLError, TimeoutError, ConnectionError) as exc:
                if attempt == retries:
                    raise DocDBError(f"{url}: {getattr(exc, 'reason', exc)}") from exc
                wait = 2.0**attempt
                log.info("%s: %s; waiting %.1fs", url, exc, wait)
                self._sleep(wait)
        raise AssertionError("unreachable")  # pragma: no cover

    def submit(self, form: forms.Form, data: dict[str, str]) -> Response:
        """Send a form as a browser would (for logging in)."""
        encoded = urlencode(data)
        if form.method == "POST":
            response, _ = self._open(form.action, data=encoded.encode())
        else:
            action = form.action.split("?", 1)[0]
            response, _ = self._open(f"{action}?{encoded}")
        return response

    def request(self, url: str, consume: Callable[[Any], Any] | None = None, *, retries: int | None = None,
                extra: dict[str, str] | None = None) -> tuple[Response, Any]:
        """GET ``url`` of the site; log in if it asks for that, and ask again."""
        response, out = self._open(url, consume, retries=retries, extra=extra)
        if self.signed_in(response) and response.status != 401:
            self._refused(response)
            return response, out
        self.login(response)
        response, out = self._open(url, consume, retries=retries, extra=extra)
        if not self.signed_in(response):
            raise auth.AuthError(f"{url}: still sent to a login ({response.url}) after logging in")
        self._refused(response)
        return response, out

    def _refused(self, response: Response) -> None:
        why = auth.challenge(response)
        if why:
            raise auth.ChallengeError(f"{response.url}: {why}; {auth.challenge_advice(self.base)}")
        if response.status >= 400:
            title = forms.parse(response.text, response.url).title if response.html else ""
            raise DocDBError(f"{response.url}: {response.status}{(' ' + title) if title else ''}", response.status)

    def login(self, response: Response | None = None) -> None:
        """Log in, from the response that asked for it (else from the site's front page)."""
        if self.logged_in and response is not None and time.monotonic() - self._login_at < RELOGIN:
            raise auth.AuthError(f"{self.base}: asks for a login again, just after one ({response.url})")
        if response is None:
            response, _ = self._open(self.url("DocumentDatabase"))
            if self.signed_in(response) and not auth.challenge(response):
                if self.auth not in ("auto", "none", "cookies"):
                    self.jar.clear()  # a fresh login was asked for
                    response, _ = self._open(self.url("DocumentDatabase"))
                if self.signed_in(response) and not auth.challenge(response):
                    self._refused(response)
                    self.logged_in = True
                    return
        why = auth.challenge(response)
        if why:
            raise auth.ChallengeError(f"{response.url}: {why}; {auth.challenge_advice(self.base)}")
        method = self.auth
        if method == "auto":
            method = auth.detect(self, response)
            if method is None:
                title = forms.parse(response.text, response.url).title if response.html else ""
                raise auth.AuthError(
                    f"{self.base} asks for a login this program doesn't know (it went to {response.url}"
                    f"{', ' + repr(title) if title else ''}); sign in with a browser and use its cookies: "
                    f"git config --global docdb.{self.base}.auth cookies (see git docdb check --help)")
            log.info("%s: signing in by %s", self.base, method)
            self.auth = method
        if method == "none":
            raise auth.AuthError(f"{response.url}: the site asks for a login, but docdb.auth is none")
        if method == "cookies":
            raise auth.AuthError(f"{self.base}: the browser's cookies (docdb.cookiefile) don't sign in "
                                 f"(sent to {response.url}); sign in with the browser and export them again")
        if method == "basic":
            creds = self.credentials()
            self._basic = auth.basic_header(creds.username, creds.password)
            check, _ = self._open(self.url("DocumentDatabase"))
            if check.status == 401:
                self._basic = None
                raise auth.AuthError(f"{self.base}: the username and password were refused (HTTP basic)")
        elif method in auth.SSO:
            auth.sso_login(self, auth.SSO[method], response, choice=self.site.idpchoice)
        else:
            raise auth.AuthError(f"{self.base}: no way to sign in by {method!r}")
        self.logged_in = True
        self._login_at = time.monotonic()
        self.save_session()

    # -- the things the site offers

    def xml(self, script: str, **params: Any) -> bytes:
        url = self.url(script, outformat="xml", **params)
        response, _ = self.request(url)
        body = response.body
        if not body.lstrip().startswith(b"<?xml") and b"<docdb" not in body[:2000]:
            title = forms.parse(response.text, response.url).title if response.html else ""
            raise DocDBError(f"{url}: not DocDB's XML ({response.headers.get('Content-Type')}"
                             f"{', ' + repr(title) if title else ''})")
        return body

    def document(self, docid: int, version: int | None = None) -> dict | None:
        """One version of a document (the latest the user may see if not given), or None if it can't be had."""
        body = self.xml("ShowDocument", docid=docid, version=version)
        found = records.documents(body)
        if not found:
            self.denied[str(docid)] = (f"version {version}: " if version else "") + \
                "not there, or not for you (DocDB doesn't say which)"
            return None
        return found[0]

    def search(self, params: dict[str, Any]) -> list[dict]:
        """The documents a search finds, each with its latest version (as the user may see it)."""
        return records.listing(self.xml("Search", **params))

    def topics(self) -> dict[str, dict]:
        """The site's tree of topics, from its list of topics (HTML)."""
        response, _ = self.request(self.url("ListTopics"))
        return records.topic_tree(response.text, response.url)

    def head(self, url: str) -> bool:
        """Whether the site would give ``url`` now (asked for its first byte)."""
        try:
            response, _ = self.request(url, lambda r: True, retries=1, extra=_FIRST_BYTE)
        except DocDBError as exc:
            if exc.status in (401, 403, 404, 410):
                return False
            raise
        return not _retrieve_failed(response)

    def download(self, url: str, target: Path, progress: Callable[[int], None] | None = None) -> int:
        """GET a file of this site into ``target``; return its size.

        The file appears all at once, so there is never a half-written one.  A file of another
        site is refused: the credentials go with the request.  DocDB answers a file it can't give
        with a page of HTML (and 200): that is an error, not the file.
        """
        if not self.owns(url):
            raise DocDBError(f"{url}: not a file of {self.base}")
        target = Path(target)
        target.parent.mkdir(parents=True, exist_ok=True)

        def save(r: Any) -> int:
            size = 0
            handle, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
            try:
                with os.fdopen(handle, "wb") as stream:
                    while chunk := r.read(1 << 20):
                        stream.write(chunk)
                        size += len(chunk)
                        if progress:
                            progress(size)
                os.replace(temporary, target)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
            return size

        response, size = self.request(url, save)
        if size is None:  # a page, not the file
            why = _retrieve_failed(response) or "a page of HTML instead of the file"
            raise DocDBError(f"{url}: {why}")
        return size


def _flatten(pairs):
    for k, v in pairs:
        if isinstance(v, (list, tuple)):
            for x in v:
                yield k, x
        else:
            yield k, v


def _is_page(response: Response, asked: str) -> bool:
    """Whether a response to a file's URL is DocDB's page about the file rather than the file."""
    kind = (response.headers.get("Content-Type") or "").lower()
    name = urlsplit(asked).query
    return "text/html" in kind and not re.search(r"filename=[^&]*\.html?(&|$)", name, re.IGNORECASE)


def _retrieve_failed(response: Response) -> str | None:
    """What DocDB said about a file it could not give (on a page of HTML), or None."""
    if not response.body or not response.html:
        return None
    text = response.text
    if "File Retrieve Results" not in text and "DocDB" not in text and "not authorized" not in text:
        return None
    m = re.search(r"<dl class=\"(?:error|warning)\">(.*?)</dl>", text, re.DOTALL | re.IGNORECASE)
    said = forms.text_of(m.group(1)) if m else ""
    for phrase in ("not authorized", "No appropriate file was found", "does not exist"):
        if phrase.lower() in text.lower():
            said = said or phrase
    return f"DocDB says: {said}" if said else "a page of HTML instead of the file"


def _retry_after(exc: HTTPError, attempt: int) -> float:
    asked = exc.headers.get("Retry-After") if exc.headers else None
    try:
        return max(0.0, float(asked)) if asked is not None else 2.0**attempt
    except ValueError:
        return 2.0**attempt
