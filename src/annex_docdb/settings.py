# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The settings of one DocDB site, from git config, and how to sign in to it.

Settings are per user, never in the repository's shared state: a password
must not go into the git-annex branch, where every clone would see it.  They
are read with ``git config --get-urlmatch``, so they can be given for one
site (or for every site on a host), as git's ``http.<url>.*`` settings are::

    [docdb "https://docs.dunescience.org"]
        username = jdoe
        passwordcommand = pass
        passwordid = gov/fnal/services/jdoe

**The site.**  A DocDB site is named by the URL of the directory its
scripts are in: ``https://docs.dunescience.org/cgi-bin/sso`` (whose
``ShowDocument``, ``Search`` ... are below it).  One host may have several:
``cgi-bin/sso`` signed in by single sign-on, ``cgi-bin/private`` by a group
password, ``cgi-bin/public`` with none.

**How to sign in** (``docdb.auth``), by default found out from what the
site does when asked without credentials (see :mod:`.auth`):

- ``none``: everything wanted is public;
- ``basic``: HTTP basic authentication (``cgi-bin/private`` of many sites);
- ``fnal-services``: Fermilab single sign-on with a services account
  (username and password), the default choice of Fermilab's identity
  provider;
- ``cookies``: no login here; the cookies of a browser that signed in are
  used (``docdb.cookiefile``, a ``cookies.txt`` file).  The way around a
  login this program can't do, such as one that asks a person to prove they
  are one.

**The password**, first found wins:

1. ``$DOCDB_PASSWORD_<HOST>``, the host in upper case with every other
   character ``_`` (``DOCDB_PASSWORD_DOCS_DUNESCIENCE_ORG``);
2. ``docdb.passwordcommand``: a program whose first line of output is the
   password, given ``docdb.passwordid`` as its argument when that is set.
   This is the recommended way, with ``pass``: the password is never written
   down in the clear;
3. ``docdb.passwordfile``: a file whose first line is the password.  A
   warning is given if anyone but its owner may read it.

**The username**, first found wins: ``--user`` (where a command has it),
``$DOCDB_USER_<HOST>``, ``docdb.username``, then a line ``login: NAME``
(or ``user:``, ``username:``) in the output of ``docdb.passwordcommand``, as
``pass`` entries often have.

A password is looked up only when the site asks for a login, and is never
printed or logged; :func:`mask` is for showing one.  What a login gives (a
session cookie) is kept in a file only its owner may read (see
:func:`session_file`), so that the special remote, which git-annex starts
anew for every command, need not log in each time.
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

#: The ways of signing in to a site (``docdb.auth``); ``auto`` finds out.
AUTHS = ("auto", "none", "basic", "fnal-services", "cookies")

#: The names DocDB's scripts have: what follows a site's URL in the URLs of its pages.
SCRIPTS = ("DocumentDatabase", "ShowDocument", "RetrieveFile", "ListBy", "Search", "SearchForm",
           "ListTopics", "ListAuthors", "ListTypes", "ListKeywords", "ListGroups", "ListEventsBy",
           "ListAllMeetings", "DisplayMeeting", "ShowCalendar", "XSearch", "ShowTalkNote")


class SettingsError(Exception):
    """A setting is wrong, or a credential could not be had."""


@dataclass
class Credentials:
    username: str
    password: str
    #: Where the password came from, for people: never the password itself.
    source: str
    warnings: tuple[str, ...] = ()


@dataclass
class Site:
    url: str
    auth: str = "auto"
    username: str | None = None
    user_agent: str | None = None
    pause: float | None = None
    cookiefile: Path | None = None
    #: For a single sign-on with a choice of identity providers: which to choose.
    idpchoice: str | None = None
    cwd: Path | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def host(self) -> str:
        return urlsplit(self.url).netloc

    def credentials(self, need_password: bool = True) -> Credentials:
        """The username and password; looked up only now, when the site asks for a login."""
        return credentials(self, need_password)

    def client(self, **options):
        from .client import Client
        extra = {k: v for k, v in (("user_agent", self.user_agent), ("pause", self.pause)) if v is not None}
        return Client(self, **extra, **options)


def normalize(url: str) -> str:
    """The site's URL: scheme, host and the directory of its scripts, without a trailing slash.

    The URL of any page of the site will do: the script's name (``ShowDocument`` ...) and the
    query are dropped.
    """
    parts = urlsplit(url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SettingsError(f"not the URL of a site: {url!r}")
    path = parts.path.rstrip("/")
    last = path.rsplit("/", 1)[-1]
    if last in SCRIPTS:
        path = path[: -len(last)].rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}"


def host_name(url: str) -> str:
    return re.sub(r"[^A-Z0-9]", "_", (urlsplit(url).hostname or "").upper())


