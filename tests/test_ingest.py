import json
import os
import subprocess
from pathlib import Path

import pytest

from annex_docdb import ingest, records, repo as annex, tree
from annex_docdb.ingest import Options

from conftest import git


def ingest1(r: Path, url: str, **kw):
    return ingest.ingest(r, [url], Options(**kw))[0]


def prefix_of(site) -> str:
    return tree.site_prefix(site.url())


def key_of(r: Path, path: Path) -> str | None:
    rel = str(path.relative_to(r))
    return annex.lookupkeys(r, [rel])[rel]


def test_topic(repo, site, dune, signed):
    report = ingest1(repo, f"{site.url()}/ListBy?topicid=1")
    p = repo / prefix_of(site)
    assert report.documents == {"new": 2} and report.files == {"new": 3}
    assert report.remote == "docdb" or report.remote.startswith("docdb")
    record = json.loads((p / "doc/100/document.json").read_text())
    assert record["latest"] == 2 and record["project"] == "DUNE"
    assert [h["version"] for h in record["history"]] == [1, 2]       # known, though only v2 was fetched
    v2 = record["versions"]["2"]
    assert v2["topics"] == [{"id": 2, "parentid": 1, "name": "TPC", "description": "TPC long"}]
    assert v2["keywords"] == ["noise", "tpc"] and v2["events"][0]["id"] == 7
    assert [f["name"] for f in v2["files"]] == ["noise.pdf", "data.csv"] and v2["files"][0]["main"]
    noise = p / "doc/100/v2/noise.pdf"
    assert noise.is_symlink() and not noise.exists()                  # registered, not downloaded
    assert key_of(repo, noise).startswith(("URL-", "VURL-"))     # from the URL (VURL: checked once got)
    taxonomy = json.loads((p / "taxonomy.json").read_text())
    assert taxonomy["topics"]["2"]["parentid"] == 1 and taxonomy["topics"]["3"]["name"] == "Computing"
    selections = json.loads((p / "selections.json").read_text())["selections"]
    assert selections[f"{site.url()}/ListBy?topicid=1"]["docids"] == [100, 200]
    page = (p / "doc/100/index.html").read_text()
    assert 'href="v2/noise.pdf"' in page and "../../topic/2/index.html" in page
    assert 'href="../200/index.html"' in page                          # a reference to a document here
    assert "Far Detector" in (p / "index.html").read_text()
    git(repo, "commit", "-qm", "ingest")
    # the special remote gets it, signed in by the session the ingest kept
    git(repo, "annex", "get", str(noise.relative_to(repo)))
    assert noise.read_bytes() == b"noise v2"
    whereis = git(repo, "annex", "whereis", str(noise.relative_to(repo)))
    assert "RetrieveFile?docid=100&version=2&filename=noise.pdf" in whereis


def test_again_new_version_and_changed_information(repo, site, dune, signed):
    url = f"{site.url()}/ListBy?topicid=1"
    ingest1(repo, url)
    git(repo, "commit", "-qm", "first")
    shown = site.count("ShowDocument")
    again = ingest1(repo, url)
    assert again.documents == {"same": 2} and again.written == [] and again.files == {"same": 3}
    assert site.count("ShowDocument") == shown                         # nothing fetched: the listing said so
    # a new version: its directory is added, the old one stays
    site.add(200, 2, "Far detector overview, v2", "2026-11-01", topics=[1], files={"overview.pdf": b"pdf"})
    newer = ingest1(repo, url)
    assert newer.documents == {"same": 1, "changed": 1} and newer.fetched == [200]
    p = repo / prefix_of(site)
    assert (p / "doc/200/v1/overview.pptx").is_symlink() and (p / "doc/200/v2/overview.pdf").is_symlink()
    record = json.loads((p / "doc/200/document.json").read_text())
    assert sorted(record["versions"]) == ["1", "2"] and record["latest"] == 2
    git(repo, "commit", "-qm", "second")
    # the same version, its information changed (DocDB changes its date)
    site.docs[200][2].modified = "2026-11-02 09:00:00"
    site.docs[200][2].abstract = "Now with an abstract."
    changed = ingest1(repo, url)
    assert changed.documents == {"same": 1, "changed": 1}
    assert json.loads((p / "doc/200/document.json").read_text())["versions"]["2"]["abstract"] == "Now with an abstract."


