from __future__ import annotations

import abc
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


CLUSTER_FIELDS = (
    "job_num",
    "partition",
    "name",
    "user",
    "state",
    "time",
    "time_limit",
    "nodes",
    "node",
)


def empty_cluster_details(**overrides: Any) -> dict[str, Any]:
    row = {key: None for key in CLUSTER_FIELDS}
    row.update({key: overrides.get(key) for key in CLUSTER_FIELDS if key in overrides})
    return row


def parse_squeue_details(line: str) -> dict[str, Any]:
    parts = [part.strip() for part in line.strip().split("|")]
    if len(parts) < 9:
        return empty_cluster_details()
    return empty_cluster_details(
        job_num=parts[0] or None,
        partition=parts[1] or None,
        name=parts[2] or None,
        user=parts[3] or None,
        state=parts[4] or None,
        time=parts[5] or None,
        time_limit=parts[6] or None,
        nodes=parts[7] or None,
        node=parts[8] or None,
    )


def parse_sacct_details(text: str, scheduler_id: str) -> dict[str, Any]:
    chosen = None
    for raw in text.splitlines():
        parts = [part.strip() for part in raw.split("|")]
        if len(parts) < 9:
            continue
        job_id = parts[0]
        if job_id == scheduler_id or job_id.startswith(scheduler_id + "."):
            if chosen is None or job_id == scheduler_id:
                chosen = parts
            if job_id == scheduler_id:
                break
    if not chosen:
        return empty_cluster_details(job_num=scheduler_id)
    return empty_cluster_details(
        job_num=scheduler_id,
        partition=chosen[1] or None,
        name=chosen[2] or None,
        user=chosen[3] or None,
        state=chosen[4] or None,
        time=chosen[5] or None,
        time_limit=chosen[6] or None,
        nodes=chosen[7] or None,
        node=chosen[8] or None,
    )