def git_config(key: str, url: str, cwd: Path | None = None) -> str | None:
    """``docdb.KEY`` as it applies to ``url``, from every git config there is."""
    done = subprocess.run(
        ["git", "config", "--get-urlmatch", f"docdb.{key}", url],
        cwd=cwd, capture_output=True, text=True, check=False,
    )
    value = done.stdout.strip()
    return value or None


def truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in ("true", "yes", "on", "1")


def site(url: str, cwd: Path | None = None, username: str | None = None, auth: str | None = None) -> Site:
    """The settings of the site at ``url`` (credentials are looked up later, when needed)."""
    url = normalize(url)
    found = Site(url, cwd=cwd, user_agent=git_config("useragent", url, cwd),
                 idpchoice=git_config("idpchoice", url, cwd))
    found.auth = (auth or git_config("auth", url, cwd) or "auto").strip().lower()
    if found.auth not in AUTHS:
        raise SettingsError(f"docdb.auth for {url}: {found.auth!r} is not one of {', '.join(AUTHS)}")
    pause = git_config("pause", url, cwd)
    if pause is not None:
        try:
            found.pause = float(pause)
        except ValueError as exc:
            raise SettingsError(f"docdb.pause for {url}: not a number of seconds: {pause!r}") from exc
    cookies = git_config("cookiefile", url, cwd)
    if cookies:
        found.cookiefile = Path(cookies).expanduser()
    found.username = (username or os.environ.get("DOCDB_USER_" + host_name(url))
                      or git_config("username", url, cwd))
    return found


_LOGIN_LINE = re.compile(r"^\s*(?:login|user|username)\s*:\s*(\S.*?)\s*$", re.IGNORECASE)


def credentials(site: Site, need_password: bool = True) -> Credentials:
    url, cwd = site.url, site.cwd
    name = "DOCDB_PASSWORD_" + host_name(url)
    password, source, warnings, found_user = None, "none", (), None
    if os.environ.get(name):
        password, source = os.environ[name], f"${name}"
    elif command := git_config("passwordcommand", url, cwd):
        argv = shlex.split(command)
        ident = git_config("passwordid", url, cwd)
        if ident:
            argv.append(ident)
        shown = " ".join(argv)
        try:
            done = subprocess.run(argv, capture_output=True, text=True, check=False)
        except OSError as exc:
            raise SettingsError(f"docdb.passwordcommand for {url}: cannot run {shown}: {exc}") from exc
        if done.returncode != 0:
            detail = done.stderr.strip().splitlines()[-1:] or [f"exit status {done.returncode}"]
            raise SettingsError(f"docdb.passwordcommand for {url}: {shown}: {detail[0]}")
        lines = done.stdout.split("\n")
        password = lines[0].strip()
        if not password:
            raise SettingsError(f"docdb.passwordcommand for {url}: {shown}: the first line is empty")
        found_user = next((m.group(1) for line in lines[1:] if (m := _LOGIN_LINE.match(line))), None)
        source = f"the command {shown}"
    elif path := git_config("passwordfile", url, cwd):
        file = Path(path).expanduser()
        try:
            password = file.read_text(encoding="utf-8").partition("\n")[0].strip()
            mode = stat.S_IMODE(file.stat().st_mode)
        except OSError as exc:
            raise SettingsError(f"docdb.passwordfile for {url}: {exc}") from exc
        if not password:
            raise SettingsError(f"docdb.passwordfile for {url}: {file}: the first line is empty")
        if mode & 0o077:
            warnings = (f"{file} may be read by others (mode {mode:03o}); chmod 600 it, "
                        "or better keep the password in pass and set docdb.passwordcommand",)
        source = f"the file {file}"
    username = site.username or found_user
    if need_password and not password:
        raise SettingsError(
            f"{url} asks for a login, and no password is set; e.g. "
            f"git config --global docdb.{url}.passwordcommand pass; "
            f"git config --global docdb.{url}.passwordid PASS-NAME (see git docdb check --help)")
    if need_password and not username:
        raise SettingsError(f"{url} asks for a login: give the username, e.g. "
                            f"git config --global docdb.{url}.username NAME")
    return Credentials(username or "", password or "", source, warnings)


def mask(secret: str | None) -> str:
    """A secret as it may be shown: its length, not its value."""
    return "(none)" if not secret else f"…({len(secret)} characters)"


def state_dir() -> Path:
    """Where this program keeps what it must remember between runs, per user."""
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "git-annex-remote-docdb"


def session_file(url: str) -> Path:
    """The cookies a login gave for the site's host, kept for later runs (mode 600)."""
    host = re.sub(r"[^A-Za-z0-9._-]", "_", urlsplit(url).netloc)
    return state_dir() / "sessions" / f"{host}.cookies"
