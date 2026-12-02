# DocDB in a DataLad dataset

Sign in first: [signing in](signing-in.md).

```
datalad create -c text2git ~/docdb/dune && cd ~/docdb/dune
git docdb topics https://docs.dunescience.org/cgi-bin/sso          # pick a topic
datalad run -m "DUNE DocDB: DAQ" git docdb ingest 'https://docs.dunescience.org/cgi-bin/sso/ListBy?topicid=30'
```

`datalad run` commits what the ingest wrote and records the command, so
`datalad rerun` repeats it. The files are registered, not downloaded:

```
datalad get docs.dunescience.org/doc/12345            # every version's files of one document
datalad get docs.dunescience.org/doc/12345/v4         # one version's
datalad drop docs.dunescience.org/doc/12345           # they stay on the site
xdg-open docs.dunescience.org/index.html              # browse what is here
```

## Keeping it current

```
datalad run -m "DUNE DocDB, today" git docdb update
```

`update` asks each URL ingested before again (they are in
`docs.dunescience.org/selections.json`, with the options they had). A
document whose latest version and date are what the dataset has is not
fetched again; a new version adds `doc/N/vV/`.

## More at once

```
git docdb ingest --since 2026-01-01 https://docs.dunescience.org/cgi-bin/sso/DocumentDatabase   # all changed this year
git docdb ingest --versions all 'https://docs.dunescience.org/cgi-bin/sso/ShowDocument?docid=12345'
git docdb ingest --files download --type pdf 'https://docs.dunescience.org/cgi-bin/sso/ListBy?authorid=77'
git docdb ingest --limit 20 'https://docs.dunescience.org/cgi-bin/sso/ListBy?topicid=30'   # try it on a few
```

## Clones

A clone (`datalad clone`) enables the site's remote by itself
(`autoenable=true`), so `datalad get` works there too for anyone who has
git-annex-remote-docdb and can sign in to the site.

## Shared on one computer

```
git docdb share /srv/datalad/docdb/dune
git docdb clone /srv/datalad/docdb/dune ~/docdb/dune
```

Documents that are not public on the site are refused in shared datasets
unless `git config --global docdb.<url>.shareprotected true`.
