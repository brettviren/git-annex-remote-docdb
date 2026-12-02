# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The commands: ``git-annex-remote-docdb`` and its other name, ``git docdb``.

Run by git-annex, with no arguments and the protocol on its standard input,
``git-annex-remote-docdb`` is the special remote.  Otherwise it is a
program with commands, as ``git docdb`` always is.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import click

from . import __version__


def main() -> None:
    if len(sys.argv) == 1 and not sys.stdin.isatty():
        from .remote import main as remote
        remote()
        return
    cli(prog_name="git-annex-remote-docdb")


def git_docdb() -> None:
    cli(prog_name="git docdb")


def _fail(exc: Exception) -> None:
    raise click.ClickException(str(exc))


def _errors():
    from .auth import AuthError
    from .client import DocDBError
    from .ingest import IngestError
    from .repo import RepoError
    from .settings import SettingsError
    return (IngestError, RepoError, SettingsError, AuthError, DocDBError)


SIGNING_IN = """\b
How to sign in is found out from the site (or set: docdb.auth none, basic,
fnal-services or cookies).  Settings are git config, per site or per host:
  git config --global docdb.https://docs.dunescience.org.username jdoe
  git config --global docdb.https://docs.dunescience.org.passwordcommand pass
  git config --global docdb.https://docs.dunescience.org.passwordid fnal/services
The password, first found wins:
  $DOCDB_PASSWORD_<HOST> (such as DOCDB_PASSWORD_DOCS_DUNESCIENCE_ORG);
  docdb.passwordcommand (+ passwordid): its first line of output (recommended, with pass);
  docdb.passwordfile: its first line (keep it chmod 600).
The username: --user, $DOCDB_USER_<HOST>, docdb.username, or a line
"login: NAME" in the output of docdb.passwordcommand.
If the site wants a person (a captcha, a "verify you are human" page) or a
second factor, sign in with a browser and give its cookies instead:
  git config --global docdb.<url>.auth cookies
  git config --global docdb.<url>.cookiefile ~/cookies-dunescience.txt
  git config --global docdb.<url>.useragent "the browser's user agent"
"""


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__)
@click.option("-v", "--verbose", count=True, help="Say more (-vv: every request).")
def cli(verbose: int) -> None:
    """DocDB sites in a git-annex repository (or DataLad dataset).

    `ingest` brings documents of a site into the repository: their records as
    JSON (every version seen), pages to browse them as HTML, and their files
    annexed, to be got with `git annex get` (or `datalad get`) from the site's
    special remote.
    """
    logging.basicConfig(level=(logging.WARNING, logging.INFO, logging.DEBUG)[min(verbose, 2)],
                        format="%(levelname)s: %(message)s")


def _ingest_options(f):
    for option in reversed([
        click.option("-C", "where", type=click.Path(file_okay=False, path_type=Path), default=".",
                     help="The repository (default: the one here)."),
        click.option("--prefix", help="Where in the repository the site's tree goes (default: the site's host)."),
        click.option("--remote", help="The name of the site's special remote (default: docdb-HOST; made if missing)."),
        click.option("--versions", type=click.Choice(["latest", "all"]), default="latest", show_default=True,
                     help="Each document's latest version only, or every version."),
        click.option("--files", type=click.Choice(["register", "download", "none"]), default="register",
                     show_default=True,
                     help="register: annex the files by URL, download nothing; download: get them now "
                          "(keys from their content); none: leave them out."),
        click.option("--type", "types", multiple=True, help="Only files of this kind: an extension (pdf). Repeatable."),
        click.option("--user", help="The username (else docdb.username ...; see `git docdb check --help`)."),
        click.option("-n", "--dry-run", is_flag=True, help="Ask the site, say what would change, change nothing."),
        click.option("-m", "--message", help="Commit with this message (else the changes are only staged)."),
    ]):
        f = option(f)
    return f


def _report(reports, message, where, dry_run):
    for r in reports:
        click.echo(("(dry run) " if dry_run else "") + r.summary())
        for w in r.warnings:
            click.echo(f"warning: {w}", err=True)
    if message and not dry_run:
        from . import repo
        if repo.commit(repo.toplevel(where), message):
            click.echo("committed")
    elif not dry_run:
        click.echo("staged; commit with git commit, or datalad save")


@cli.command()
@click.argument("urls", nargs=-1, required=True)
@_ingest_options
@click.option("--since", type=click.DateTime(["%Y-%m-%d"]), help="Only documents changed from this day on.")
@click.option("--until", type=click.DateTime(["%Y-%m-%d"]), help="Only documents changed until this day.")
@click.option("--subtopics/--no-subtopics", default=True, show_default=True,
              help="For a topic: also the topics below it.")
