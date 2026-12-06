# Edit and sync source on the cluster

How lab members keep their workstation clone and the shared cluster checkout
aligned. Source lives in git; live annotation data does not.

The cluster project directory is
`/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`. Inside it,
`main/` is the shared checkout and `platform.git/` is the Git remote. The
`current/` link selects the production release. Check its target before
deploying.

## Clone once

From your workstation, substitute your ELSC username:

```bash
git clone YOUR_ELSC_USERNAME@loginserver.elsc.huji.ac.il:/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/platform.git
```

## Day-to-day

1. On your workstation: `git pull --ff-only`, edit, commit, push to `main`.
2. On the cluster project directory: `git -C main pull --ff-only` to update the
   shared checkout. If it reports local changes or divergent commits, reconcile
   them before deploying a release.

This GitHub repo (`PixCell`) is also a source of truth for the same tree. Prefer
one workflow for the lab (cluster `platform.git` or GitHub) and do not mix
divergent histories without rebasing.

## Dubious ownership

If Git reports “dubious ownership” for the lab repository, verify its path and
group first. Then run these under your own account on the cluster, from the
cluster project directory. They trust only the two shared repositories:

```bash
git config --global --add safe.directory "$(realpath platform.git)"
git config --global --add safe.directory "$(realpath main)"
```

## What git does not sync

The live configuration, database and annotation storage are under `.pilot/`.
Earlier release folders and runtime dependencies are indexed by
`other_versions/` and live under `.releases/`. In particular, the shared
checkout uses the Python environment in `.releases/2026-11-12-r1`; the frontend
build uses the Node installation in
`.releases/stage1-detectors-20261129-r1/validation`. Keep both available.

After source is updated, publish a release and point `current` at it. See
[run-pilot-and-publish-releases.md](run-pilot-and-publish-releases.md).
