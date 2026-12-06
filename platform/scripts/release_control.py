"""Manage release activation under the live service lock (see deployment guide)."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import os


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as f:
        json.dump(value, f, indent=2)
        f.flush()
        os.chmod(f.name, 0o660)
        os.fsync(f.fileno())
    os.replace(f.name, path)


class Releases:
    def __init__(self, root):
        self.root = root.resolve(strict=True)
        self.state = self.root / "runtimes/live/release-history.json"
        self.pointer = self.root / "current"
        self.current = self.pointer.resolve(strict=True).name
        self.ledger = json.loads(self.state.read_text()) if self.state.exists() else {
            "history": [self.current], "pending": None, "trial": None, "retired": [],
        }

    def folder(self, name):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name or ""):
            raise ValueError("Invalid release directory name")
        path = self.root / "versions" / name
        if path.resolve() != path or not path.is_dir():
            raise ValueError(f"Release directory unavailable: {name}")
        return path

    def store(self):
        atomic_json(self.state, self.ledger)

    def switch(self, name):
        if not self.pointer.is_symlink():
            raise ValueError("Expected a current symlink")
        temporary = self.root / ".current-switch"
        temporary.unlink(missing_ok=True)
        temporary.symlink_to(self.folder(name))
        os.replace(temporary, self.pointer)
        self.current = name

    def stage(self, name):
        folder = self.folder(name)
        for filename in ("release.json", "platform/frontend/dist/index.html",
                         "venv/bin/python", "platform/scripts/serve_pilot.sh"):
            if not (folder / filename).is_file():
                raise ValueError(f"Missing release file: {filename}")
        if self.ledger["trial"] or self.current == name:
            raise ValueError("Choose an inactive candidate outside a trial")
        metadata = json.loads((folder / "release.json").read_text())
        if metadata.get("release") != name or metadata.get("staging_verified") is not True:
            raise ValueError("Candidate requires a matching, verified release manifest")
        self.ledger["pending"] = name
        self.store()

    def activate(self, allow_pending):
        # A trial with no remaining job is an interrupted or failed startup.
        if self.ledger["trial"]:
            self.switch(self.ledger["history"][0])
            self.ledger["trial"] = None
            self.store()
        elif allow_pending and self.ledger["pending"]:
            name = self.ledger["pending"]
            self.ledger.update(trial=name, pending=None)
            self.store()
            self.switch(name)
        return self.folder(self.current)

    def bootstrap(self):
        """Start the first managed release from a pre-controller deployment."""
        live = self.state.parent
        if not self.ledger["pending"] or self.ledger["trial"]:
            raise ValueError("Stage a verified release before bootstrap.")
        clients = live / "clients"
        if clients.is_dir() and any(time.time() - lease.stat().st_mtime < 1800
                                    for lease in clients.iterdir() if lease.is_file()):
            raise ValueError("Wait for the live clients to close.")
        jobs = subprocess.run(["squeue", "-h", "-n", "astroseg-pilot", "-o", "%i"],
                              capture_output=True, text=True, check=True)
        if jobs.stdout.strip():
            raise ValueError("Wait for the previous live and successor jobs to finish.")
        release = self.activate(allow_pending=True)
        try:
            job = subprocess.check_output([
                "sbatch", "--parsable", "--partition=elscn.q", "--nodes=1", "--ntasks=1",
                "--cpus-per-task=2", "--mem=4G", "--time=08:00:00", "--job-name=astroseg-pilot",
                f"--chdir={release}/platform", f"--output={live}/service-%j.log",
                str(release / "platform/scripts/serve_pilot.sh"), str(release), str(live)
            ], text=True).strip().split(";")[0]
        except (OSError, subprocess.CalledProcessError):
            self.activate(allow_pending=False)
            raise
        (live / "service.job").write_text(job + "\n", encoding="ascii")
        return job

    def healthy(self, name):
        if self.current != name or self.ledger["trial"] != name:
            return
        order = [name] + [release for release in self.ledger["history"] if release != name]
        self.ledger["history"] = order[:6]
        self.ledger["retired"] = list(dict.fromkeys(
            [release for release in self.ledger["retired"] if release not in order[:6]] + order[6:]
        ))
        self.ledger["trial"] = None
        self.store()

    def retire(self):
        # Move safely out of the published stack. Archived releases remain recoverable.
        jobs = subprocess.run(["squeue", "-h", "-o", "%o|%Z|%k"], capture_output=True, text=True, check=True)
        if any(not line.strip("| ") for line in jobs.stdout.splitlines()):
            raise ValueError("Unable to establish Slurm release references")
        pins = {entry.resolve() for entry in self.root.iterdir() if entry.is_symlink()}
        directory = self.root / "_trash" / "pixcell-retired"
        directory.mkdir(exist_ok=True)
        for name in list(self.ledger["retired"]):
            source = self.root / "versions" / name
            destination = directory / name
            if source.exists():
                source = self.folder(name)
                if source in pins or str(source) in jobs.stdout or f"pixcell-preview:{name}" in jobs.stdout:
                    continue
                if destination.exists():
                    raise ValueError(f"Retirement destination already exists: {destination}")
                source.rename(destination)
            self.ledger["retired"].remove(name)
            self.store()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path)
    parser.add_argument("action", choices=("stage", "activate", "bootstrap", "healthy", "retire", "list"))
    parser.add_argument("release", nargs="?")
    parser.add_argument("--allow-pending", action="store_true")
    args = parser.parse_args()
    releases = Releases(args.project)
    if args.action == "activate":
        print(releases.activate(args.allow_pending))
    elif args.action in ("stage", "healthy"):
        getattr(releases, args.action)(args.release)
    elif args.action == "bootstrap":
        print(releases.bootstrap())
    elif args.action == "retire":
        releases.retire()
    else:
        print(json.dumps(releases.ledger))


if __name__ == "__main__":
    main()