@click.option("--limit", type=int, help="At most this many documents per URL (the most recently changed).")
def ingest(urls, where, prefix, remote, versions, files, types, user, dry_run, message, since, until,
           subtopics, limit):
    """Bring the documents DocDB URLs select into the repository.

    A URL of a document takes the document; of a topic (ListBy?topicid=N),
    its documents and those of the topics below it; of an event, event
    group, author or document type, theirs; of a search, what it finds.  A
    document is fetched only if it has a version (or a change) not seen yet.
    Files are registered, not downloaded, unless --files download: get them
    with `git annex get`.

    \b
      git docdb ingest 'https://docs.dunescience.org/cgi-bin/sso/ShowDocument?docid=1234'
      git docdb ingest 'https://docs.dunescience.org/cgi-bin/sso/ListBy?topicid=30' -m "DAQ topic"
      git docdb ingest --since 2026-11-01 https://docs.dunescience.org/cgi-bin/sso/DocumentDatabase
    """
    from .ingest import Options, ingest as run
    options = Options(prefix=prefix, remote=remote, since=since and since.date(), until=until and until.date(),
                      subtopics=subtopics, versions=versions, files=files,
                      types=tuple(t.lstrip(".") for t in types), limit=limit, user=user, dry_run=dry_run)
    try:
        reports = run(where, list(urls), options, progress=lambda m: click.echo(m, err=True))
        _report(reports, message, where, dry_run)
    except _errors() as exc:
        _fail(exc)


@cli.command()
@click.argument("prefixes", nargs=-1)
@_ingest_options
def update(prefixes, where, prefix, remote, versions, files, types, user, dry_run, message):
    """Ask the site again for everything ingested before, and bring in what changed.

    Each URL ingested before (kept in PREFIX/selections.json) is asked again,
    with the options it had (--since, --no-subtopics ...).  PREFIXES are the
    trees (such as docs.dunescience.org); default: every one there is.
    """
    from .ingest import IngestError, Options, update as run
    if prefix:
        raise click.UsageError("give the trees as PREFIXES")
    options = Options(remote=remote, versions=versions, files=files, types=tuple(t.lstrip(".") for t in types),
                      user=user, dry_run=dry_run)
    try:
        reports = run(where, list(prefixes), options, progress=lambda m: click.echo(m, err=True))
        _report(reports, message, where, dry_run)
    except (IngestError, *_errors()) as exc:
        _fail(exc)


@cli.command()
@click.argument("prefixes", nargs=-1)
@click.option("-C", "where", type=click.Path(file_okay=False, path_type=Path), default=".",
              help="The repository (default: the one here).")
def html(prefixes, where):
    """Make the HTML pages of the sites' trees again, from their JSON.

    PREFIXES are the trees (such as docs.dunescience.org); default: every one there is.
    """
    from .ingest import rerender
    try:
        written = rerender(where, list(prefixes))
    except _errors() as exc:
        _fail(exc)
    click.echo(f"{len(written)} pages written")


def _site(url, user=None, auth=None):
    from . import settings
    return settings.site(url, username=user, auth=auth)


@cli.command(epilog=SIGNING_IN)
@click.argument("url")
@click.option("--user", help="The username to try.")
@click.option("--auth", "how", type=click.Choice(["auto", "none", "basic", "fnal-services", "cookies"]),
              help="How to sign in, in place of docdb.auth.")
@click.option("--login", "fresh", is_flag=True, help="Log in anew even if a kept session still works.")
def check(url, user, how, fresh):
    """Whether a site answers, how it is signed in to, and whether that works.

    The session a login gives is kept (in ~/.local/state/git-annex-remote-docdb,
    readable by you only) for later commands and the special remote.
    """
    from . import settings
    try:
        site = _site(url, user, how)
    except _errors() as exc:
        _fail(exc)
    click.echo(f"site: {site.url}")
    click.echo(f"sign in by: {site.auth}" + (" (found out from the site)" if site.auth == "auto" else ""))
    if site.username:
        click.echo(f"username: {site.username}")
    if site.cookiefile:
        click.echo(f"browser cookies: {site.cookiefile}")
    if site.user_agent:
        click.echo(f"user agent: {site.user_agent}")
    from datetime import date
    from .ingest import _dates
    client = site.client(retries=1)
    kept = bool(client.session and client.session.exists())
    try:
        if fresh:
            client.forget_session()
            kept = False
        client.login()
        if client.auth != site.auth:
            click.echo(f"the site asks for: {client.auth}")
        if client._credentials:
            click.echo(f"password: {settings.mask(client._credentials.password)} from {client._credentials.source}")
        for w in client.warnings:
            click.echo(f"warning: {w}", err=True)
        client.search(dict(_dates(date(2100, 1, 1), None)))  # finds nothing: is DocDB's XML there?
    except _errors() as exc:
        _fail(exc)
    if client.logged_in:
        client.save_session()
    if client.auth not in ("none", "auto"):
        click.echo(f"answers; signed in ({client.auth}); session kept in {client.session}")
    elif kept:
        click.echo(f"answers, with the session kept in {client.session} (--login to log in anew)")
    else:
        click.echo("answers; no login needed")


