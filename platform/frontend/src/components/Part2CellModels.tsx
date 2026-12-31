import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { JobStatusPanel, type JobMonitor } from "./JobStatusPanel";
import { api } from "../lib/api";

type Model = { id: string; name: string; seed?: boolean };
type Run = { id: string; name: string; status: string; review?: string | null };

export function Part2CellModels({
  projectId,
  cellId,
  planeKey,
  complete,
  onProposalUrl,
  onAccepted,
  onError,
  onNotify,
}: {
  projectId: string;
  cellId: string;
  planeKey: string;
  complete: boolean;
  onProposalUrl: (url: string) => void;
  onAccepted: () => void;
  onError: (s: string) => void;
  onNotify: (s: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [models, setModels] = useState<Model[]>([]);
  const [modelId, setModelId] = useState("");
  const [runs, setRuns] = useState<Run[]>([]);
  const [runId, setRunId] = useState("");
  const [busy, setBusy] = useState(false);
  const [watchId, setWatchId] = useState("");
  const [watchInfo, setWatchInfo] = useState<JobMonitor | null>(null);

  async function loadCatalog() {
    const catalog = await api<{ models: Model[] }>("/api/models?stage=part2");
    setModels(catalog.models || []);
    if (!modelId && catalog.models?.length) setModelId(catalog.models[0].id);
  }

  async function loadRuns() {
    const list = await api<Run[]>(`/api/cell-sets/${cellId}/part2/runs`);
    const finished = list.filter((row) => row.status === "completed" && row.review !== "rejected");
    setRuns(finished);
    setRunId((prev) => (prev && finished.some((row) => row.id === prev) ? prev : finished[0]?.id || ""));
    return finished;
  }

  useEffect(() => {
    setRunId("");
    onProposalUrl("");
  }, [cellId]);

  useEffect(() => {
    if (!open) return;
    loadCatalog().catch((e) => onError(String(e.message || e)));
    loadRuns().catch((e) => onError(String(e.message || e)));
  }, [open, cellId]);

  useEffect(() => {
    if (!watchId) {
      setWatchInfo(null);
      return;
    }
    const poll = () => {
      api<JobMonitor>(`/api/part2/runs/${watchId}`)
        .then(async (row) => {
          setWatchInfo(row);
          if (row.status === "completed") {
            onNotify("Part 2 model run complete.");
            setWatchId("");
            setWatchInfo(null);
            setRunId(row.id || watchId);
            await loadRuns().catch(() => {});
          } else if (row.status === "failed" || row.status === "canceled") {
            onError(row.error || row.status);
            setWatchId("");
            setWatchInfo(null);
          }
        })
        .catch(() => {});
    };
    poll();
    const timer = setInterval(poll, 2000);
    return () => clearInterval(timer);
  }, [watchId]);

  useEffect(() => {
    if (!runId) {
      onProposalUrl("");
      return;
    }
    onProposalUrl(`/api/cell-sets/${cellId}/part2/runs/${runId}/proposal/${planeKey}`);
  }, [runId, cellId, planeKey]);

  async function start(scope: "cell" | "project") {
    setBusy(true);
    try {
      const started = await api<{ id: string; status: string }>(`/api/projects/${projectId}/part2/runs`, {
        method: "POST",
        body: JSON.stringify({ model_id: modelId, scope, cell_id: cellId }),
      });
      setWatchId(started.id);
      onNotify(scope === "cell" ? "Running the model on this cell…" : "Running the model on project cells…");
    } catch (e: unknown) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function accept() {
    if (!runId) return;
    setBusy(true);
    try {
      await api(`/api/cell-sets/${cellId}/part2/runs/${runId}/accept`, {
        method: "POST",
        body: JSON.stringify({ plane_key: planeKey }),
      });
      onNotify("Accepted the proposal into the plane mask.");
      onProposalUrl("");
      setRunId("");
      onAccepted();
    } catch (e: unknown) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function reject() {
    if (!runId) return;
    setBusy(true);
    try {
      await api(`/api/cell-sets/${cellId}/part2/runs/${runId}/reject`, { method: "POST" });
      onNotify("Rejected the proposal.");
      onProposalUrl("");
      setRunId("");
      await loadRuns();
    } catch (e: unknown) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="part1-models-panel tile-annotate-chrome guest-hidden dock-models-block">
      <div className="toolbar tile-chrome-bar">
        <button type="button" className={open ? "active" : ""} aria-expanded={open} onClick={() => setOpen((v) => !v)}>
          Models{watchId ? " · Running…" : ""}
        </button>
      </div>
      {open && (
        <div className="card tile-models-drawer train-section">
          <select value={modelId} onChange={(e) => setModelId(e.target.value)}>
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
                {m.seed ? " (seed)" : ""}
              </option>
            ))}
          </select>
          <div className="save-row">
            <button type="button" className="primary" disabled={busy || complete || !modelId || !!watchId} onClick={() => void start("cell")}>
              Run this cell
            </button>
            <button type="button" disabled={busy || !modelId || !!watchId} onClick={() => void start("project")}>
              Run project cells
            </button>
          </div>
          {watchId && watchInfo && <JobStatusPanel job={watchInfo} title="Part 2 run" />}
          {!runs.length ? (
            <p className="muted">No proposal runs for this cell yet.</p>
          ) : (
            <>
              <select value={runId} onChange={(e) => setRunId(e.target.value)} aria-label="Proposal overlay">
                <option value="">Hide proposal</option>
                {runs.map((row) => (
                  <option key={row.id} value={row.id}>
                    {row.name} · {row.id.slice(0, 8)}
                    {row.review ? ` · ${row.review}` : ""}
                  </option>
                ))}
              </select>
              <div className="save-row">
                <button type="button" disabled={busy || complete || !runId} onClick={() => void accept()}>
                  Accept proposal
                </button>
                <button type="button" disabled={busy || !runId} onClick={() => void reject()}>
                  Reject proposal
                </button>
              </div>
            </>
          )}
          <p className="muted">
            Proposals stay separate from the human mask until Accept. <Link to={`/projects/${projectId}/train`}>Train models</Link>
          </p>
        </div>
      )}
    </div>
  );
}
