import { useEffect, useMemo, useState } from "react";
import { api } from "../lib/api";

type Counts = Record<string, { pending: number; committed: number; discarded: number }>;
type Run = {
  id: string;
  name: string;
  family: string;
  scope: string;
  status: string;
  completed: number;
  total: number;
  created_at: string | null;
  error?: string;
};
type Model = { id: string; name: string; architecture: string; label?: string };
type Action = "commit" | "undo-commit" | "delete-run" | "delete-detector";

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

function describe(action: Action, out: any) {
  const removed = out.removed ? ` ${plural(out.removed, "box", "boxes")} it committed removed.` : "";
  if (action === "delete-run") return "Run deleted." + removed;
  if (action === "delete-detector") return `Detector ${out.name} deleted with ${plural(out.runs, "run", "runs")}.` + removed;
  if (action === "undo-commit") {
    return (
      `${plural(out.removed, "box", "boxes")} removed from ${plural(out.tiles_changed, "tile", "tiles")}.` +
      (out.skipped_complete ? ` ${plural(out.skipped_complete, "box", "boxes")} on ${plural(out.complete_tiles, "complete tile", "complete tiles")} kept.` : "")
    );
  }
  return (
    `${plural(out.committed, "box", "boxes")} committed on ${plural(out.tiles_changed, "tile", "tiles")}.` +
    (out.duplicates ? ` ${plural(out.duplicates, "duplicate", "duplicates")} of existing boxes skipped.` : "") +
    (out.skipped_complete ? ` ${plural(out.skipped_complete, "proposal", "proposals")} on ${plural(out.complete_tiles, "complete tile", "complete tiles")} skipped.` : "") +
    (out.conflicts ? ` ${plural(out.conflicts, "proposal", "proposals")} on tiles that changed meanwhile were left pending; run it again.` : "")
  );
}

/**
 * Detectors and their saved runs for one plane: run a detector on the whole plane, then commit a
 * run's boxes as ordinary boxes, undo that, or delete the run. Detectors can be deleted for good.
 */
