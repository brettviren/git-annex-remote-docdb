import os
import stat
import subprocess

import pytest

from annex_docdb import auth, forms, settings
from annex_docdb.client import Client

from conftest import PASSWORD, USER


def client(url, **kw) -> Client:
    return settings.site(url, **kw).client(pause=0)


def test_site_url_from_any_page():
    base = "https://docs.dunescience.org/cgi-bin/sso"
    for url in (base, base + "/", base + "/DocumentDatabase", base + "/ShowDocument?docid=1&version=2",
                base + "/ListBy?topicid=30"):
        assert settings.normalize(url) == base


def test_fnal_sso_login_and_session(site, dune, signed):
    c = client(site.url())
    rows = c.search({"topics": 1, "includesubtopics": "on"})
    assert {r["docid"] for r in rows} == {100, 200}
    assert c.auth == "fnal-services" and c.logged_in
    assert site.count("POST localhost /idp/") == 1                      # the password, once
    assert site.count("GET localhost /idp/x1/resumeSAML20/idp/SSO.ping?pfidpadapterid=ad..FormBased") == 1
    session = settings.session_file(site.url())
    assert session.exists() and stat.S_IMODE(session.stat().st_mode) == 0o600
    assert PASSWORD not in session.read_text()
    # the next run (the special remote, say) uses the session: no login
    again = client(site.url())
    assert again.document(100)["title"] == "TPC noise, revised"
    assert not again.logged_in and site.count("POST localhost /idp/") == 1
    # an expired session: logged in again, without being asked
    site.sessions.clear()
    assert client(site.url()).document(200)["version"] == 1
    assert site.count("POST localhost /idp/") == 2


def test_wrong_password_says_what_the_provider_said(site, dune, signed):
    os.environ["DOCDB_PASSWORD_127_0_0_1"] = "wrong"
    with pytest.raises(auth.AuthError, match="refused: We didn't recognize the username"):
        client(site.url()).search({"topics": 1})


def test_no_password_says_how_to_give_one(site, dune):
    with pytest.raises(settings.SettingsError, match="passwordcommand"):
        client(site.url()).search({"topics": 1})


def test_captcha_and_gateway_checks_are_reported_not_tried(site, dune, signed):
    site.captcha = True
    with pytest.raises(auth.ChallengeError, match="captcha.*cookiefile"):
        client(site.url()).search({"topics": 1})
    site.captcha, site.cloudflare = False, True
    with pytest.raises(auth.ChallengeError, match="Cloudflare"):
        client(site.url()).search({"topics": 1})


def test_password_command_with_a_login_line(site, dune, tmp_path):
    script = tmp_path / "fakepass"
    script.write_text(f"#!/bin/sh\n[ \"$1\" = fnal/services ] || exit 3\nprintf '%s\\nlogin: {USER}\\nurl: x\\n' "
                      f"'{PASSWORD}'\n")
    script.chmod(0o755)
    for k, v in (("passwordcommand", str(script)), ("passwordid", "fnal/services")):
        subprocess.run(["git", "config", "--global", f"docdb.http://127.0.0.1:{site.port}.{k}", v], check=True)
    creds = settings.site(site.url()).credentials()
    assert (creds.username, creds.password) == (USER, PASSWORD) and "fakepass fnal/services" in creds.source
    assert client(site.url()).document(300)["title"] == "Computing model"


def test_password_file_too_open_is_warned_of(site, tmp_path):
    f = tmp_path / "pw"
    f.write_text(PASSWORD + "\n")
    f.chmod(0o644)
    subprocess.run(["git", "config", "--global", f"docdb.http://127.0.0.1:{site.port}.passwordfile", str(f)], check=True)
    creds = settings.site(site.url(), username=USER).credentials()
    assert creds.password == PASSWORD and "chmod 600" in creds.warnings[0]


def test_basic_and_public(site, dune, signed):
    private = client(site.url("private"))
    assert private.document(100)["version"] == 2 and private.auth == "basic"
    public = client(site.url("public"))
    assert public.document(100)["version"] == 2 and not public.logged_in


def test_browser_cookies(site, dune, signed, tmp_path):
    client(site.url()).search({"topics": 3})          # a login, as a browser would have done
    jar = settings.session_file(site.url())
    exported = tmp_path / "cookies.txt"
    exported.write_text(jar.read_text())
    jar.unlink()
    os.environ.pop("DOCDB_PASSWORD_127_0_0_1")
    for k, v in (("auth", "cookies"), ("cookiefile", str(exported))):
        subprocess.run(["git", "config", "--global", f"docdb.{site.url()}.{k}", v], check=True)
    assert client(site.url()).document(300)["version"] == 1
    site.sessions.clear()
    with pytest.raises(auth.AuthError, match="export them again"):
        client(site.url()).document(300)


def test_forms():
    page = forms.parse('<title> Sign\n On </title><form method="post" action="/x?a=1">'
                       '<input type="hidden" name="h" value="1"><input name="u"><input type="password" name="p">'
                       '<select name="s"><option value="a">A</option><option value="b" selected>B</option></select>'
                       '<input type="checkbox" name="c" value="y"></form>'
                       '<div class="ping-messages"><div>Bad <b>password</b></div></div>', "https://idp.example/y")
    f = page.forms[0]
    assert page.title == "Sign On" and f.action == "https://idp.example/x?a=1" and f.method == "POST"
    assert f.values() == {"h": "1", "u": "", "p": "", "s": "b"} and f.has_type("password")
    assert page.messages == ["Bad password"]
