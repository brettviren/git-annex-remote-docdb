# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""The git and git-annex commands an ingest needs, on one repository."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

#: The ``externaltype`` of this special remote.
EXTERNALTYPE = "docdb"


class RepoError(Exception):
    pass


def run(repo: Path, *args: str, input: str | None = None, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=repo, input=input, capture_output=True, text=True, check=False)
    if check and done.returncode != 0:
        detail = (done.stderr.strip() or done.stdout.strip() or f"exit status {done.returncode}").splitlines()
        raise RepoError(f"git {' '.join(args[:3])}: {detail[-1]}")
    return done.stdout


def toplevel(path: Path) -> Path:
    try:
        top = run(path, "rev-parse", "--show-toplevel").strip()
    except (RepoError, OSError) as exc:
        raise RepoError(f"{path}: not in a git repository") from exc
    top = Path(top)
    if not run(top, "config", "--get", "annex.uuid", check=False).strip():
        raise RepoError(f"{top}: not a git-annex repository (git annex init, or datalad create)")
    return top


@dataclass
class Remote:
    name: str
    uuid: str
    url: str
    enabled: bool


def remotes(repo: Path) -> list[Remote]:
    """The special remotes of this type the repository knows, enabled here or not."""
    log = run(repo, "cat-file", "-p", "git-annex:remote.log", check=False)
    found = []
    for line in log.splitlines():
        uuid, _, rest = line.partition(" ")
        fields = dict(f.split("=", 1) for f in rest.split() if "=" in f)
        if fields.get("externaltype") != EXTERNALTYPE or fields.get("type") != "external":
            continue
        name = fields.get("name", uuid)
        enabled = run(repo, "config", "--get", f"remote.{name}.annex-uuid", check=False).strip() == uuid
        found.append(Remote(name, uuid, fields.get("url", ""), enabled))
    return found


def remote_name(base: str) -> str:
    """A name for the remote of a site: ``docdb-dunescience`` for https://docs.dunescience.org/cgi-bin/sso."""
    host = urlsplit(base).hostname or ""
    labels = [label for label in host.split(".")
              if label not in ("docdb", "docs", "www", "gov", "org", "com", "edu", "net", "ch", "de", "fr",
                               "it", "uk")]
    return "-".join(["docdb", *labels]) if labels else "docdb"


def remote_for(repo: Path, base: str, name: str | None = None) -> Remote:
    """The remote of the site at ``base``, enabled here; one is made if there is none."""
    known = [r for r in remotes(repo) if r.url.rstrip("/") == base and (name is None or r.name == name)]
    if known:
        r = known[0]
        if not r.enabled:
            run(repo, "annex", "enableremote", r.name)
            r.enabled = True
        return r
    taken = {r.name for r in remotes(repo)}
    if name and name in taken:
        raise RepoError(f"the remote {name} is for another site")
    if not name:
        name = remote_name(base)
        n = 2
        while name in taken:  # another directory of scripts on the same host (cgi-bin/private ...)
            name = f"{remote_name(base)}-{n}"
            n += 1
    run(repo, "annex", "initremote", name, "type=external", f"externaltype={EXTERNALTYPE}",
        "encryption=none", "autoenable=true", f"url={base}")
    return next(r for r in remotes(repo) if r.name == name)


def lookupkeys(repo: Path, paths: list[str]) -> dict[str, str | None]:
    """The key of each annexed file at these paths, or None."""
    if not paths:
        return {}
    out = run(repo, "annex", "lookupkey", "--batch", "-z", input="\0".join(paths) + "\0", check=False)
    keys = out.split("\0") if "\0" in out else out.split("\n")
    return {p: (k.strip() or None) for p, k in zip(paths, keys)}


def addurls(repo: Path, files: list[tuple[str, str]], download: bool = False) -> dict[str, str]:
    """Annex each ``(path, url)``: the URL is recorded on the remote that claims it.

    Registered (``download`` false): the key is made from the URL, nothing is downloaded.
    Downloaded: the remote gets the file once, and its key is made from its content (the
    repository's backend); the content stays here.  Returns, by path, why a file failed.
    """
    if not files:
        return {}
    args = ["annex", "addurl", "--batch", "--with-files", "--json", "--json-error-messages"]
    if not download:
        args.append("--fast")
    out = run(repo, *args, input="".join(f"{url} {path}\n" for path, url in files), check=False)
    failed = {}
    for line in out.splitlines():
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if not r.get("success", True):
            why = "; ".join(r.get("error-messages") or []) or r.get("note") or "failed"
            failed[r.get("file") or "?"] = why
    return failed


def add_small(repo: Path, paths: list[str]) -> None:
    """Add text files to git itself, whatever ``annex.largefiles`` says."""
    for i in range(0, len(paths), 500):
        run(repo, "annex", "add", "--force-small", "--quiet", "--", *paths[i:i + 500])


def commit(repo: Path, message: str) -> bool:
    if not run(repo, "diff", "--cached", "--name-only").strip():
        return False
    run(repo, "commit", "-q", "-m", message)
    return True
