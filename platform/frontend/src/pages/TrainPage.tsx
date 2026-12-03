import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api } from "../lib/api";

export default function TrainPage() {
  const { projectId } = useParams();
  const [tiles, setTiles] = useState<any[]>([]);
  const [cells, setCells] = useState<any[]>([]);
  const [selectedTiles, setSelectedTiles] = useState<Set<string>>(new Set());
  const [selectedCells, setSelectedCells] = useState<Set<string>>(new Set());
  const [valFraction, setValFraction] = useState(0.2);
  const [jobs, setJobs] = useState<any[]>([]);
  const [error, setError] = useState("");
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [detectors,setDetectors]=useState<{id:string;name:string;architecture:string;label?:string;metrics?:any}[]>([]);
  const [families,setFamilies]=useState<{id:string;label:string;coco_seed:boolean}[]>([]);
  const [parent,setParent]=useState("");
  const [name,setName]=useState("");
  const [lr,setLr]=useState(0.00002);
  const [epochs,setEpochs]=useState(3);
  const [sets,setSets]=useState<{id:string;created:number}[]>([]);
  const [dataset,setDataset]=useState("");

  async function refresh() {
    const [t, c, j] = await Promise.all([
      api(`/api/projects/${projectId}/detection-tiles/complete`),
      api(`/api/projects/${projectId}/cell-sets`),
      api(`/api/projects/${projectId}/jobs`),
    ]);
    setTiles(t);
    setCells(c.filter((row: any) => row.complete));
    setJobs(j);
    const catalog=await api(`/api/projects/${projectId}/box-detectors`);
    setDetectors(catalog.models);
    setFamilies(catalog.families ?? []);
    setSets(await api(`/api/projects/${projectId}/box-datasets`));
  }

  useEffect(() => {
    refresh().catch((e) => setError(String(e.message || e)));
  }, [projectId]);

  function toggle(set: Set<string>, id: string, setter: (s: Set<string>) => void) {
    const next = new Set(set);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setter(next);
  }

  async function trainDetector() {
    setBusy(true);
    setError("");
    try {
      const res = await api(`/api/projects/${projectId}/${parent?"box-detectors/train":"jobs/train-detector"}`, {
        method: "POST",
        body: JSON.stringify({
          tile_ids: parent && dataset ? [] : [...selectedTiles],
          val_fraction: valFraction,
          ...(parent?{model_id:parent,family:detectors.find(m=>m.id===parent)?.architecture,name,epochs,lr,dataset_id:dataset||undefined}:{}),
        }),
      });
      setStatus(`Detector job ${res.id} · ${res.status}`);
      await refresh();
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  async function trainSegmenter() {
    setBusy(true);
    setError("");
    try {
      const res = await api(`/api/projects/${projectId}/jobs/train-segmenter`, {
        method: "POST",
        body: JSON.stringify({
          cell_ids: [...selectedCells],
          val_fraction: valFraction,
        }),
      });
      setStatus(`Morphology job ${res.id} · ${res.status} · depth=${res.depth}`);
      await refresh();
    } catch (e: any) {
      setError(e.message || String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div style={{ padding: "1rem", display: "grid", gap: "1rem" }}>
      <div>
        <Link to={`/projects/${projectId}`}>← Project</Link>
        <h2>Train models</h2>
        <p className="muted">
          Model 1 and Model 2 train independently. Detector uses complete tiles only; morphology uses
          complete cell folders only (1 or 3 planes).
        </p>
      </div>
      {error && <div className="status-pill bad">{error}</div>}
      {status && <div className="status-pill ok">{status}</div>}

      <label className="card" style={{ maxWidth: 320 }}>
        Validation hold-out fraction
        <input
          type="number"
          min={0}
          max={0.9}
          step={0.05}
          value={valFraction}
          onChange={(e) => setValFraction(Number(e.target.value))}
        />
      </label>

      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit,minmax(320px,1fr))", gap: "1rem" }}>
        <section className="card" style={{ display: "grid", gap: 8 }}>
          <h3>Train detector (Model 1)</h3>
          <label>Starting model <select value={parent} onChange={e=>setParent(e.target.value)}><option value="">Cascade from scratch</option>
            {detectors.map(m=><option key={m.id} value={m.id}>{m.name} · {m.label ?? m.architecture}</option>)}</select></label>
          {parent && <><p className="help">Fine-tunes the {families.find(f=>f.id===detectors.find(m=>m.id===parent)?.architecture)?.label ?? "selected"} family; the new version stays in that family.
              {families.find(f=>f.id===detectors.find(m=>m.id===parent)?.architecture)?.coco_seed && detectors.find(m=>m.id===parent)?.metrics?.seed ? " This seed was trained on COCO classes, so it is a starting point rather than an astrocyte detector." : ""}</p>
            <label>New version name <input value={name} onChange={e=>setName(e.target.value)}/></label>
            <label>Epochs <input type="number" min="1" max="500" value={epochs} onChange={e=>setEpochs(Number(e.target.value))}/></label>
            <label>Learning rate <input type="number" min="0.00000001" max="0.01" step="any" value={lr} onChange={e=>setLr(Number(e.target.value))}/></label>
            <label>Training data <select value={dataset} onChange={e=>setDataset(e.target.value)}><option value="">Freeze selected complete tiles</option>
              {sets.map(s=><option value={s.id} key={s.id}>{new Date(s.created*1000).toLocaleString()} · {s.id.slice(0,8)}</option>)}</select></label>
            <p>Detector training uses the donor and split assigned in stack setup.</p></>}
          <p className="help">Select complete box tiles.</p>
          {(!parent || !dataset) && tiles.map((t) => (
            <label key={t.id} style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input
                type="checkbox"
                checked={selectedTiles.has(t.id)}
                onChange={() => toggle(selectedTiles, t.id, setSelectedTiles)}
              />
              <span>
                tile {t.col},{t.row} · {t.boxes?.length ?? 0} boxes
              </span>
            </label>
          ))}
          {!tiles.length && <p className="help">No complete tiles yet.</p>}
          <button className="primary" disabled={busy || (!selectedTiles.size && !(parent && dataset)) || (!!parent && !name.trim())} onClick={trainDetector}>
            Train detector
          </button>
        </section>

        <section className="card" style={{ display: "grid", gap: 8 }}>
          <h3>Train morphology (Model 2)</h3>
          <p className="help">Select complete cell folders (single-plane folders are valid).</p>
          {cells.map((c) => (
            <label key={c.id} style={{ display: "flex", gap: 8, alignItems: "center" }}>
              <input
                type="checkbox"
                checked={selectedCells.has(c.id)}
                onChange={() => toggle(selectedCells, c.id, setSelectedCells)}
              />
              <span>
                {c.label || c.id.slice(0, 8)} · {c.plane_count} plane(s)
              </span>
            </label>
          ))}
          {!cells.length && <p className="help">No complete cell folders yet.</p>}
          <button className="primary" disabled={busy || !selectedCells.size} onClick={trainSegmenter}>
            Train morphology
          </button>
        </section>
      </div>

      <section className="card">
        <h3>Recent jobs</h3>
        <ul>
          {jobs.slice(0, 12).map((j) => (
            <li key={j.id}>
              {j.kind} · {j.status} · {j.id.slice(0, 8)}
              {j.error_message ? ` — ${j.error_message}` : ""}
            </li>
          ))}
          {!jobs.length && <li className="muted">No jobs yet</li>}
        </ul>
        <button onClick={() => refresh().catch((e) => setError(String(e.message || e)))}>Refresh</button>
      </section>
    </div>
  );
}
