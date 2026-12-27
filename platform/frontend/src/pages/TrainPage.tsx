import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { JobStatusPanel, type JobMonitor } from "../components/JobStatusPanel";
import { TrainComparison, type TrainSummary } from "../components/TrainComparison";
import { api } from "../lib/api";

type Model = { id: string; name: string; architecture: string; seed?: boolean; finetunable?: boolean };
type TrainTile = {
  id: string;
  label: string;
  box_count: number;
  stack_name?: string;
  plane_label?: string;
  col?: number;
  row?: number;
};
type Field = {
  key: string;
  type: string;
  default: string | number | boolean;
  label: string;
  help?: string;
  min?: number;
  max?: number;
};
type TrainStatus = JobMonitor & {
  summary?: TrainSummary | null;
  parent_name?: string | null;
  parent_id?: string | null;
  train_label?: string | null;
};
type CellSetRow = {
  id: string;
  label?: string;
  complete?: boolean;
};

export default function TrainPage() {
  const { projectId } = useParams();
  const [models, setModels] = useState<Model[]>([]);
  const [parent, setParent] = useState("");
  const [allTiles, setAllTiles] = useState<TrainTile[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [editing, setEditing] = useState(false);
  const [schema, setSchema] = useState<Field[]>([]);
  const [hp, setHp] = useState<Record<string, string | number | boolean>>({});
  const [trainId, setTrainId] = useState("");
  const [trainJob, setTrainJob] = useState<JobMonitor | null>(null);
  const [morphJobId, setMorphJobId] = useState("");
  const [morphJob, setMorphJob] = useState<JobMonitor | null>(null);
  const [summary, setSummary] = useState<TrainSummary | null>(null);
  const [parentName, setParentName] = useState("");
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [morphCells, setMorphCells] = useState<CellSetRow[]>([]);
  const [selectedCells, setSelectedCells] = useState<Set<string>>(new Set());
  const [valFraction, setValFraction] = useState(0.2);

  async function loadDefaults(modelId?: string) {
    const q = modelId ? `?model_id=${encodeURIComponent(modelId)}` : "";
    const res = await api<{
      tile_ids: string[];
      tiles?: TrainTile[];
      schema: Field[];
      models: Model[];
      family: string;
    }>(`/api/projects/${projectId}/part1/train/defaults${q}`);
    setModels(res.models || []);
    const tiles =
      res.tiles?.length
        ? res.tiles
        : (res.tile_ids || []).map((id) => ({ id, label: id.slice(0, 12) + "…", box_count: 0 }));
    setAllTiles(tiles);
    setSelected(new Set(tiles.map((t) => t.id)));
    setSchema(res.schema || []);
    const next: Record<string, string | number | boolean> = {};
    for (const f of res.schema || []) next[f.key] = f.default;
    setHp(next);
    if (!parent && res.models?.length) {
      const first = res.models.find((m) => m.finetunable !== false) || res.models[0];
      setParent(first.id);
      setSaveName(first.name.replace(/\s+/g, "-").toLowerCase() + "-ft");
    }
  }

  useEffect(() => {
    loadDefaults().catch((e) => setError(String(e.message || e)));
    api<CellSetRow[]>(`/api/projects/${projectId}/cell-sets`)
      .then((c) => setMorphCells(c.filter((row) => row.complete)))
      .catch(() => {});
  }, [projectId]);

  useEffect(() => {
    if (!parent) return;
    loadDefaults(parent).catch((e) => setError(String(e.message || e)));
  }, [parent]);

  useEffect(() => {
    if (!trainId || summary) return;
    const poll = () => {
      api<TrainStatus>(`/api/part1/train/${trainId}`)
        .then((s) => {
          setTrainJob(s);
          setStatus(`Training ${s.status}`);
          if (s.parent_name) setParentName(s.parent_name);
          if (s.summary) {
            setSummary({
              ...s.summary,
              parent_name: s.summary.parent_name || s.parent_name,
              parent_id: s.summary.parent_id || s.parent_id,
              train_label: s.summary.train_label || s.train_label || undefined,
            });
          }
          if (s.status === "failed" || s.status === "canceled") {
            setError(s.error || s.status);
          }
        })
        .catch((e) => setError(String(e.message || e)));
    };
    poll();
    const timer = setInterval(poll, 2500);
    return () => clearInterval(timer);
  }, [trainId, summary]);

  useEffect(() => {
    if (!morphJobId) return;
    const poll = () => {
      api<JobMonitor>(`/api/jobs/${morphJobId}`)
        .then((s) => {
          setMorphJob(s);
          setStatus(`Morphology ${s.status}`);
          if (s.status === "failed" || s.status === "canceled") {
            setError(s.error || s.status);
          }
        })
        .catch((e) => setError(String(e.message || e)));
    };
    poll();
    const timer = setInterval(poll, 2500);
    return () => clearInterval(timer);
  }, [morphJobId]);

  const parentModel = useMemo(() => models.find((m) => m.id === parent), [models, parent]);

  function toggleTile(id: string) {
    const next = new Set(selected);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setSelected(next);
  }

  async function start() {
    setBusy(true);
    setError("");
    setSummary(null);
    try {
      const res = await api<{ id: string; status: string }>(`/api/projects/${projectId}/part1/train`, {
        method: "POST",
        body: JSON.stringify({
          model_id: parent,
          tile_ids: [...selected],
          hyperparameters: hp,
          name_hint: saveName || parentModel?.name,
        }),
      });
      setTrainId(res.id);
      setTrainJob({ id: res.id, status: res.status });
      setParentName(parentModel?.name || "");
      setStatus(`Training job ${res.id} · ${res.status}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function save() {
    if (!trainId || !saveName.trim()) return;
    if (!confirm(`Save as “${saveName.trim()}”? Same name replaces existing weights.`)) return;
    setBusy(true);
    try {
      const res = await api<{ name: string }>(`/api/part1/train/${trainId}/save`, {
        method: "POST",
        body: JSON.stringify({ name: saveName.trim() }),
      });
      setStatus(`Saved model ${res.name}`);
      setSummary(null);
      setTrainId("");
      setTrainJob(null);
      await loadDefaults(parent);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function discard() {
    if (!trainId) return;
    if (!confirm("Discard this training run? Everything created for it will be removed.")) return;
    setBusy(true);
    try {
      await api(`/api/part1/train/${trainId}/discard`, { method: "POST" });
      setStatus("Training discarded");
      setSummary(null);
      setTrainId("");
      setTrainJob(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function trainSegmenter() {
    setBusy(true);
    setError("");
    try {
      const res = await api<{ id: string; status: string }>(`/api/projects/${projectId}/jobs/train-segmenter`, {
        method: "POST",
        body: JSON.stringify({ cell_ids: [...selectedCells], val_fraction: valFraction }),
      });
      setMorphJobId(res.id);
      setMorphJob({ id: res.id, status: res.status });
      setStatus(`Morphology job ${res.id} · ${res.status}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ padding: "1rem", display: "grid", gap: "1rem", maxWidth: 1100 }}>
      <div>
        <Link to={`/projects/${projectId}`}>← Project</Link>
        <h2>Train models</h2>
        <p className="muted">
          Part 1 fine-tunes box detectors from complete tiles. After training, review the summary then Save or Discard.
          Morphology (Part 2) stays separate below.
        </p>
      </div>
      {error && <div className="status-pill bad">{error}</div>}
      {status && !trainJob && !morphJob && <div className="status-pill">{status}</div>}
      {trainJob && <JobStatusPanel job={trainJob} title="Part 1 training" />}
      {morphJob && <JobStatusPanel job={morphJob} title="Part 2 morphology training" />}

      <section className="card" style={{ display: "grid", gap: "0.75rem" }}>
        <h3>Part 1 · Box detector</h3>
        <label>
          Starting model
          <select value={parent} onChange={(e) => setParent(e.target.value)}>
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
                {m.seed ? " (seed)" : ""}
              </option>
            ))}
          </select>
        </label>

        <div>
          <div style={{ display: "flex", gap: "0.5rem", alignItems: "center", flexWrap: "wrap" }}>
            <strong>Training tiles</strong>
            <span className="muted">
              {selected.size} / {allTiles.length} complete tiles
              {allTiles.length
                ? ` · ${allTiles.filter((t) => selected.has(t.id)).reduce((n, t) => n + (t.box_count || 0), 0)} boxes selected`
                : ""}
            </span>
            <button type="button" onClick={() => setEditing((v) => !v)}>
              {editing ? "Done editing" : "Edit training data"}
            </button>
          </div>
          {editing && (
            <div style={{ maxHeight: 260, overflow: "auto", marginTop: "0.5rem" }}>
              {allTiles.map((tile) => (
                <label key={tile.id} style={{ display: "flex", gap: "0.5rem", alignItems: "baseline", padding: "0.15rem 0" }}>
                  <input type="checkbox" checked={selected.has(tile.id)} onChange={() => toggleTile(tile.id)} />
                  <span>
                    {tile.label}
                    <span className="muted">
                      {" "}
                      · {tile.box_count} {tile.box_count === 1 ? "box" : "boxes"}
                    </span>
                  </span>
                </label>
              ))}
              {!allTiles.length && <p className="muted">No complete tiles in this project yet.</p>}
            </div>
          )}
        </div>

        <details open>
          <summary>Hyperparameters</summary>
          <div style={{ display: "grid", gap: "0.35rem", marginTop: "0.5rem" }}>
            {schema.map((f) => (
              <label key={f.key} style={{ display: "grid", gridTemplateColumns: "1fr 160px", gap: "0.5rem", alignItems: "center" }}>
                <span style={{ display: "inline-flex", alignItems: "center", gap: "0.35rem" }}>
                  {f.label}
                  {f.help ? (
                    <span
                      className="hp-help"
                      title={f.help}
                      aria-label={f.help}
                      tabIndex={0}
                    >
                      ?
                    </span>
                  ) : null}
                </span>
                {f.type === "bool" ? (
                  <input
                    type="checkbox"
                    checked={!!hp[f.key]}
                    onChange={(e) => setHp({ ...hp, [f.key]: e.target.checked })}
                  />
                ) : (
                  <input
                    type="number"
                    step={f.type === "float" ? "any" : 1}
                    min={f.min}
                    max={f.max}
                    value={typeof hp[f.key] === "number" ? Number(hp[f.key]) : ""}
                    onChange={(e) =>
                      setHp({
                        ...hp,
                        [f.key]: f.type === "int" ? Number(e.target.value) : Number(e.target.value),
                      })
                    }
                  />
                )}
              </label>
            ))}
          </div>
        </details>

        <button
          type="button"
          className="primary"
          disabled={busy || !parent || selected.size === 0 || !!trainId}
          onClick={() => void start()}
        >
          Start training
        </button>

        {summary && (
          <div className="card" style={{ background: "var(--panel, #f6f6f6)" }}>
            <TrainComparison
              summary={summary}
              parentName={parentName || parentModel?.name}
              fullRecord={summary}
            />
            <label>
              Save as name
              <input value={saveName} onChange={(e) => setSaveName(e.target.value)} />
            </label>
            <p className="muted">Using an existing name replaces that model’s weights in place. Earlier Save records stay in the model history.</p>
            <div style={{ display: "flex", gap: "0.5rem" }}>
              <button type="button" className="primary" disabled={busy} onClick={() => void save()}>
                Save new model
              </button>
              <button type="button" disabled={busy} onClick={() => void discard()}>
                Discard new model
              </button>
            </div>
          </div>
        )}
      </section>

      <section className="card" style={{ display: "grid", gap: "0.5rem" }}>
        <h3>Part 2 · Morphology (unchanged)</h3>
        <p className="muted">Uses complete cell folders only.</p>
        <div style={{ maxHeight: 160, overflow: "auto" }}>
          {morphCells.map((c) => (
            <label key={c.id} style={{ display: "block" }}>
              <input
                type="checkbox"
                checked={selectedCells.has(c.id)}
                onChange={() => {
                  const next = new Set(selectedCells);
                  if (next.has(c.id)) next.delete(c.id);
                  else next.add(c.id);
                  setSelectedCells(next);
                }}
              />{" "}
              {c.label || c.id.slice(0, 10)}
            </label>
          ))}
        </div>
        <label>
          Val fraction
          <input
            type="number"
            min={0.05}
            max={0.5}
            step={0.05}
            value={valFraction}
            onChange={(e) => setValFraction(Number(e.target.value))}
          />
        </label>
        <button type="button" disabled={busy || !selectedCells.size} onClick={() => void trainSegmenter()}>
          Train morphology
        </button>
      </section>
    </div>
  );
}
