# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The ways a DocDB site is signed in to.

DocDB itself has little to say about who may read: a site puts a login in
front of it, and that differs from site to site and even from one directory
of scripts to another on the same host.  So the way is a setting
(``docdb.auth``, see :mod:`.settings`), and by default it is found out from
what the site does when it is asked without credentials:

- it answers: ``none``;
- it answers 401 with ``WWW-Authenticate: Basic``: ``basic``;
- it sends the browser to an identity provider this program knows (by its
  host, or by the form on its page): that provider's single sign-on, such
  as ``fnal-services``.

**Single sign-on** (:class:`SamlForm`) is a walk through the identity
provider's pages, each answered as a person would: a choice of how to sign
in (Fermilab's offers a services account, Kerberos, certificates and other
laboratories' identity providers), a form for the username and password,
and a form that passes the SAML response back to the site (a browser submits
it by script).  The site then sets its session cookie.  Each provider is an
instance with the few things that differ (:data:`SSO`); another provider
or another choice at Fermilab's (``docdb.idpchoice``) is a new entry, not
new code, as long as it asks only for a username and password.

**What a program cannot do**: answer a captcha, or a gateway's check that
a person is at a browser (Cloudflare's "Just a moment ..."), or a second
factor.  These are recognized and reported (:class:`ChallengeError`) rather
than tried around.  The way through is ``cookies``: sign in with a browser
and give this program the browser's cookies (``docdb.cookiefile``, a
``cookies.txt`` file exported by a browser add-on), with the browser's user
agent (``docdb.useragent``), since a gateway ties its clearance to it.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import forms

log = logging.getLogger(__name__)


class AuthError(Exception):
    """Signing in failed, or the site wants a login that can't be done here."""


class ChallengeError(AuthError):
    """The site (or a gateway in front of it) wants proof that a person is there."""


#: Paths of a site's own host that belong to its login, not to DocDB (mod_auth_mellon, Shibboleth).
LOGIN_PATHS = ("/mellon/", "/Shibboleth.sso/", "/saml/", "/simplesaml/", "/oauth2/")


@dataclass
class SamlForm:
    """Single sign-on through an identity provider's web forms (SAML 2, HTTP POST binding)."""

    name: str
    label: str
    #: Hosts of the identity provider (how it is recognized; its forms are answered only there).
    hosts: tuple[str, ...]
    #: The field of the provider's form that chooses how to sign in, and the default choice.
    choice_field: str | None = None
    choice: str | None = None
    #: Fields a provider's script sets before it submits the login form.
    extra: dict[str, str] = field(default_factory=dict)

    def recognizes(self, page: forms.Page) -> bool:
        host = urlsplit(page.url).hostname or ""
        if host in self.hosts:
            return True
        return bool(self.choice_field) and any(f.field(self.choice_field) for f in page.forms)


#: The identity providers whose single sign-on is known, by the name ``docdb.auth`` gives them.
SSO: dict[str, SamlForm] = {
    "fnal-services": SamlForm(
        "fnal-services", "Fermilab single sign-on, services account",
        hosts=("pingprod.fnal.gov", "idp.fnal.gov"),
        choice_field="pfidpadapterid", choice="ad..FormBased",
        extra={"pf.ok": "clicked"},
    ),
}

#: Words of gateways that check for a person (their pages' titles).
_GATEWAY_TITLES = ("just a moment", "attention required", "verify you are human", "checking your browser",
                   "making sure you're not a bot", "ddos-guard")


def challenge(response, page: forms.Page | None = None) -> str | None:
    """Why ``response`` is a check for a person rather than an answer, or None."""
    headers = response.headers
    if (headers.get("cf-mitigated") or "").lower() == "challenge":
        return "Cloudflare's check for a person (cf-mitigated: challenge)"
    kind = (headers.get("Content-Type") or "").lower()
    if "html" in kind and response.status in (403, 429, 503):
        page = page or forms.parse(response.text, response.url)
        if any(t in page.title.lower() for t in _GATEWAY_TITLES):
            server = headers.get("Server") or "a gateway"
            return f"{server}'s check for a person ({page.title!r})"
    if page is not None and page.captcha:
        return f"a captcha on the login page ({page.captcha})"
    return None


def challenge_advice(url: str, gateway: bool = True) -> str:
    cookies = ("sign in with a browser, export its cookies for the site to a cookies.txt file, and: "
               "git config --global docdb." + url + ".auth cookies; "
               "git config --global docdb." + url + ".cookiefile PATH; "
               "git config --global docdb." + url + ".useragent 'THE BROWSER'S USER AGENT'")
    if gateway:
        return ("a program can't answer that. A gateway may be refusing only this program's user agent "
                "(Fermilab's Cloudflare refuses agents it doesn't know); try: git config --global docdb."
                + url + ".useragent curl/8.5.0. If it still asks, " + cookies)
    return "a program can't answer that; " + cookies


def basic_header(username: str, password: str) -> str:
    raw = f"{username}:{password}".encode()
    return "Basic " + base64.b64encode(raw).decode("ascii")


def detect(client, response) -> str | None:
    """Which way of signing in the site asks for, from how it answered a request without credentials."""
    if response.status == 401 and "basic" in (response.headers.get("WWW-Authenticate") or "").lower():
        return "basic"
    page = forms.parse(response.text, response.url)
    for name, sso in SSO.items():
        if sso.recognizes(page):
            return name
    for r in response.history:  # the redirect to the provider names it (mellon's IdP=, ...)
        for name, sso in SSO.items():
            if any(h in r for h in sso.hosts):
                return name
    return None


def _username_field(form: forms.Form) -> forms.Input | None:
    texts = [i for i in form.inputs if i.type in ("text", "email", "") and i.name]
    for i in texts:
        if any(w in i.name.lower() for w in ("user", "login", "email", "uid", "name")):
            return i
    return texts[0] if texts else None


def _safe_target(url: str) -> bool:
    """Whether a password may be sent to ``url``: over https (or to this computer, for tests)."""
    parts = urlsplit(url)
    return parts.scheme == "https" or parts.hostname in ("127.0.0.1", "localhost", "::1")


def sso_login(client, sso: SamlForm, response, choice: str | None = None) -> None:
    """Walk the identity provider's pages from ``response`` (where the site sent the request) back to
    the site, signed in.  Raises :class:`AuthError` if it can't."""
    choice = choice or sso.choice
    sent_password = False
    for _ in range(16):
        page = forms.parse(response.text, response.url)
        why = challenge(response, page)
        if why:
            raise ChallengeError(f"{response.url}: {why}; {challenge_advice(client.base, not page.captcha)}")
        if client.signed_in(response):
            return
        if response.status >= 400:
            raise AuthError(f"the login stopped at {response.url}: {response.status} "
                            f"{page.title or 'an error'}{_said(page)}")
        saml = next((f for f in page.forms if f.field("SAMLResponse") or f.field("SAMLRequest")), None)
        login = next((f for f in page.forms if f.has_type("password")), None)
        chooser = next((f for f in page.forms if sso.choice_field and f.field(sso.choice_field)), None)
        if saml is not None:
            log.debug("passing the SAML message on to %s", saml.action)
            response = client.submit(saml, saml.values())
        elif login is not None:
            if sent_password:
                raise AuthError(f"{sso.label}: the login was refused{_said(page) or ' (wrong username or password?)'}")
            if not _safe_target(login.action):
                raise AuthError(f"{sso.label}: the login form would send the password to {login.action}, "
                                "not over https; refused")
            creds = client.credentials()
            data = login.values()
            user = _username_field(login)
            if user is None:
                raise AuthError(f"{sso.label}: no field for the username in the form at {response.url}")
            data[user.name] = creds.username
            for i in login.inputs:
                if i.type == "password":
                    data[i.name] = creds.password
            data.update({k: v for k, v in sso.extra.items() if login.field(k) is not None})
            log.info("signing in to %s as %s (%s)", urlsplit(login.action).netloc, creds.username, sso.label)
            response = client.submit(login, data)
            sent_password = True
        elif chooser is not None:
            select = chooser.field(sso.choice_field)
            values = [v for v, _ in select.options]
            if values and choice not in values:
                listed = "; ".join(f"{v} ({t})" for v, t in select.options)
                raise AuthError(f"{sso.label}: the identity provider offers no choice {choice!r}; it offers: "
                                f"{listed} (docdb.idpchoice)")
            data = chooser.values()
            data[sso.choice_field] = choice
            response = client.submit(chooser, data)
        else:
            raise AuthError(f"{sso.label}: the login stopped at {response.url} ({page.title or 'no title'}), "
                            f"a page this program doesn't know how to answer{_said(page)} "
                            "(a second factor? then use docdb.auth cookies)")
    raise AuthError(f"{sso.label}: the login took too many steps; last at {response.url}")


def _said(page: forms.Page) -> str:
    return f": {'; '.join(page.messages)[:300]}" if page.messages else ""
