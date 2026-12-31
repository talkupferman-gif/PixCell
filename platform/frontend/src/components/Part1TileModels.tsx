import { useEffect, useState, type ReactNode } from "react";
import { JobStatusPanel, type JobMonitor } from "./JobStatusPanel";
import { api } from "../lib/api";
import { PROPOSAL_COLOR } from "../lib/boxSources";

export type Overlay = {
  id: string;
  xyxy: number[];
  color: string;
  score: number;
  run: string;
  proposal: number;
  reviewed: boolean;
  owner: string | null;
  object_class?: string;
};

type Model = { id: string; name: string; seed?: boolean };
type Run = { id: string; name: string; status: string; created_at?: string | null; proposal_count?: number };

type RunStatus = JobMonitor & {
  force_cpu?: boolean;
  fallback_from?: string;
  fallback_reason?: string;
};

function progressLabel(r: RunStatus): string {
  const phase = (r.progress_detail?.phase || r.phase || r.status || "").toLowerCase();
  const fraction = r.progress_detail?.fraction ?? r.progress;
  const pct =
    fraction != null && Number.isFinite(fraction)
      ? Math.round(Math.max(0, Math.min(1, fraction)) * 100)
      : null;
  const windowsTotal = r.progress_detail?.windows_total ?? r.windows_total ?? 0;
  const windowsDone = r.progress_detail?.windows_done ?? r.windows_done ?? 0;
  const device = r.force_cpu ? "CPU" : "GPU";
  if (phase === "waiting" || phase === "queued") {
    return pct != null ? `Queued on ${device}… ${pct}%` : `Queued on ${device}…`;
  }
  if (phase === "running" || phase === "detecting") {
    if (pct != null && windowsTotal > 0) {
      return `Running on ${device}… ${pct}% (${windowsDone}/${windowsTotal})`;
    }
    return pct != null ? `Running on ${device}… ${pct}%` : `Running on ${device}…`;
  }
  return phase ? `${phase}…` : "Working…";
}

/**
 * Tile-level Models: collapsed by default; run on this tile or view proposals.
 */