def test_versions_all_download_and_types(repo, site, dune, signed):
    report = ingest1(repo, f"{site.url()}/ShowDocument?docid=100", versions="all", files="download",
                     types=("pdf",))
    p = repo / prefix_of(site)
    assert report.documents == {"new": 1} and report.files == {"new": 2, "skipped (other kind)": 1}
    assert (p / "doc/100/v1/noise.pdf").read_bytes() == b"noise v1"   # downloaded: here, keyed by content
    assert not key_of(repo, p / "doc/100/v1/noise.pdf").startswith(("URL-", "VURL-"))
    assert not os.path.lexists(p / "doc/100/v2/data.csv")


def test_update_and_dry_run(repo, site, dune, signed):
    ingest1(repo, f"{site.url()}/ListBy?topicid=3")
    ingest1(repo, f"{site.url()}/ShowDocument?docid=200")
    git(repo, "commit", "-qm", "first")
    site.add(300, 2, "Computing model 2", "2026-11-05", topics=[3], files={"model.pdf": b"model 2"})
    dry = ingest.update(repo, options=Options(dry_run=True))
    assert sum(r.documents.get("changed", 0) for r in dry) == 1
    assert not (repo / prefix_of(site) / "doc/300/v2").exists()
    reports = ingest.update(repo)
    assert sum(r.documents.get("changed", 0) for r in reports) == 1
    assert (repo / prefix_of(site) / "doc/300/v2/model.pdf").is_symlink()


def test_since_for_the_whole_site(repo, site, dune, signed):
    with pytest.raises(ingest.IngestError, match="give --since"):
        ingest1(repo, f"{site.url()}/DocumentDatabase")
    from datetime import date
    report = ingest1(repo, f"{site.url()}/DocumentDatabase", since=date(2026, 8, 15))
    assert report.documents == {"new": 1}          # 100 changed since; 200 and 300 did not


def test_targets():
    base = "https://docs.dunescience.org/cgi-bin/sso"
    t = ingest.target(f"{base}/ListBy?topicid=30")
    assert t.base == base and dict(t.params) == {"topics": "30", "includesubtopics": "on"}
    assert dict(ingest.target(f"{base}/ListBy?topicid=30", subtopics=False).params) == {"topics": "30"}
    assert dict(ingest.target(f"{base}/DisplayMeeting?conferenceid=9").params) == {"events": "9"}
    assert dict(ingest.target(f"{base}/ListBy?authorid=5").params) == {"authors": "5"}
    d = ingest.target(f"{base}/ShowDocument?docid=12&version=3")
    assert (d.kind, d.docid, d.version) == ("document", 12, 3)
    with pytest.raises(ingest.IngestError):
        ingest.target(f"{base}/ListBy?groupid=4")


def test_topic_tree_from_the_list_of_topics(site, dune):
    found = records.topic_tree(site.topic_list(site.url()).decode())
    assert found["2"] == {"id": 2, "name": "TPC", "parentid": 1} and "parentid" not in found["1"]
    assert [t["name"] for t in records.topic_path(found, 2)] == ["Far Detector", "TPC"]


def test_cli(repo, site, dune, signed):
    run = subprocess.run(["git", "docdb", "ingest", "-C", str(repo), "-m", "DocDB topic 3",
                          f"{site.url()}/ListBy?topicid=3"], capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert "committed" in run.stdout and "documents: 1 new" in run.stdout
    check = subprocess.run(["git", "docdb", "check", site.url()], capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
    topics = subprocess.run(["git", "docdb", "topics", site.url()], capture_output=True, text=True)
    assert "    2  TPC" in topics.stdout


def test_shared_dataset_gets_public_documents_only(repo, site, dune, signed):
    ingest1(repo, f"{site.url()}/ListBy?topicid=1")
    git(repo, "commit", "-qm", "ingest")
    git(repo, "config", "core.sharedRepository", "group")
    p = repo / prefix_of(site)
    public, private = p / "doc/200/v1/overview.pptx", p / "doc/100/v2/noise.pdf"
    git(repo, "annex", "get", str(public.relative_to(repo)))
    assert public.read_bytes() == b"pptx bytes"
    refused = subprocess.run(["git", "-C", str(repo), "annex", "get", str(private.relative_to(repo))],
                             capture_output=True, text=True)
    assert refused.returncode != 0 and "not public on the site" in refused.stderr + refused.stdout
    git(repo, "config", f"docdb.{site.url()}.shareprotected", "true")
    git(repo, "annex", "get", str(private.relative_to(repo)))
    assert private.read_bytes() == b"noise v2"
