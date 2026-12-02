# git-annex-remote-docdb

[DocDB](https://github.com/ericvaandering/DocDB) sites (docs.dunescience.org,
...) as a git-annex special remote, so that a git-annex repository or a
DataLad dataset can hold a site's documents, every version of them, and
their files, and track them as they change.

For now it only *ingests*: it brings things from DocDB into the repository.
It doesn't publish to DocDB.

```
git docdb check https://docs.dunescience.org/cgi-bin/sso/DocumentDatabase      # signs in, says how
git docdb topics https://docs.dunescience.org/cgi-bin/sso                      # the tree of topics
git docdb ingest 'https://docs.dunescience.org/cgi-bin/sso/ListBy?topicid=30' -m "DAQ"
git annex get docs.dunescience.org/doc/12345                                   # or: datalad get ...
git docdb update -m "DocDB, today"                                             # what changed since
```

How-tos: [docs/howtos](docs/howtos/README.md), including
[signing in](docs/howtos/signing-in.md) and
[DocDB in a DataLad dataset](docs/howtos/datalad.md).

## Install

```
uv tool install git+https://github.com/brettviren/git-annex-remote-docdb   # or: pipx install git+https://...
```

This installs two programs, which must be on `PATH`:

- `git-annex-remote-docdb`, the special remote that git-annex runs;
- `git-docdb`, its commands, which are also there as `git docdb`.

It needs git-annex (and DataLad, if you use datasets). It uses only the
standard library besides `annexremote` and `click`.

## What it asks DocDB

