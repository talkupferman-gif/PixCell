import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import DatasetWizard from "../components/DatasetWizard";
import { JobStatusPanel, type JobMonitor } from "../components/JobStatusPanel";
import { api } from "../lib/api";

type JobRow = JobMonitor & {
  kind: string;
  detector_family?: string | null;
  output_path?: string | null;
  error_message?: string | null;
  scheduler_id?: string | null;
};

export default function JobsPage() {
  const { projectId } = useParams();
  const [jobs, setJobs] = useState<JobRow[]>([]);
  const [models, setModels] = useState<any[]>([]);
  const [snapshots, setSnapshots] = useState<any[]>([]);
  const [snapshotId, setSnapshotId] = useState("");
  const [mode, setMode] = useState("2.5d");
  const [semi, setSemi] = useState("");
  const [dataset,setDataset]=useState("");
  const [error,setError]=useState("");
  const [manifest,setManifest]=useState(''),[targetStack,setTargetStack]=useState(''),[predictionModel,setPredictionModel]=useState(''),[regionIds,setRegionIds]=useState(''),[calibration,setCalibration]=useState('');
  async function submit(path:string,body:any){try{setError('');await api(path,{method:'POST',body:JSON.stringify(body)});await refresh();}catch(e:any){setError(e.message||String(e));}}
  const [unlabeled,setUnlabeled]=useState(''),[parent,setParent]=useState(''),[epochs,setEpochs]=useState(100),[width,setWidth]=useState(24),[queries,setQueries]=useState(32);

  const volumeModels = models.filter(m=>m.checkpoint_format==="astroseg-volume-v1" && !["bbbc-yolov5","yolo11","rtdetr","rfdetr-small"].includes(m.architecture));
  async function refresh() {
    setJobs(await api<JobRow[]>(`/api/projects/${projectId}/jobs`));
    setModels(await api(`/api/projects/${projectId}/models`));
    const snaps = await api(`/api/projects/${projectId}/snapshots`);
    setSnapshots(snaps);
    if (snaps[0]) setSnapshotId(previous=>previous || snaps[0].id);
  }

  useEffect(() => {
    refresh();
    const t = setInterval(refresh, 4000);
    return () => clearInterval(t);
  }, [projectId]);

  async function train() {
    try { await api(`/api/projects/${projectId}/jobs/train`, {
      method: "POST",
      body: JSON.stringify({
        snapshot_id: snapshotId,
        dataset_json: dataset,
        mode,
        semi_supervised: semi || null,
        epochs,width,queries,unlabeled_dataset:unlabeled||null,init_from_model_id:parent||null,
      }),
    });
    await refresh();
    } catch(e:any) {setError(e.message || String(e));}
  }

  return (
    <div style={{ padding: "1rem", display: "grid", gap: "1rem" }}>
      <Link to={`/projects/${projectId}`}>← Project</Link>
      <h2>Jobs, models, experiments</h2>
      <DatasetWizard projectId={projectId!} onSubmitted={refresh}/>
      <section className="card"><h3>Prediction and pseudo-labels</h3><select value={predictionModel} onChange={e=>setPredictionModel(e.target.value)}><option value="">Choose model</option>{volumeModels.map(m=><option key={m.id} value={m.id}>{m.name}</option>)}</select><input placeholder="Target stack ID" value={targetStack} onChange={e=>setTargetStack(e.target.value)}/><input placeholder="Reviewed stack manifest.json in storage" value={manifest} onChange={e=>setManifest(e.target.value)}/><input placeholder="Optional region IDs, comma-separated; empty means full stack" value={regionIds} onChange={e=>setRegionIds(e.target.value)}/><input placeholder="Optional validation calibration.json (required for persistent pseudo-labels)" value={calibration} onChange={e=>setCalibration(e.target.value)}/><button disabled={!predictionModel||!manifest||!targetStack} onClick={()=>submit(`/api/projects/${projectId}/jobs/predict`,{model_id:predictionModel,stack_id:targetStack,manifest_json:manifest,calibration:calibration||null,scope:regionIds?'work_regions':'stack',work_region_ids:regionIds.split(',').map(v=>v.trim()).filter(Boolean)})}>Queue prediction suggestions</button><button disabled={!predictionModel||!unlabeled||!calibration} onClick={()=>submit(`/api/projects/${projectId}/jobs/pseudo-labels`,{model_id:predictionModel,dataset_json:unlabeled,confidence:.9,calibration})}>Generate versioned pseudo-label dataset</button></section>

      <section className="card" style={{ display: "grid", gap: "0.5rem", maxWidth: 640 }}>
        <h3>Train AstroSeg (frozen snapshot)</h3>
        <select value={snapshotId} onChange={(e) => setSnapshotId(e.target.value)}>
          {snapshots.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name} (rev {s.revision})
            </option>
          ))}
        </select>
        <select value={mode} onChange={(e) => setMode(e.target.value)}>
          <option value="2d">2D</option>
          <option value="2.5d">2.5D</option>
          <option value="3d">3D anisotropic</option>
        </select>
        <p className="help">Uses graded, frozen donor-split datasets. Grades, model confidence and pseudo-label provenance remain distinct. Fine-tuning writes a new checkpoint.</p>
        <input placeholder="Absolute dataset.json path in application storage" value={dataset} onChange={e=>setDataset(e.target.value)}/>
        {error && <p role="alert">{error}</p>}
        <label>Epochs<input type="number" min="1" value={epochs} onChange={e=>setEpochs(+e.target.value)}/></label>
        <label>Width<input type="number" min="4" value={width} onChange={e=>setWidth(+e.target.value)}/></label><label>Queries<input type="number" min="1" value={queries} onChange={e=>setQueries(+e.target.value)}/></label>
        <select value={parent} onChange={e=>setParent(e.target.value)}><option value="">Train from scratch</option>{volumeModels.map(m=><option key={m.id} value={m.id}>Fine-tune {m.name}</option>)}</select>
        <input placeholder="Unlabeled training dataset.json (semi-supervised modes)" value={unlabeled} onChange={e=>setUnlabeled(e.target.value)}/>
        <select value={semi} onChange={(e) => setSemi(e.target.value)}>
          <option value="">Supervised only</option>
          <option value="consistency">Unlabeled consistency</option>
          <option value="pseudo_label">Teacher pseudo-target training</option>
          <option value="both">Consistency + pseudo-targets</option>
        </select>
        <button className="primary" onClick={train} disabled={!snapshotId || !dataset}>
          Submit training job
        </button>
      </section>

      <section className="card">
        <h3>Jobs</h3>
        <ul style={{ listStyle: "none", padding: 0, margin: 0 }}>
          {jobs.map((j) => (
            <li key={j.id} style={{ marginBottom: "0.75rem" }}>
              <JobStatusPanel
                job={{ ...j, error: j.error || j.error_message }}
                title={`${j.kind}${j.detector_family ? ` · ${j.detector_family}` : ""}`}
                extra={
                  <>
                    {j.kind === "dataset" && j.status === "completed" && (
                      <button onClick={() => setDataset(`${j.output_path}/dataset.json`)}>Use dataset for training</button>
                    )}
                    {j.status === "running" || j.status === "queued" || j.status === "waiting" ? (
                      <button
                        style={{ marginLeft: 8 }}
                        onClick={() => api(`/api/jobs/${j.id}/cancel`, { method: "POST" }).then(refresh)}
                      >
                        Cancel
                      </button>
                    ) : null}
                  </>
                }
              />
            </li>
          ))}
        </ul>
      </section>

      <section className="card">
        <h3>Model registry</h3>
        <ul>
          {models.map((m) => (
            <li key={m.id}>
              {m.name} · {m.architecture} · {m.checkpoint_format}
            </li>
          ))}
          {!models.length && <li className="muted">No registered models yet</li>}
        </ul>
      </section>
    </div>
  );
}



