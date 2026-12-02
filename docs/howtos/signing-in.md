# Signing in to a DocDB site

## docs.dunescience.org (Fermilab services account)

DUNE's DocDB at `https://docs.dunescience.org/cgi-bin/sso/` sends you to
Fermilab's identity provider, which asks how to sign in ("a. Services
Username and Password" is the default) and then for your services username
and password.

1. Keep the password in `pass` (or any program that prints it):

   ```
   pass insert fnal/services          # first line: the password; you may add a line "login: jdoe"
   ```

2. Tell git-annex-remote-docdb where it is. These settings are for every
   DocDB on the host:

   ```
   git config --global docdb.https://docs.dunescience.org.passwordcommand pass
   git config --global docdb.https://docs.dunescience.org.passwordid fnal/services
   git config --global docdb.https://docs.dunescience.org.username jdoe     # unless pass has "login: jdoe"
   git config --global docdb.https://docs.dunescience.org.useragent curl/8.5.0
   ```

   The last is for the gateway in front of the site: Cloudflare there
   refuses user agents it doesn't know (git-annex-remote-docdb's own among
   them) with a check for a person, and lets `curl/8.5.0` through to the
   login, as it does for Fermilab's Indico.

3. Check:

   ```
   git docdb check https://docs.dunescience.org/cgi-bin/sso/DocumentDatabase
   ```

   It says how the site is signed in to (`fnal-services`), where the
   password came from (never the password), and where the session is kept.
   `--login` logs in anew even if a kept session works.

Without `pass`: `export DOCDB_PASSWORD_DOCS_DUNESCIENCE_ORG=...` for a
session, or `docdb.passwordfile` (a file of mode 600).

## Other ways

| `docdb.auth` | when | what it needs |
|---|---|---|
| `auto` (default) | always | finds out which of the others the site wants |
| `none` | a public directory (`cgi-bin/public`) | nothing |
| `basic` | HTTP basic authentication (`cgi-bin/private` of many sites) | username and password, as above |
| `fnal-services` | Fermilab single sign-on | username and password; `docdb.idpchoice` picks another choice of the provider's page |
| `cookies` | any login this program can't do | `docdb.cookiefile`, `docdb.useragent` |

## "a check for a person", "captcha", or a second factor

Some sites put a gateway in front (Cloudflare's "Just a moment...", "Verify
you are human"), and an identity provider may turn on a captcha or ask for
a second factor. A program can't answer those, and git-annex-remote-docdb
doesn't try. It stops and says so.

A gateway may be refusing only the program's user agent: try
`docdb.useragent curl/8.5.0` first (above). If it still asks:

1. Sign in to the site with your browser.
2. Export the browser's cookies for the site as a `cookies.txt` file (with a
   browser add-on such as "cookies.txt"); keep it `chmod 600`.
3. Find the browser's user agent (about:support in Firefox, or search "my
   user agent"). A gateway's clearance holds only for the browser it was
   given to.
4. ```
   git config --global docdb.https://docs.dunescience.org/cgi-bin/sso.auth cookies
   git config --global docdb.https://docs.dunescience.org/cgi-bin/sso.cookiefile ~/.private/dune-cookies.txt
   git config --global docdb.https://docs.dunescience.org/cgi-bin/sso.useragent "Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"
   git docdb check https://docs.dunescience.org/cgi-bin/sso
   ```

When the browser's session ends, export the cookies again.

## Where the session is kept, and logging out

A login's session cookies are kept in
`~/.local/state/git-annex-remote-docdb/sessions/HOST.cookies` (mode 600;
`$XDG_STATE_HOME` moves it), for the special remote and later commands.
When the site ends the session, the next request logs in again.
`git docdb logout URL` forgets it here.