DocDB has no API, but two of its scripts answer in XML when asked with
`outformat=xml`: `ShowDocument` (one version of a document, all there is to
say of it) and `Search` (the documents that match, each with its latest
version and that version's date). Only the tree of topics is read from HTML
(`ListTopics`). DocDB's pages and XML have changed little in many years, so
this should work for any DocDB site.

## What to ingest

A URL of a site's page selects documents:

| URL | selects |
|---|---|
| `ShowDocument?docid=N` (`&version=V`) | the document |
| `ListBy?topicid=N` | the documents of the topic and of the topics below it (`--no-subtopics`: only it) |
| `ListBy?eventid=N`, `DisplayMeeting?conferenceid=N` | the documents of an event |
| `ListBy?eventgroupid=N` | those of the events of a group |
| `ListBy?authorid=N`, `ListBy?typeid=N` | those of an author, of a document type |
| `Search?...` | what the search finds |
| `DocumentDatabase` with `--since DAY` | every document changed since then |

`--since` and `--until` bound any of them by the date of the documents'
versions, and `--limit N` takes the N most recently changed.

## What goes where

One site's tree, below its host name:

```
docs.dunescience.org/
  index.html                      the topics, and the documents here
  taxonomy.json                   the site's topics (and events, types) as far as seen
  selections.json                 the URLs ingested, with their options and what each found
  topic/30/index.html             a topic: those below it, and its documents here
  doc/12345/document.json         the document: each version seen, as DocDB's XML gives it
  doc/12345/index.html
  doc/12345/v4/slides.pdf         the files of version 4 (annexed)
  doc/12345/v3/slides.pdf         ... and of version 3, if it was seen
```

**Versions are directories.** DocDB numbers the versions of a document, and
each version has its own files, which DocDB keeps. A new version adds a
directory; nothing is replaced. `--versions all` takes every version of a
document, not only its latest.

**Changes are found from the listing.** A search gives each document's
latest version and that version's date, which DocDB changes when the
version's information is edited. A document is fetched only if that differs
from what `document.json` has, so asking again (`git docdb update`, or the
same `ingest`) costs one request per selection, plus one per changed
document. `git log` shows what changed and when it was seen.

**Files are annexed.** DocDB gives no checksum, so a file is either

- *registered* (`--files register`, the default): annexed with a key made
  from its URL, which names the document, version and file, and nothing is
  downloaded. git-annex (10.2024 and later) makes these `VURL` keys: the
  content's checksum is recorded when it is first got, and later copies are
  checked against it;
- *downloaded* now (`--files download`): got once, and keyed by its content;
- left out (`--files none`); `--type pdf` takes only some kinds.

`git annex get` (or `datalad get`) downloads them through the site's remote.

**Records and pages are text in git** (never annexed, whatever
`annex.largefiles` says). The HTML links to what is in the repository by
relative paths, and to the site for anything that isn't. Open
`docs.dunescience.org/index.html` in a browser. `git docdb html` remakes
every page from the JSON.

Nothing is committed unless you give `-m`; otherwise the changes are staged
for `git commit` or `datalad save`. In a dataset, the following also records
how the files came to be:

```
datalad run -m "DAQ documents" git docdb ingest 'https://docs.dunescience.org/cgi-bin/sso/ListBy?topicid=30'
```

## The remote

`ingest` makes one special remote per site if there isn't one yet, named
`docdb-<host>` (`docdb-dunescience`), like this:

```
git annex initremote docdb-dunescience type=external externaltype=docdb \
    encryption=none autoenable=true url=https://docs.dunescience.org/cgi-bin/sso
```

It is read-only. It claims its site's file URLs (`RetrieveFile?...`) and
downloads them signed in as you. Because of `autoenable=true`, a clone of the
repository enables it by itself, so `get` works there too, provided
`git-annex-remote-docdb` is installed and the person can sign in.

## Signing in

DocDB sites put different logins in front of DocDB, so how to sign in is
found out from what the site does (or set with `docdb.auth`):

- `none`: public (`cgi-bin/public` of many sites);
- `basic`: a username and password by HTTP (`cgi-bin/private`);
- `fnal-services`: Fermilab single sign-on with a services account, as
  docs.dunescience.org's `cgi-bin/sso` has. The identity provider's pages
  are answered as a person would: the choice "Services Username and
  Password" (`docdb.idpchoice` chooses another), then the username and
  password, then the SAML response passed back to the site;
- `cookies`: the cookies of a browser that signed in (`docdb.cookiefile`, a
  `cookies.txt`), for any login this program can't do.

Settings are per user, in git config, for a site or a whole host:

```
git config --global docdb.https://docs.dunescience.org.username jdoe
git config --global docdb.https://docs.dunescience.org.passwordcommand pass
git config --global docdb.https://docs.dunescience.org.passwordid fnal/services
git config --global docdb.https://docs.dunescience.org.useragent curl/8.5.0     # Cloudflare (see below)
git docdb check https://docs.dunescience.org/cgi-bin/sso
```

The password, first found wins:

1. `$DOCDB_PASSWORD_<HOST>`, for example `DOCDB_PASSWORD_DOCS_DUNESCIENCE_ORG`;
2. `docdb.passwordcommand` (plus `docdb.passwordid` as its argument): the
   first line of its output. **Recommended**, with `pass`: the password is
   never written down in the clear. A line `login: NAME` in its output gives
   the username, if none is set;
3. `docdb.passwordfile`: its first line. You're warned if the file is more
   open than mode 600.

The password is looked up only when the site asks for a login, and never
printed. The session cookie a login gives is kept in
`~/.local/state/git-annex-remote-docdb/sessions/HOST.cookies` (mode 600), so
the special remote, which git-annex starts for each command, doesn't log in
each time. `git docdb logout URL` forgets it.

**Checks for a person.** A captcha on the login page, a gateway's "Just a
moment..." (Cloudflare), or a second factor can't be answered by a program.
They are recognized and reported, not tried around. docs.dunescience.org is
behind Cloudflare, which (as for Fermilab's Indico) refuses user agents it
doesn't know: `docdb.useragent curl/8.5.0` gets through to the login. If
the site still asks, sign in with a browser, export its cookies for the
site, and set `docdb.auth cookies`, `docdb.cookiefile` and
`docdb.useragent` (the browser's: a gateway ties its clearance to it). See
[signing in](docs/howtos/signing-in.md).

Other settings:

- `docdb.pause`: seconds between requests (default 0.2);
- `docdb.shareprotected`: get documents that are not public in shared
  datasets too (see below).

## Shared datasets

On a computer with several users, one dataset of a site can serve them all,
so each file is downloaded and stored once:

```
git docdb share /srv/datalad/docdb/dune                    # a dataset shared by a group
git docdb clone /srv/datalad/docdb/dune ~/docdb/dune       # yours: an ephemeral DataLad clone using its annex
```

What is got in a shared dataset or clone, the group can read. So the remote
refuses there a file of a document that isn't public on the site, unless
`docdb.shareprotected` is true for the site.

## Not (yet) done

- **Publishing to DocDB.** DocDB has an XML upload, but git-annex's
  export interface for external remotes is still a draft.
- **Other single sign-ons.** A new identity provider that asks only for a
  username and password is a new entry in `auth.SSO`; one with a second
  factor needs `docdb.auth cookies`.
- **Event groups' and authors' names.** They are in `document.json` as
  the documents give them; only topics are listed whole.

## Development

```
uv sync
uv run pytest     # a fake DocDB behind a fake single sign-on on localhost, real git-annex repositories
```