@cli.command()
@click.argument("url")
def logout(url):
    """Forget the session kept for a site's host (the next request logs in again)."""
    try:
        client = _site(url).client()
    except _errors() as exc:
        _fail(exc)
    click.echo(f"forgot {client.session}" if client.forget_session() else "no session kept")


@cli.command()
@click.argument("url")
@click.option("--user", help="The username, if a login is needed.")
@click.option("--json", "as_json", is_flag=True, help="As JSON: {id: {id, name, parentid}}.")
def topics(url, user, as_json):
    """The site's tree of topics, to choose what to ingest (ListBy?topicid=N)."""
    from . import records
    try:
        client = _site(url, user).client()
        found = client.topics()
    except (*_errors(), records.RecordError) as exc:
        _fail(exc)
    if client.logged_in:
        client.save_session()
    if as_json:
        import json
        click.echo(json.dumps(found, indent=2, ensure_ascii=False))
        return
    children: dict = {}
    for t in found.values():
        children.setdefault(t.get("parentid"), []).append(t)

    def show(parent, depth):
        for t in sorted(children.get(parent, ()), key=lambda t: t.get("name", "")):
            click.echo(f"{'  ' * depth}{t['id']:>5}  {t.get('name', '')}")
            show(t["id"], depth + 1)

    show(None, 0)
    click.echo(f"ingest one with: git docdb ingest '{client.base}/ListBy?topicid=N'", err=True)


@cli.command()
@click.option("-C", "where", type=click.Path(file_okay=False, path_type=Path), default=".",
              help="The repository (default: the one here).")
def remotes(where):
    """The DocDB remotes of the repository, and their sites."""
    from . import repo
    try:
        found = repo.remotes(repo.toplevel(where))
    except repo.RepoError as exc:
        _fail(exc)
    for r in found:
        click.echo(f"{r.name}\t{r.url}\t{'enabled' if r.enabled else 'not enabled here'}\t{r.uuid}")


@cli.command("share")
@click.argument("path", type=click.Path(file_okay=False, path_type=Path))
@click.option("--group", help="The Unix group to share with (default: the group of PATH's directory).")
def share_(path, group):
    """Make PATH a dataset shared by a group of users of this computer.

    PATH is made a DataLad dataset (or a git-annex repository, without DataLad)
    if it is not a repository yet; an existing one is kept.  It gets
    core.sharedRepository=group, and everything in it the group and the
    owner's permissions, with directories passing the group on.  Users then
    make their own clones with `git docdb clone PATH`, and whatever any of
    them gets is stored once, here.  Files of documents that are not public
    on the site are refused there (see docdb.shareprotected).
    """
    from .repo import RepoError
    from .share import ShareError, share
    try:
        found = share(path, group)
    except (ShareError, RepoError, OSError) as exc:
        _fail(exc)
    for line in found.done or ["already shared; nothing to do"]:
        click.echo(line)
    click.echo(f"{found.path}: shared with the group {found.group}; clone it with: git docdb clone {found.path}")


@cli.command("clone")
@click.argument("source", type=click.Path(file_okay=False, path_type=Path))
@click.argument("path", type=click.Path(file_okay=False, path_type=Path), required=False)
@click.option("-d", "--dataset", type=click.Path(file_okay=False, path_type=Path),
              help="Make the clone a subdataset of this dataset.")
def clone_(source, path, dataset):
    """Make your own clone of a shared dataset (see `git docdb share`).

    The clone's annex is the shared dataset's: what you get is stored once,
    there, and can be read by the group.  Don't drop files in it: that
    removes them for everyone.  PATH defaults to SOURCE's name.
    """
    from .repo import RepoError
    from .share import ShareError, clone
    try:
        found = clone(source, path, dataset)
    except (ShareError, RepoError, OSError) as exc:
        _fail(exc)
    for line in found.done:
        click.echo(line)
    click.echo(f"{found.path}: get files with datalad get; take what others ingested with "
               f"datalad update --how merge")