def slurm_job_details(scheduler_id: str) -> dict[str, Any]:
    if not scheduler_id or not str(scheduler_id).split(".", 1)[0].isdigit():
        return empty_cluster_details(job_num=scheduler_id or None)
    queued = subprocess.run(
        [
            "squeue",
            "-j",
            scheduler_id,
            "-h",
            "-o",
            "%i|%P|%j|%u|%T|%M|%l|%D|%R",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if queued.returncode == 0 and queued.stdout.strip():
        return parse_squeue_details(queued.stdout.strip().splitlines()[0])
    accounting = subprocess.run(
        [
            "sacct",
            "-j",
            scheduler_id,
            "--noheader",
            "--parsable2",
            "--format=JobID,Partition,JobName,User,State,Elapsed,Timelimit,NNodes,NodeList",
        ],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if accounting.returncode != 0 or not accounting.stdout.strip():
        return empty_cluster_details(job_num=scheduler_id)
    return parse_sacct_details(accounting.stdout, scheduler_id)


@dataclass
class SubmitResult:
    scheduler_id: str
    log_path: str


class SchedulerAdapter(abc.ABC):
    @abc.abstractmethod
    def submit(
        self, job_id: str, command: list[str], workdir: Path, resources: dict[str, Any]
    ) -> SubmitResult: ...

    @abc.abstractmethod
    def status(self, scheduler_id: str) -> str: ...

    @abc.abstractmethod
    def cancel(self, scheduler_id: str) -> None: ...

    def details(self, scheduler_id: str) -> dict[str, Any]:
        return empty_cluster_details(job_num=scheduler_id or None)


class LocalScheduler(SchedulerAdapter):
    """Development-only adapter: runs jobs as local subprocesses."""

    def __init__(self) -> None:
        self._procs: dict[str, subprocess.Popen] = {}
        self._started: dict[str, datetime] = {}
        self._lock = threading.Lock()

    def submit(
        self, job_id: str, command: list[str], workdir: Path, resources: dict[str, Any]
    ) -> SubmitResult:
        workdir.mkdir(parents=True, exist_ok=True)
        log_path = workdir / "job.log"
        status_path = workdir / "status"
        status_path.write_text("running\n", encoding="utf-8")
        log_f = open(log_path, "a", encoding="utf-8")
        env = {
            **dict(**{k: str(v) for k, v in __import__("os").environ.items()}),
            "ANNOTATOR_JOB_ID": job_id,
        }

        def _run() -> None:
            try:
                proc = subprocess.Popen(
                    command,
                    cwd=str(workdir),
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    env=env,
                )
                with self._lock:
                    self._procs[job_id] = proc
                    self._started[job_id] = datetime.utcnow()
                code = proc.wait()
                status_path.write_text(
                    "completed\n" if code == 0 else "failed\n", encoding="utf-8"
                )
                if code != 0:
                    (workdir / "error").write_text(f"exit {code}", encoding="utf-8")
                else:
                    (workdir / "done").write_text(
                        datetime.utcnow().isoformat(), encoding="utf-8"
                    )
            except Exception as exc:  # pragma: no cover
                status_path.write_text("failed\n", encoding="utf-8")
                (workdir / "error").write_text(str(exc), encoding="utf-8")
            finally:
                log_f.close()

        threading.Thread(target=_run, daemon=True).start()
        return SubmitResult(scheduler_id=f"local:{job_id}", log_path=str(log_path))

    def status(self, scheduler_id: str) -> str:
        job_id = scheduler_id.split(":", 1)[-1]
        with self._lock:
            proc = self._procs.get(job_id)
        if proc is None:
            return "unknown"
        return "running" if proc.poll() is None else "completed"

    def details(self, scheduler_id: str) -> dict[str, Any]:
        import os

        job_id = scheduler_id.split(":", 1)[-1]
        with self._lock:
            proc = self._procs.get(job_id)
            started = self._started.get(job_id)
        state = "UNKNOWN"
        if proc is not None:
            state = "RUNNING" if proc.poll() is None else "COMPLETED"
        elapsed = None
        if started:
            seconds = max(0, int((datetime.utcnow() - started).total_seconds()))
            hours, rem = divmod(seconds, 3600)
            minutes, secs = divmod(rem, 60)
            elapsed = f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
        return empty_cluster_details(
            job_num=scheduler_id,
            partition="local",
            name=f"annotator-{job_id[:8]}",
            user=os.environ.get("USERNAME") or os.environ.get("USER") or "local",
            state=state,
            time=elapsed,
            nodes="1",
            node="localhost",
        )

    def cancel(self, scheduler_id: str) -> None:
        job_id = scheduler_id.split(":", 1)[-1]
        with self._lock:
            proc = self._procs.get(job_id)
        if proc and proc.poll() is None:
            proc.terminate()


class SubmitJobScheduler(SchedulerAdapter):
    """Lab submit_job.py wrapper + Slurm."""

    def __init__(self, submit_job_path: str, partition: str, gres: str) -> None:
        self.submit_job_path = submit_job_path
        self.partition = partition
        self.gres = gres

    def submit(
        self, job_id: str, command: list[str], workdir: Path, resources: dict[str, Any]
    ) -> SubmitResult:
        workdir.mkdir(parents=True, exist_ok=True)
        log_path = workdir / "job.log"
        wrapper = workdir / "run.sh"
        wrapper.write_text(
            '#!/bin/bash\nset -euo pipefail\ncd "$1"\nshift\nexec "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        cpu_only = bool(resources.get("cpu_only"))
        from annotator_platform.config import get_settings

        sched = get_settings().scheduler
        partition = resources.get(
            "partition",
            sched.cpu_partition if cpu_only and getattr(sched, "cpu_partition", None) else self.partition,
        )
        gres = "" if cpu_only else resources.get("gres", self.gres)
        cmd = [
            "python",
            self.submit_job_path,
            f"--partition={partition}",
        ]
        if gres:
            cmd.append(f"--gres={gres}")
        for k, v in resources.get("extra_flags", {}).items():
            cmd.append(f"--{k}={v}")
        cmd.extend(["bash", "--", str(wrapper), str(workdir), *command])
        # Never interpolate unsanitized client strings into shell
        for part in command:
            if any(c in part for c in [";", "|", "&", "`", "$(", "\n"]):
                raise ValueError("Unsafe command token rejected")
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr or proc.stdout or "submit_job failed")
        # Expect job id on stdout
        import re

        match = re.search(r"Submitted batch job (\d+)", proc.stdout)
        if not match:
            raise RuntimeError("Submission output did not contain a valid Slurm job ID")
        sched_id = match.group(1)
        (workdir / "scheduler_id").write_text(sched_id, encoding="utf-8")
        return SubmitResult(scheduler_id=sched_id, log_path=str(log_path))

    def status(self, scheduler_id: str) -> str:
        proc = subprocess.run(
            ["squeue", "-j", scheduler_id, "-h"], capture_output=True, text=True
        )
        if proc.returncode != 0:
            return "unknown"
        if proc.stdout.strip():
            return "running"
        accounting = subprocess.run(
            [
                "sacct",
                "-j",
                scheduler_id,
                "--noheader",
                "--parsable2",
                "--format=State,ExitCode",
            ],
            capture_output=True,
            text=True,
        )
        if accounting.returncode != 0 or not accounting.stdout.strip():
            return "unknown"
        state, exitcode = accounting.stdout.strip().splitlines()[0].split("|")[:2]
        if state.startswith("COMPLETED") and exitcode == "0:0":
            return "completed"
        if state.startswith("CANCELLED"):
            return "canceled"
        return "failed"

    def details(self, scheduler_id: str) -> dict[str, Any]:
        return slurm_job_details(scheduler_id)

    def cancel(self, scheduler_id: str) -> None:
        subprocess.run(["scancel", scheduler_id], check=False)


class SlurmScheduler(SchedulerAdapter):
    def __init__(self, settings) -> None:
        self.settings = settings

    def submit(
        self, job_id: str, command: list[str], workdir: Path, resources: dict[str, Any]
    ) -> SubmitResult:
        workdir.mkdir(parents=True, exist_ok=True)
        script = workdir / "job.sbatch"
        script.write_text(
            '#!/bin/bash\nset -euo pipefail\n'
            'export OMP_NUM_THREADS="$SLURM_CPUS_PER_TASK" MKL_NUM_THREADS="$SLURM_CPUS_PER_TASK"\n'
            'exec "$@"\n',
            encoding="utf-8",
        )
        cpu_only = resources.get("cpu_only", False)
        partition = self.settings.cpu_partition if cpu_only else self.settings.default_partition
        duration = self.settings.cpu_time if cpu_only else self.settings.gpu_time
        log_path = workdir / "job.log"
        args = [
            "sbatch", "--parsable", f"--job-name=annotator-{job_id[:8]}",
            "--nodes=1", "--ntasks=1", "--cpus-per-task=2",
            f"--mem={'8G' if cpu_only else '16G'}", f"--time={duration}",
            f"--output={log_path}", f"--chdir={workdir}", f"--partition={partition}",
        ]
        if not cpu_only and self.settings.default_gres:
            args.append(f"--gres={self.settings.default_gres}")
        proc = subprocess.run(
            [*args, str(script), *command], capture_output=True, text=True, timeout=30
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or "Slurm submission failed")
        sched_id = proc.stdout.strip().split(";", 1)[0]
        if not sched_id.isdecimal():
            raise RuntimeError("Slurm did not return a job ID")
        return SubmitResult(scheduler_id=sched_id, log_path=str(log_path))

    def status(self, scheduler_id: str) -> str:
        proc = subprocess.run(
            ["squeue", "-j", scheduler_id, "-h", "-o", "%T"], capture_output=True, text=True, timeout=15
        )
        if proc.returncode != 0:
            return "unknown"
        if proc.stdout.strip():
            return "queued" if proc.stdout.strip() in {"PENDING", "CONFIGURING"} else "running"
        accounting = subprocess.run(
            [
                "sacct",
                "-j",
                scheduler_id,
                "--noheader",
                "--parsable2",
                "--format=State,ExitCode",
            ],
            capture_output=True,
            text=True,
        )
        if accounting.returncode != 0 or not accounting.stdout.strip():
            return "unknown"
        state, exitcode = accounting.stdout.strip().splitlines()[0].split("|")[:2]
        if state.startswith("COMPLETED") and exitcode == "0:0":
            return "completed"
        if state.startswith("CANCELLED"):
            return "canceled"
        return "failed"

    def details(self, scheduler_id: str) -> dict[str, Any]:
        return slurm_job_details(scheduler_id)

    def cancel(self, scheduler_id: str) -> None:
        subprocess.run(["scancel", scheduler_id], check=False)


def get_scheduler() -> SchedulerAdapter:
    from annotator_platform.config import get_settings

    settings = get_settings()
    if settings.scheduler.adapter == "submit_job":
        return SubmitJobScheduler(
            settings.scheduler.submit_job_path,
            settings.scheduler.default_partition,
            settings.scheduler.default_gres,
        )
    if settings.scheduler.adapter == "slurm":
        return SlurmScheduler(settings.scheduler)
    global _local_scheduler
    if _local_scheduler is None:
        _local_scheduler = LocalScheduler()
    return _local_scheduler


_local_scheduler = None
