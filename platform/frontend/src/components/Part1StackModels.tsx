import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api } from "../lib/api";

type Model = { id: string; name: string; architecture: string; label?: string; seed?: boolean };
type Run = {
  id: string;
  name: string;
  status: string;
  scope?: string;
  plane_id?: string;
  batch_id?: string;
  total?: number;
  error?: string;
  created_at?: string | null;
};

/**
 * Stack-level Models menu: run on whole stack, commit/delete selected run, link to train.
 */
export function Part1StackModels({
  projectId,
  stackId,
  tileSize,
  overlap,
  onChanged,
  onError,
  onNotify,
}: {
  projectId: string;
  stackId: string;
  tileSize: number;
  overlap: number;
  onChanged: () => void;
  onError: (s: string) => void;
  onNotify: (s: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [models, setModels] = useState<Model[]>([]);
  const [modelId, setModelId] = useState("");
  const [runs, setRuns] = useState<Run[]>([]);
  const [runId, setRunId] = useState("");
  const [busy, setBusy] = useState(false);
  const [threshold, setThreshold] = useState(0.4);
  const [watching, setWatching] = useState<string[]>([]);
  const [watchInfo, setWatchInfo] = useState<Record<string, { status: string; phase?: string; progress?: number | null; windows_done?: number; windows_total?: number; error?: string }>>({});

  async function refresh() {
    const catalog = await api<{ models: Model[] }>("/api/models?stage=part1");
    setModels(catalog.models || []);
    if (!modelId && catalog.models?.length) setModelId(catalog.models[0].id);
    const list = await api<Run[]>(`/api/stacks/${stackId}/part1/runs`);
    setRuns(list);
  }

  useEffect(() => {
    if (!open) return;
    refresh().catch((e) => onError(String(e.message || e)));
  }, [open, stackId]);

  useEffect(() => {
    if (!watching.length) return;
    const poll = () => {
      Promise.all(
        watching.map((id) =>
          api<{
            id: string;
            status: string;
            error?: string;
            phase?: string;
            progress?: number | null;
            windows_done?: number;
            windows_total?: number;
            force_cpu?: boolean;
            fallback_from?: string;
          }>(`/api/part1/runs/${id}`).then((r) => ({ requested: id, ...r })),
        ),
      )
        .then((rows) => {
          const remapped = rows.map((r) => r.id);
          if (remapped.some((id, i) => id !== watching[i])) {
            for (const r of rows) {
              if (r.fallback_from) onNotify(`GPU queue busy — switched run ${r.id.slice(0, 8)} to CPU.`);
            }
            setWatching(remapped);
          }
          const next: typeof watchInfo = {};
          for (const r of rows) next[r.id] = r;
          setWatchInfo(next);
          const done = rows.filter((r) => r.status === "completed" || r.status === "failed" || r.status === "canceled");
          if (done.length) {
            for (const r of done) {
              onNotify(
                r.status === "completed"
                  ? `Model run ${r.id.slice(0, 8)} finished`
                  : `Model run ${r.id.slice(0, 8)} ${r.status}${r.error ? ": " + r.error : ""}`,
              );
            }
            const doneIds = new Set(done.map((d) => d.id));
            setWatching((prev) => prev.filter((id) => !doneIds.has(id)));
            refresh().catch(() => {});
            onChanged();
          }
        })
        .catch(() => {});
    };
    poll();
    const timer = setInterval(poll, 2500);
    return () => clearInterval(timer);
  }, [watching.join("|")]);

  async function runStack() {
    if (!modelId) return;
    setBusy(true);
    try {
      const res = await api<{ runs: { id: string }[] }>(`/api/stacks/${stackId}/part1/runs`, {
        method: "POST",
        body: JSON.stringify({ model_id: modelId, scope: "stack", tile_size: tileSize, overlap }),
      });
      const ids = (res.runs || []).map((r) => r.id);
      setWatching((prev) => [...new Set([...prev, ...ids])]);
      onNotify(`Started ${ids.length} stack run(s). You will be notified when complete.`);
      await refresh();
    } catch (e: any) {
      onError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function commitAll() {
    if (!runId) return;
    setBusy(true);
    try {
      await api(`/api/stacks/${stackId}/part1/runs/${runId}/commit`, {
        method: "POST",
        body: JSON.stringify({ threshold }),
      });
      onNotify("Committed pending proposals for this run on open tiles.");
      onChanged();
    } catch (e: any) {
      onError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function deleteRun() {
    if (!runId) return;
    if (!confirm("Delete this model run and its proposals for the stack?")) return;
    setBusy(true);
    try {
      await api(`/api/part1/runs/${runId}?remove_boxes=false`, { method: "DELETE" });
      setRunId("");
      onNotify("Run deleted.");
      await refresh();
      onChanged();
    } catch (e: any) {
      onError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  const completed = runs.filter((r) => r.status === "completed");

  return (
    <div className="part1-models-panel">
      <button type="button" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        Models
      </button>
      {open && (
        <div className="card" style={{ marginTop: "0.5rem", display: "grid", gap: "0.5rem", maxWidth: 520 }}>
          <label>
            Model
            <select value={modelId} onChange={(e) => setModelId(e.target.value)}>
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                  {m.seed ? " (seed)" : ""}
                </option>
              ))}
            </select>
          </label>
          <button type="button" className="primary" disabled={busy || !modelId} onClick={() => void runStack()}>
            Run on whole stack
          </button>
          <label>
            Completed run
            <select value={runId} onChange={(e) => setRunId(e.target.value)}>
              <option value="">Select a run…</option>
              {completed.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name} · {r.scope} · {r.id.slice(0, 8)}
                </option>
              ))}
            </select>
          </label>
          <label>
            Confidence threshold
            <input
              type="number"
              min={0.05}
              max={1}
              step={0.05}
              value={threshold}
              onChange={(e) => setThreshold(Number(e.target.value))}
            />
          </label>
          <div style={{ display: "flex", gap: "0.5rem", flexWrap: "wrap" }}>
            <button type="button" disabled={busy || !runId} onClick={() => void commitAll()}>
              Commit all (this run)
            </button>
            <button type="button" disabled={busy || !runId} onClick={() => void deleteRun()}>
              Delete run
            </button>
            <Link to={`/projects/${projectId}/train`}>Train model</Link>
          </div>
          {watching.length > 0 && (
            <div className="muted" style={{ display: "grid", gap: "0.25rem" }}>
              {watching.map((id) => {
                const info = watchInfo[id];
                const phase = (info?.phase || info?.status || "queued").toLowerCase();
                const pct =
                  info?.progress != null && Number.isFinite(info.progress)
                    ? Math.round(Math.max(0, Math.min(1, info.progress)) * 100)
                    : null;
                let label = `${id.slice(0, 8)} · ${phase}`;
                if (pct != null) label += ` · ${pct}%`;
                if ((info?.windows_total || 0) > 0) {
                  label += ` (${info?.windows_done ?? 0}/${info?.windows_total})`;
                }
                return <p key={id} style={{ margin: 0 }}>{label}</p>;
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