export function ModelResults({
  project,
  stackId,
  planeId,
  tiles,
  onChanged,
  onError,
}: {
  project: string;
  stackId: string;
  planeId: string;
  tiles: { id: string; complete: boolean }[];
  onChanged: () => void;
  onError: (message: string) => void;
}) {
  const [models, setModels] = useState<Model[]>([]);
  const [files, setFiles] = useState<string[]>([]);
  const [model, setModel] = useState("");
  const [file, setFile] = useState("");
  const [name, setName] = useState("");
  const [runs, setRuns] = useState<Run[]>([]);
  const [runId, setRunId] = useState("");
  const [threshold, setThreshold] = useState(0.4);
  const [counts, setCounts] = useState<Counts>({});
  const [confirm, setConfirm] = useState<Action | null>(null);
  const [removeBoxes, setRemoveBoxes] = useState(false);
  const [working, setWorking] = useState(false);
  const [outcome, setOutcome] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [catalog, setCatalog] = useState(0);
  const [preparing, setPreparing] = useState(false);
  const run = runs.find((r) => r.id === runId);
  const finished = run?.status === "completed";
  const detector = models.find((m) => m.id === model);

  useEffect(() => {
    api(`/api/projects/${project}/box-detectors`)
      .then((c) => {
        setModels(c.models);
        setFiles(c.files ?? []);
        setModel((current) => (c.models.some((m: Model) => m.id === current) ? current : ""));
      })
      .catch((e) => onError(e.message));
  }, [project, catalog]);

  useEffect(() => {
    setRuns([]);
    setRunId("");
    setOutcome("");
  }, [stackId, planeId]);

  useEffect(() => {
    let active = true;
    const load = () =>
      api(`/api/stacks/${stackId}/planes/${planeId}/detector-runs`)
        .then((rows: Run[]) => {
          if (!active) return;
          setRuns(rows);
          setRunId((current) => (rows.some((r) => r.id === current) ? current : ""));
        })
        .catch((e) => active && onError(e.message));
    load();
    const timer = setInterval(load, 6000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [stackId, planeId, refresh]);

  useEffect(() => {
    let active = true;
    setConfirm(null);
    setCounts({});
    setPreparing(false);
    if (!runId || !finished) return;
    let timer: ReturnType<typeof setTimeout> | undefined;
    api(`/api/stacks/${stackId}/detector-runs/${runId}/summary?threshold=${threshold}`)
      .then((s) => {
        if (!active) return;
        setCounts(s.tiles);
        setPreparing(!!s.preparing);
        if (s.preparing) timer = setTimeout(() => active && setRefresh((n) => n + 1), 4000);
      })
      .catch((e) => active && onError(e.message));
    return () => {
      active = false;
      if (timer) clearTimeout(timer);
    };
  }, [stackId, runId, finished, threshold, refresh]);

  const complete = useMemo(() => new Set(tiles.filter((t) => t.complete).map((t) => t.id)), [tiles]);
  const totals = useMemo(() => {
    const sum = { pending: 0, committed: 0, pendingOpen: 0, pendingTiles: 0, pendingComplete: 0, completeTiles: 0 };
    for (const [id, c] of Object.entries(counts)) {
      sum.pending += c.pending;
      sum.committed += c.committed;
      if (c.pending && complete.has(id)) {
        sum.pendingComplete += c.pending;
        sum.completeTiles += 1;
      } else if (c.pending) {
        sum.pendingOpen += c.pending;
        sum.pendingTiles += 1;
      }
    }
    return sum;
  }, [counts, complete]);

  async function startRun() {
    const first = tiles[0];
    if (!first || !detector) return;
    setWorking(true);
    setOutcome("");
    try {
      const job = await api(`/api/detection-tiles/${first.id}/detector-runs`, {
        method: "POST",
        body: JSON.stringify({ model_id: detector.id, family: detector.architecture, scope: "plane" }),
      });
      if (job.error) throw Error(job.error);
      setRunId(job.id);
      setRefresh((n) => n + 1);
      setOutcome(`Run of ${detector.name} submitted (${job.status}).`);
    } catch (e: any) {
      onError(e.message);
    } finally {
      setWorking(false);
    }
  }

  async function register() {
    setWorking(true);
    setOutcome("");
    try {
      const job = await api(`/api/projects/${project}/box-detectors`, {
        method: "POST",
        body: JSON.stringify({ checkpoint: file, name: name.trim(), family: "cellfinder-v1.2" }),
      });
      if (job.error) throw Error(job.error);
      setOutcome(`Checking ${name.trim()} (${job.status}). It appears under Detector once it is validated.`);
      setFile("");
      setName("");
      setTimeout(() => setCatalog((n) => n + 1), 30000);
    } catch (e: any) {
      onError(e.message);
    } finally {
      setWorking(false);
    }
  }

  async function retry() {
    const first = tiles[0];
    if (!first || !run) return;
    try {
      const job = await api(`/api/detection-tiles/${first.id}/detector-runs/${run.id}/retry`, { method: "POST" });
      setRunId(job.id);
      setRefresh((n) => n + 1);
    } catch (e: any) {
      onError(e.message);
    }
  }

  async function apply(action: Action) {
    setWorking(true);
    setConfirm(null);
    setOutcome("");
    try {
      const keep = `remove_boxes=${removeBoxes}`;
      const out =
        action === "delete-run"
          ? await api(`/api/stacks/${stackId}/detector-runs/${runId}?${keep}`, { method: "DELETE" })
          : action === "delete-detector"
            ? await api(`/api/projects/${project}/box-detectors/${model}?${keep}`, { method: "DELETE" })
            : await api(`/api/stacks/${stackId}/detector-runs/${runId}/${action}`, {
                method: "POST",
                body: JSON.stringify({ threshold }),
              });
      setOutcome(describe(action, out));
      if (action === "delete-run") setRunId("");
      if (action === "delete-detector") {
        setModel("");
        setCatalog((n) => n + 1);
      }
      setRemoveBoxes(false);
      setRefresh((n) => n + 1);
      onChanged();
    } catch (e: any) {
      onError(e.message);
    } finally {
      setWorking(false);
    }
  }

  function ask(action: Action) {
    setRemoveBoxes(false);
    setConfirm(action);
  }

  const question = {
    commit:
      `Commit ${plural(totals.pendingOpen, "box", "boxes")} (confidence ≥ ${threshold}) on ${plural(totals.pendingTiles, "tile", "tiles")} as ordinary boxes?` +
      (totals.pendingComplete ? ` ${plural(totals.pendingComplete, "box", "boxes")} on ${plural(totals.completeTiles, "complete tile", "complete tiles")} will be skipped.` : ""),
    "undo-commit": `Remove the ${plural(totals.committed, "box", "boxes")} this run committed? Boxes on complete tiles are kept.`,
    "delete-run": `Delete this run of ${run?.name} for good? Its proposals and files are removed and it disappears from every list.`,
    "delete-detector": `Delete the detector ${detector?.name} for good? All of its runs in this project are deleted too and it is no longer offered. Its weight file on the cluster is not touched.`,
  };
  const busy = working || !finished || preparing;

  return (
    <section className="model-results" data-testid="model-results">
      <h2>Model results</h2>
      <div className="detector-controls">
        <label>
          Detector{" "}
          <select value={model} onChange={(e) => setModel(e.target.value)}>
            <option value="">Choose detector</option>
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name} / {m.label ?? m.architecture}
              </option>
            ))}
          </select>
        </label>
        <button disabled={!detector || working || !tiles.length} onClick={() => void startRun()}>
          Run on whole plane
        </button>
        <button disabled={!detector || working} onClick={() => ask("delete-detector")}>
          Delete detector
        </button>
      </div>
      {files.length > 0 && (
        <details>
          <summary>Add a CellFinder checkpoint</summary>
          <div className="detector-controls">
            <select aria-label="Cluster checkpoint" value={file} onChange={(e) => setFile(e.target.value)}>
              <option value="">Choose cluster file</option>
              {files.map((f) => (
                <option key={f}>{f}</option>
              ))}
            </select>
            <input aria-label="Version name" placeholder="Version name" value={name} onChange={(e) => setName(e.target.value)} />
            <button disabled={!file || !name.trim() || working} onClick={() => void register()}>
              Validate and add
            </button>
          </div>
        </details>
      )}
      <div className="detector-controls">
        <label>
          Run{" "}
          <select value={runId} onChange={(e) => setRunId(e.target.value)} aria-label="Saved run">
            <option value="">{runs.length ? "Choose run" : "No runs on this plane"}</option>
            {runs.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name} · {r.scope === "plane" ? "whole plane" : "tile"} · {r.created_at?.slice(0, 10) ?? ""}
                {r.status === "completed" ? "" : ` · ${r.status} ${r.completed}/${r.total}`}
              </option>
            ))}
          </select>
        </label>
        {run && (
          <label>
            Minimum confidence{" "}
            <input
              type="number"
              step=".05"
              min=".05"
              max="1"
              value={threshold}
              onChange={(e) => setThreshold(Math.min(1, Math.max(0.05, Number(e.target.value) || 0.4)))}
            />
          </label>
        )}
      </div>
      {run && !finished && (
        <p className="help">
          {run.status === "failed" || run.status === "canceled" ? (
            <>
              Run {run.status}. {run.error ?? ""} <button onClick={() => void retry()}>Retry</button>
            </>
          ) : (
            `Run ${run.status}: ${run.completed}/${run.total} tiles done. Results appear when it finishes.`
          )}
        </p>
      )}
      {run && finished && preparing && <p className="help">Preparing this run's results (once per run; large runs can take a few minutes)…</p>}
      {run && finished && !preparing && (
        <p className="counts">
          {totals.pending} boxes not committed yet · {totals.committed} committed
        </p>
      )}
      {run && (
        <div className="detector-controls">
          <button disabled={busy || !totals.pendingOpen} onClick={() => ask("commit")}>
            Commit all ({totals.pendingOpen})
          </button>
          <button disabled={busy || !totals.committed} onClick={() => ask("undo-commit")}>
            Undo commit ({totals.committed})
          </button>
          <button disabled={working || ["queued", "running", "waiting"].includes(run.status)} onClick={() => ask("delete-run")}>
            Delete run
          </button>
        </div>
      )}
      {confirm && (
        <div className="confirm-row" role="alertdialog">
          {question[confirm]}{" "}
          {(confirm === "delete-run" || confirm === "delete-detector") && (
            <label>
              <input type="checkbox" checked={removeBoxes} onChange={(e) => setRemoveBoxes(e.target.checked)} /> Also remove
              the boxes {confirm === "delete-run" ? "it" : "its runs"} committed
              {confirm === "delete-run" && totals.committed ? ` (${totals.committed})` : ""}
            </label>
          )}{" "}
          <button onClick={() => void apply(confirm)}>Confirm</button> <button onClick={() => setConfirm(null)}>Cancel</button>
        </div>
      )}
      {outcome && <output>{outcome}</output>}
    </section>
  );
}
