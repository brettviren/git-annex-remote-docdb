# SPDX-FileCopyrightText: 2026 Brett Viren <brett.viren@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later

"""git-annex-remote-docdb: DocDB sites as a git-annex special remote.

DocDB (https://github.com/ericvaandering/DocDB) is a document database whose
documents have numbered versions, each with its own set of files, filed under
a taxonomy of topics, events, document types and authors.

``git-annex-remote-docdb`` run by git-annex (with no arguments) speaks the
external special remote protocol: it claims the file URLs of a DocDB site
and downloads them, signed in as the user.  Run by a person, it has commands;
``ingest`` walks a part of a site (a document, a topic and those below it, an
event, an author ...) into a tree of the repository.  See README.md.

Modules: ``settings`` (git config, credentials), ``forms`` (HTML forms and
pages, for logging in), ``auth`` (the ways a site is signed in to),
``client`` (HTTP: the site's XML and pages, downloads), ``records`` (DocDB's
XML and the topic list as JSON), ``tree`` (where things go in the
repository, and the HTML written for them), ``repo`` (git and git-annex),
``ingest`` (walking a site into the tree), ``remote`` (the special remote),
``share`` (datasets shared on one computer), ``cli``.
"""

__version__ = "0.1.0"
