# Edit and sync source on the cluster

**GitHub (`PixCell` on `main`) is the source of truth.** Live annotation data
is not in git.

The cluster project directory is
`/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`. The
`current/` link selects the production code under `versions/`. Check its target
before deploying.

## Day-to-day

1. On your workstation: clone or pull this GitHub repo, edit, commit, push to
   `main`.
2. Deploy a copy into `versions/NAME` on the cluster (see
   [run-pilot-and-publish-releases.md](run-pilot-and-publish-releases.md)), then
   point `current` at that folder when you want everyone on the new code.

An optional shared checkout may still exist as `main` → some folder under
`versions/`. Prefer deploying from GitHub rather than treating cluster `main` as
a second remote.

## What git does not sync

The live configuration, database and annotation storage are under `runtimes/live/`.
Code snapshots live under `versions/`. Downloaded model weights live under
`models/`.

After source is updated on GitHub, publish a release and point `current` at it.
See [run-pilot-and-publish-releases.md](run-pilot-and-publish-releases.md).