export function Part1TileModels({
  stackId,
  tileId,
  version,
  complete,
  onOverlay,
  onTile,
  onError,
  onNotify,
  toolbarExtra,
}: {
  stackId: string;
  tileId: string;
  version: number;
  complete: boolean;
  onOverlay: (v: Overlay[]) => void;
  onTile: (tile: any) => void;
  onError: (s: string) => void;
  onNotify: (s: string) => void;
  /** Delete / EditorTools / other controls sharing the same chrome row. */
  toolbarExtra?: ReactNode;
}) {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<"run" | "view">("view");
  const [models, setModels] = useState<Model[]>([]);
  const [modelId, setModelId] = useState("");
  const [runs, setRuns] = useState<Run[]>([]);
  /** `undefined` = not chosen yet; `""` = explicit "No masks"; otherwise a run id. */
  const [runId, setRunId] = useState<string | undefined>(undefined);
  const [threshold, setThreshold] = useState(0.4);
  const [busy, setBusy] = useState(false);
  const [watchId, setWatchId] = useState("");
  const [watchInfo, setWatchInfo] = useState<RunStatus | null>(null);
  const [refresh, setRefresh] = useState(0);

  async function loadCatalog() {
    const catalog = await api<{ models: Model[] }>("/api/models?stage=part1");
    setModels(catalog.models || []);
    if (!modelId && catalog.models?.length) setModelId(catalog.models[0].id);
  }

  async function loadRuns() {
    // API already returns completed runs that have proposals on this tile.
    const list = await api<Run[]>(`/api/detection-tiles/${tileId}/part1/runs`);
    const finished = list.filter((r) => r.status === "completed");
    setRuns(finished);
    setRunId((prev) => {
      if (prev === "") return ""; // keep explicit "No masks"
      if (prev && finished.some((r) => r.id === prev)) return prev;
      if (prev === undefined) return finished[0]?.id; // first open: default to latest
      return finished[0]?.id || "";
    });
    return finished;
  }

  useEffect(() => {
    setRunId(undefined);
    onOverlay([]);
  }, [tileId]);

  useEffect(() => {
    if (!open) return;
    loadCatalog().catch((e) => onError(String(e.message || e)));
    loadRuns().catch((e) => onError(String(e.message || e)));
  }, [open, tileId]);

  useEffect(() => {
    if (!watchId) {
      setWatchInfo(null);
      return;
    }
    const poll = () => {
      api<RunStatus>(`/api/part1/runs/${watchId}`)
        .then(async (r) => {
          // Backend may cancel a stuck GPU queue job and return a new CPU job id.
          if (r.id && r.id !== watchId) {
            if (r.fallback_from) {
              onNotify("GPU queue busy — switched this run to CPU.");
            }
            setWatchId(r.id);
            setWatchInfo(r);
            return;
          }
          setWatchInfo(r);
          if (r.status === "completed") {
            onNotify("Tile model run complete.");
            setWatchId("");
            setWatchInfo(null);
            setTab("view");
            setRunId(r.id);
            await loadRuns().catch(() => {});
            setRefresh((n) => n + 1);
            setOpen(true);
          } else if (r.status === "failed" || r.status === "canceled") {
            onError(r.error || `Run ${r.status}`);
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

  // Keep run overlays while Models is collapsed / on another tab until the user
  // picks "No masks" in View previous runs (runId === "").
  useEffect(() => {
    let active = true;
    if (!runId) {
      onOverlay([]);
      return () => {
        active = false;
      };
    }
    api<any[]>(`/api/detection-tiles/${tileId}/part1/runs/${runId}/proposals?threshold=${threshold}`)
      .then((rows) => {
        if (!active) return;
        onOverlay(
          rows
            .filter((r) => !r.reviewed)
            .map((r) => ({
              id: `${runId}/${r.id}`,
              run: runId,
              proposal: r.id,
              xyxy: r.xyxy,
              reviewed: false,
              owner: r.owner,
              score: r.score,
              color: r.object_class === "fragment" ? "#d97706" : PROPOSAL_COLOR,
              object_class: r.object_class === "fragment" ? "fragment" : "whole_cell",
            })),
        );
      })
      .catch((e) => active && onError(e.message));
    return () => {
      active = false;
    };
  }, [runId, threshold, tileId, version, refresh]);

  async function runTile() {
    if (!modelId) return;
    setBusy(true);
    try {
      const res = await api<{ runs: { id: string }[] }>(`/api/stacks/${stackId}/part1/runs`, {
        method: "POST",
        body: JSON.stringify({ model_id: modelId, scope: "tile", tile_id: tileId }),
      });
      const id = res.runs?.[0]?.id;
      if (id) {
        setWatchId(id);
        setWatchInfo({ id, status: "queued", phase: "queued", progress: 0 });
        onNotify("Model run started on this tile…");
      }
    } catch (e: any) {
      onError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function commitTile() {
    if (!runId) return;
    setBusy(true);
    try {
      const out = await api(`/api/detection-tiles/${tileId}/part1/runs/${runId}/commit`, {
        method: "POST",
        body: JSON.stringify({ threshold, version }),
      });
      if (out.tile) onTile(out.tile);
      onNotify("Committed proposals on this tile.");
      setRefresh((n) => n + 1);
    } catch (e: any) {
      onError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function discardTile() {
    if (!runId) return;
    setBusy(true);
    try {
      const out = await api(`/api/detection-tiles/${tileId}/part1/runs/${runId}/discard`, {
        method: "POST",
        body: JSON.stringify({ threshold }),
      });
      if (out.tile) onTile(out.tile);
      onNotify("Deleted pending proposals on this tile.");
      setRefresh((n) => n + 1);
    } catch (e: any) {
      onError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function deleteRun() {
    if (!runId) return;
    if (!confirm("Delete this run and its proposals?")) return;
    setBusy(true);
    try {
      await api(`/api/part1/runs/${runId}`, { method: "DELETE" });
      setRunId("");
      onOverlay([]);
      await loadRuns();
      onNotify("Run deleted.");
    } catch (e: any) {
      onError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="part1-models-panel tile-annotate-chrome guest-hidden">
      <div className="toolbar tile-chrome-bar">
        <button
          type="button"
          className={open ? "active" : ""}
          aria-expanded={open}
          onClick={() => setOpen((v) => !v)}
        >
          Models{watchId ? ` · ${watchInfo ? progressLabel(watchInfo) : "Running…"}` : ""}
        </button>
        {toolbarExtra}
      </div>
      {open && (
        <div className="card tile-models-drawer train-section">
          <div className="save-row">
            <button type="button" className={tab === "run" ? "active" : ""} onClick={() => setTab("run")}>
              Run on this tile
            </button>
            <button type="button" className={tab === "view" ? "active" : ""} onClick={() => setTab("view")}>
              View previous runs
            </button>
          </div>
          {tab === "run" && (
            <>
              <select value={modelId} onChange={(e) => setModelId(e.target.value)}>
                {models.map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </select>
              <button type="button" className="primary" disabled={busy || complete || !modelId || !!watchId} onClick={() => void runTile()}>
                Run
              </button>
              {watchId && watchInfo && <JobStatusPanel job={watchInfo} title="Detector run" />}
            </>
          )}
          {tab === "view" && (
            <>
              {!runs.length ? (
                <p className="muted">No previous runs available for this tile.</p>
              ) : (
                <>
                  <select
                    value={runId ?? ""}
                    onChange={(e) => setRunId(e.target.value)}
                    aria-label="Previous run overlay"
                  >
                    <option value="">No masks</option>
                    {runs.map((r) => (
                      <option key={r.id} value={r.id}>
                        {r.name} · {r.id.slice(0, 8)}
                        {r.proposal_count != null ? ` · ${r.proposal_count} boxes` : ""}
                      </option>
                    ))}
                  </select>
                  <label>
                    Threshold
                    <input
                      type="number"
                      min={0.05}
                      max={1}
                      step={0.05}
                      value={threshold}
                      onChange={(e) => setThreshold(Number(e.target.value))}
                    />
                  </label>
                  <div className="save-row">
                    <button type="button" disabled={busy || complete || !runId} onClick={() => void commitTile()}>
                      Commit all on tile
                    </button>
                    <button type="button" disabled={busy || !runId} onClick={() => void discardTile()}>
                      Delete proposals
                    </button>
                    <button type="button" disabled={busy || !runId} onClick={() => void deleteRun()}>
                      Delete run
                    </button>
                  </div>
                </>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
