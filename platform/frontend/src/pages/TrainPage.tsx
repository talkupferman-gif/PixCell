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
  const [morphJob, setMorphJob] = useState<JobMonitor | null>(null);
  const [summary, setSummary] = useState<TrainSummary | null>(null);
  const [parentName, setParentName] = useState("");
  const [status, setStatus] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [morphCells, setMorphCells] = useState<CellSetRow[]>([]);
  const [selectedCells, setSelectedCells] = useState<Set<string>>(new Set());
  const [part2Models, setPart2Models] = useState<Model[]>([]);
  const [part2Parent, setPart2Parent] = useState("");
  const [part2Schema, setPart2Schema] = useState<Field[]>([]);
  const [part2Hp, setPart2Hp] = useState<Record<string, string | number | boolean>>({});
  const [part2TrainId, setPart2TrainId] = useState("");
  const [part2Summary, setPart2Summary] = useState<TrainSummary | null>(null);
  const [part2SaveName, setPart2SaveName] = useState("");
  const [part2ParentName, setPart2ParentName] = useState("");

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
    api<{
      cells: CellSetRow[];
      models: Model[];
      schema: Field[];
    }>(`/api/projects/${projectId}/part2/train/defaults`)
      .then((res) => {
        setMorphCells(res.cells || []);
        setSelectedCells(new Set((res.cells || []).map((row) => row.id)));
        setPart2Models(res.models || []);
        setPart2Schema(res.schema || []);
        const next: Record<string, string | number | boolean> = {};
        for (const f of res.schema || []) next[f.key] = f.default;
        setPart2Hp(next);
        if (res.models?.length) {
          setPart2Parent(res.models[0].id);
          setPart2SaveName((res.models[0].name || "cpsam").replace(/\s+/g, "-").toLowerCase() + "-ft");
        }
      })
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
    if (!part2TrainId || part2Summary) return;
    const poll = () => {
      api<TrainStatus>(`/api/part2/train/${part2TrainId}`)
        .then((s) => {
          setMorphJob(s);
          setStatus(`Part 2 training ${s.status}`);
          if (s.parent_name) setPart2ParentName(s.parent_name);
          if (s.summary) {
            setPart2Summary({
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
  }, [part2TrainId, part2Summary]);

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
    setPart2Summary(null);
    try {
      const res = await api<{ id: string; status: string }>(`/api/projects/${projectId}/part2/train`, {
        method: "POST",
        body: JSON.stringify({
          model_id: part2Parent,
          cell_ids: [...selectedCells],
          hyperparameters: part2Hp,
          name_hint: part2SaveName || "cpsam",
        }),
      });
      setPart2TrainId(res.id);
      setMorphJob({ id: res.id, status: res.status });
      setStatus(`Part 2 job ${res.id} · ${res.status}`);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function savePart2() {
    if (!part2TrainId || !part2SaveName.trim()) return;
    if (!confirm(`Save as “${part2SaveName.trim()}”? Same name replaces existing weights.`)) return;
    setBusy(true);
    try {
      const res = await api<{ name: string }>(`/api/part2/train/${part2TrainId}/save`, {
        method: "POST",
        body: JSON.stringify({ name: part2SaveName.trim() }),
      });
      setStatus(`Saved Part 2 model ${res.name}`);
      setPart2Summary(null);
      setPart2TrainId("");
      setMorphJob(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function discardPart2() {
    if (!part2TrainId) return;
    if (!confirm("Discard this Part 2 training run? Everything created for it will be removed.")) return;
    setBusy(true);
    try {
      await api(`/api/part2/train/${part2TrainId}/discard`, { method: "POST" });
      setStatus("Part 2 training discarded");
      setPart2Summary(null);
      setPart2TrainId("");
      setMorphJob(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flow-page">
      <div>
        <Link to={`/projects/${projectId}`}>← Project</Link>
        <h1>Train models</h1>
        <p className="muted">
          Part 1 fine-tunes box detectors from complete tiles. After training, review the summary then Save or Discard.
          Part 2 fine-tunes Cellpose-SAM from completed `.npy` masks. After training, review the held-out test summary then Save or Discard.
        </p>
      </div>
      {error && <div className="status-pill bad">{error}</div>}
      {status && !trainJob && !morphJob && <div className="status-pill">{status}</div>}
      {trainJob && <JobStatusPanel job={trainJob} title="Part 1 training" />}
      {morphJob && <JobStatusPanel job={morphJob} title="Part 2 morphology training" />}

      <section className="card train-section">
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
          <div className="inline-fields">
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
            <div className="tile-pick-list">
              {allTiles.map((tile) => (
                <label key={tile.id}>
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
          <div className="hp-grid train-section">
            {schema.map((f) => (
              <label key={f.key}>
                <span className="inline-fields">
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
          <div className="card train-section">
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
            <div className="save-row">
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

      <section className="card train-section">
        <h3>Part 2 · Cellpose-SAM morphology</h3>
        <p className="muted">Uses complete cell folders with `.npy` masks. Held-out cells are scored with IoU and Dice.</p>
        <label>
          Starting model
          <select value={part2Parent} onChange={(e) => setPart2Parent(e.target.value)}>
            {part2Models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.name}
                {m.seed ? " (seed)" : ""}
              </option>
            ))}
          </select>
        </label>
        <div className="morph-cell-list">
          {morphCells.map((c) => (
            <label key={c.id}>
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
        <div className="hp-grid">
          {part2Schema.map((field) => (
            <label key={field.key}>
              {field.label}
              <input
                type={field.type === "int" || field.type === "float" ? "number" : "text"}
                value={String(part2Hp[field.key] ?? field.default)}
                onChange={(e) =>
                  setPart2Hp((prev) => ({
                    ...prev,
                    [field.key]: field.type === "int" ? Number(e.target.value) : field.type === "float" ? Number(e.target.value) : e.target.value,
                  }))
                }
              />
            </label>
          ))}
        </div>
        <button type="button" disabled={busy || !selectedCells.size || !part2Parent} onClick={() => void trainSegmenter()}>
          Train morphology
        </button>
        {part2Summary && (
          <div className="card train-section">
            <TrainComparison summary={part2Summary} parentName={part2ParentName || part2Parent} fullRecord={part2Summary} />
            <label>
              Save as name
              <input value={part2SaveName} onChange={(e) => setPart2SaveName(e.target.value)} />
            </label>
            <div className="save-row">
              <button type="button" className="primary" disabled={busy} onClick={() => void savePart2()}>
                Save new model
              </button>
              <button type="button" disabled={busy} onClick={() => void discardPart2()}>
                Discard new model
              </button>
            </div>
          </div>
        )}
      </section>
    </main>
  );
}
