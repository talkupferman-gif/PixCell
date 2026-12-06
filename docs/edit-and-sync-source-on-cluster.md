# Edit and sync source on the cluster

**Who this is for:** people who change PixCell code and need the cluster to run
that code.

**GitHub (`PixCell` on `main`) is the source of truth.** Live annotation data is
not in git. There is no cluster git remote to push to.

Cluster project directory:

`/ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform`

## Day-to-day

1. On your workstation: clone or pull this GitHub repo, edit, commit, and push
   to `main`.
2. Deploy a **copy** of that tree into `versions/NAME` on the cluster (dated
   folder name). This is a filesystem deploy, not `git push` to the cluster.
3. When everyone should run the new code, point `current` at that folder and
   follow the go-live steps in
   [run-pilot-and-publish-releases.md](run-pilot-and-publish-releases.md).

Always check what `current` resolves to before you change it:

```bash
readlink -f /ems/elsc-labs/habib-n/tal.kupferman/Project_Annotation_Platform/current
```

### Symlinks you may see

| Link | Meaning |
|---|---|
| `current` | Production code everyone shares when a new node starts |
| `main` (optional) | Sometimes points at a sandbox under `versions/`; not a second remote. Prefer deploying from GitHub. |

## What git does not sync

These stay on the cluster only:

- `runtimes/live/` — config, SQLite DB, uploads, leases, service logs
- `runtimes/staging*` — staging copies for release tests
- `models/` — large downloaded weights
- `lif/` — LIF env, converted stacks, LIF sandbox

Do not put secrets or production databases into this GitHub repo.

## Next step

Publishing a release (venv wrapper, staging, `ln -sfn` for `current`, how
PixCell picks up the new version) is documented in
[run-pilot-and-publish-releases.md](run-pilot-and-publish-releases.md).
