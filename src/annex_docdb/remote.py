# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The special remote: a DocDB site, read only.

Made with::

    git annex initremote docdb-dunescience type=external externaltype=docdb \\
        encryption=none autoenable=true url=https://docs.dunescience.org/cgi-bin/sso

(``git docdb ingest`` does this for a site that has none).  It claims the
URLs of its site's files (``RetrieveFile?docid=..&version=..&filename=..``),
so ``git annex addurl`` and ``registerurl`` record them as on this remote,
and it downloads them signed in as the user (see :mod:`.settings` and
:mod:`.auth`).  It can store and remove nothing: what is on the site is put
there by people, through the site.

A file's URL names the document, the version and the file, and DocDB never
changes the files of a version once others can see it (a change is a new
version), so a URL that still gives a file is taken as still having it.

Where what is got may be read by others (a shared dataset, or a shared
clone of one: see :mod:`.share`), a file of a document that is not public on
the site is refused, unless ``docdb.shareprotected`` is true for the site:
one user's login is not to open a document to everyone in the group.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from annexremote import Master, RemoteError, SpecialRemote

from . import auth, settings, share
from .client import DocDBError

#: What makes a URL one of a site's files: the script, and the document and version it names.
_FILE = re.compile(r"/RetrieveFile$")


def file_of(base: str, url: str) -> tuple[int, int | None] | None:
    """The document and version a file URL of the site names, or None if it is not one."""
    mine, theirs = urlsplit(base), urlsplit(url)
    if (theirs.scheme, theirs.netloc) != (mine.scheme, mine.netloc):
        return None
    if theirs.path.rsplit("/", 1)[0] != mine.path.rstrip("/") or not _FILE.search(theirs.path):
        return None
    query = parse_qs(theirs.query)
    try:
        docid = int(query["docid"][0])
        version = int(query["version"][0]) if "version" in query else None
    except (KeyError, ValueError):
        return None
    return docid, version


class DocDBRemote(SpecialRemote):

    def __init__(self, annex):
        super().__init__(annex)
        self.base: str | None = None
        self._client = None
        self._exposure: str | None | bool = False  # not yet asked
        self._public: dict[tuple[int, int | None], bool] = {}
        self.configs = {"url": "the DocDB site: the URL of its scripts, such as "
                               "https://docs.dunescience.org/cgi-bin/sso"}

    # -- set up

    def initremote(self):
        url = self.annex.getconfig("url")
        if not url:
            raise RemoteError("give url=, the DocDB site (such as url=https://docs.dunescience.org/cgi-bin/sso)")
        try:
            self.annex.setconfig("url", settings.normalize(url))
        except settings.SettingsError as exc:
            raise RemoteError(str(exc)) from exc

    def prepare(self):
        url = self.annex.getconfig("url")
        if not url:
            raise RemoteError("this remote has no url= (the DocDB site)")
        self.base = settings.normalize(url)

    def client(self):
        """The client: its settings looked up only when something must be fetched."""
        if self._client is None:
            try:
                site = settings.site(self.base)
            except settings.SettingsError as exc:
                raise RemoteError(str(exc)) from exc
            self.annex.debug(f"{self.base}: sign in by {site.auth}, user agent {site.user_agent or 'default'}")
            self._client = site.client()
        return self._client

    def _say(self, message: str) -> None:
        try:
            self.annex.info(message)
        except Exception:  # an old git-annex without INFO
            self.annex.debug(message)

    # -- what it holds

    def claimurl(self, url):
        return self.base is not None and file_of(self.base, url) is not None

    def checkurl(self, url):
        # A file URL comes from the site's own record of the document: it is taken as good without a
        # request (an ingest registers many), and its size is not known until it is got.
        return self.base is not None and file_of(self.base, url) is not None

    def urls(self, key) -> list[str]:
        return self.annex.geturls(key, self.base + "/") if self.base else []

    def getavailability(self):
        return "global"

    def checkpresent(self, key):
        try:
            return any(self.client().head(url) for url in self.urls(key))
        except (DocDBError, auth.AuthError, settings.SettingsError) as exc:
            raise RemoteError(str(exc)) from exc

    # -- moving content

    def transfer_retrieve(self, key, filename):
        urls = self.urls(key)
        if not urls:
            raise RemoteError(f"no URL of {self.base} is recorded for {key}")
        errors = []
        try:
            self._guard(key, urls)
            for url in urls:
                try:
                    self.client().download(url, Path(filename), progress=self.annex.progress)
                    return
                except DocDBError as exc:
                    errors.append(str(exc))
        except (auth.AuthError, settings.SettingsError) as exc:
            raise RemoteError(str(exc)) from exc
        raise RemoteError("; ".join(errors))

    def _guard(self, key, urls) -> None:
        """Refuse a file of a document that isn't public where others would be able to read it."""
        if self._exposure is False:
            try:
                self._exposure = share.exposure()
            except share.ShareError:
                self._exposure = None
        if not self._exposure:
            return
        if settings.truthy(settings.git_config("shareprotected", self.base)):
            return
        for url in urls:
            which = file_of(self.base, url)
            if which is None:
                continue
            if which not in self._public:
                try:
                    rev = self.client().document(*which)
                except DocDBError as exc:
                    raise RemoteError(f"cannot tell whether {key} is public: {exc}") from exc
                groups = {g.get("name", "").lower() for g in (rev or {}).get("viewgroups") or ()}
                self._public[which] = "public" in groups
            if self._public[which]:
                return
        raise RemoteError(
            f"{urls[0]} is not public on the site, and what is got here others may read "
            f"({self._exposure}); get it in a dataset of your own, or, if the group may see it, "
            f"git config --global docdb.{self.base}.shareprotected true")

    def transfer_store(self, key, filename):
        raise RemoteError("a DocDB site is read only here: upload through the site")

    def remove(self, key):
        raise RemoteError("a DocDB site is read only here: remove through the site")


def main() -> None:
    master = Master()
    master.LinkRemote(DocDBRemote(master))
    master.Listen()
