import { FormEvent, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api } from "../lib/api";
import LifImportForm from "../components/LifImportForm";

export default function ProjectPage() {
  const { projectId } = useParams();
  const navigate = useNavigate();
  const [project, setProject] = useState<any>(null);
  const [files, setFiles] = useState<any[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [name, setName] = useState("Stack 1");
  const [zValues, setZValues] = useState<Record<string, string>>({});
  const [error, setError] = useState("");
  const [tileSize, setTileSize] = useState(4096);
  const [overlap, setOverlap] = useState(512);
  const [settingsStatus, setSettingsStatus] = useState("");

  const [params,setParams]=useSearchParams();
  const view=params.get("view");
  const [candidate,setCandidate]=useState<any>(null);
  const [jobs,setJobs]=useState<any[]|null>(null);
  const [busy,setBusy]=useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [confirmName, setConfirmName] = useState("");
  const dialog=useRef<HTMLDialogElement>(null);
  const deleteDialog=useRef<HTMLDialogElement>(null);
  useEffect(()=>{
    if(!candidate)return;
    let current=true;
    dialog.current?.showModal();
    dialog.current?.querySelector<HTMLButtonElement>("button")?.focus();
    setJobs(null);
    api(`/api/projects/${projectId}/stack-management/${candidate.id}/jobs`)
      .then(rows=>{if(current)setJobs(rows);}).catch(e=>{if(current)setError(e.message);});
    return ()=>{current=false;};
  },[candidate,projectId]);
  useEffect(() => {
    if (!deleteOpen) return;
    deleteDialog.current?.showModal();
    setConfirmName("");
  }, [deleteOpen]);
  async function change(id:string, action:"restore"|"trash"){
    setBusy(true);
    try {
      await api(`/api/projects/${projectId}/stack-management/${action}`,{method:"POST",body:JSON.stringify({target_id:id})});
      setCandidate(null);setError("");await refresh();
    }catch(e:any){setError(e.message);}finally{setBusy(false);}
  }
  async function deleteProject() {
    if (!project) return;
    setBusy(true);
    try {
      await api(`/api/projects/${projectId}`, {
        method: "DELETE",
        body: JSON.stringify({ confirm_name: confirmName }),
      });
      setDeleteOpen(false);
      navigate("/");
    } catch (e: any) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }
  async function refresh() {
    const p = await api(`/api/projects/${projectId}`);
    setProject(p);
    setTileSize(Number(p.detector_tile_size) || 4096);
    setOverlap(Number(p.detector_overlap ?? 512));

  }

  async function saveDetectorSettings(e: FormEvent) {
    e.preventDefault();
    setError("");
    setSettingsStatus("");
    try {
      const saved = await api(`/api/projects/${projectId}/detector-settings`, {
        method: "PATCH",
        body: JSON.stringify({ detector_tile_size: tileSize, detector_overlap: overlap }),
      });
      setProject((prev: any) =>
        prev
          ? {
              ...prev,
              detector_tile_size: saved.detector_tile_size,
              detector_overlap: saved.detector_overlap,
            }
          : prev,
      );
      setSettingsStatus("Tile grid saved. Existing tiles for other sizes stay; open boxes to use the new grid.");
    } catch (err: any) {
      setError(err.message || String(err));
    }
  }

  useEffect(() => {
    refresh().catch((e) => setError(String(e.message || e)));
  }, [projectId]);

  useEffect(()=>{
    if(view==="add" && project) api("/api/files/browse",{method:"POST",body:JSON.stringify({path:project.source_folder})})
      .then(r=>setFiles(r.svs_files)).catch(e=>setError(e.message));
  },[view,project?.source_folder]);

  function toggle(_path: string, filename: string) {
    setSelected((prev) => (prev.includes(filename) ? prev.filter((f) => f !== filename) : [...prev, filename]));
  }

  async function createStack(e: FormEvent) {
    e.preventDefault();
    const planes = selected.map((filename, i) => ({
      order_index: i,
      filename,
      z_um: zValues[filename] ? Number(zValues[filename]) : null,
      missing: false,
    }));
    await api(`/api/projects/${projectId}/stacks`, {
      method: "POST",
      body: JSON.stringify({ name, planes }),
    });
    await refresh();
    setSelected([]);setParams({view:"boxes"});
  }


  if(!project)return <main className="flow-page">{error||"Loading project…"}</main>;
  const home=`/projects/${projectId}`;
  const boxes=project.stacks.length===1?`/stacks/${project.stacks[0].id}/boxes`:home+"?view=boxes";
  const stackList=(manage:boolean)=> <ul className="stack-list">{project.stacks.map((stack:any)=>{
    const progress=project.box_progress[stack.id];
    return <li key={stack.id}><Link to={`/stacks/${stack.id}/boxes`}>{stack.name}</Link>
      <span>{progress?`${progress.complete}/${progress.total} tiles complete`:"No tiles started"}</span>
      {manage&&project.can_manage_stacks&&<button onClick={()=>setCandidate(stack)}>Move to trash</button>}</li>;
  })}</ul>;
  return <main className="flow-page">
    <Link to={view?home:"/"}>{view?"← "+project.name:"← Projects"}</Link>
    <h1>{view==="add"?"Add stack":view==="boxes"?"Choose a stack":project.name}</h1>
    {error&&<div role="alert">{error}</div>}
    {view==="add"?(<form className="card" onSubmit={e=>createStack(e).catch(err=>setError(err.message))} style={{ display: "grid", gap: "0.5rem" }}>
        <label htmlFor="stack-name">Stack name</label>
        <input id="stack-name" value={name} onChange={(e) => setName(e.target.value)} />
        {files.map((f) => (
          <label key={f.path} style={{ display: "flex", gap: "0.5rem", alignItems: "center" }}>
            <input
              type="checkbox"
              checked={selected.includes(f.name)}
              onChange={() => toggle(f.path, f.name)}
            />
            <span style={{ flex: 1 }}>{f.name}</span>
            <input
              style={{ width: 100 }}
              placeholder="z µm"
              value={zValues[f.name] || ""}
              onChange={(e) => setZValues({ ...zValues, [f.name]: e.target.value })}
            />
          </label>
        ))}
        <p className="help">Selection order is plane order (n−1, n, n+1). Verify against acquisition.</p>
        <button className="primary" type="submit" disabled={!selected.length}>
          Create stack
        </button>
      </form>)
    :view==="boxes"?<>{stackList(false)}{!project.stacks.length&&<p>Add a stack to start annotating boxes.</p>}<Link className="guest-hidden" to={home+"?view=add"}>Add stack</Link></>
    :<>{project.workflow==="instance_masks"?<div className="workflow-choices">
      <Link to={home+"/instances"}><strong>Instance masks</strong><span>Run proposal full-morphology instance masks on converted LIF stacks and review overlays.</span></Link>
      <Link to={home+"?view=boxes"}><strong>Open stacks</strong><span>Inspect converted planes in the existing viewer. Two-model boxes stay available for SVS projects.</span></Link>
    </div>:<div className="workflow-choices">
      <Link to={boxes}><strong>Annotate Boxes (Model 1)</strong><span>Find cells and review bounding boxes on slide tiles.</span></Link>
      <Link to={home+"/morphology"}><strong>Annotate Morphology (Model 2)</strong><span>Trace cell shapes in reviewed cell crops.</span></Link>
    </div>}<details className="project-tools guest-hidden"><summary>Project tools</summary>
      <details><summary>Manage stacks</summary>{stackList(true)}<Link to={home+"?view=add"}>Add stack</Link>
      {project.can_manage_stacks && (
        <LifImportForm
          mode="import"
          projectId={projectId}
          onDone={refresh}
          onError={setError}
        />
      )}
      {project.can_manage_stacks&&<details><summary>Trash ({project.trash.length})</summary>
        {project.trash.length===0?<p>Trash is empty.</p>:<ul className="stack-list">{project.trash.map((s:any)=><li key={s.id}>{s.name} <button disabled={busy} onClick={()=>change(s.id,"restore")}>Restore</button></li>)}</ul>}</details>}</details>
      <details><summary>Tile grid settings</summary><form
          onSubmit={saveDetectorSettings}
          style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", alignItems: "end" }}
        >
          <label>
            Tile size (px)
            <input
              type="number"
              min={256}
              max={8192}
              step={256}
              value={tileSize}
              onChange={(e) => setTileSize(Number(e.target.value) || 4096)}
            />
          </label>
          <label>
            Overlap (px)
            <input
              type="number"
              min={0}
              max={tileSize - 1}
              step={64}
              value={overlap}
              onChange={(e) => setOverlap(Number(e.target.value) || 0)}
            />
          </label>
          <button type="submit">Save grid</button>
        </form>
        {settingsStatus && <p className="help">{settingsStatus}</p>}</details>
      <div className="tool-links">
        <Link to={home + "/train"}>Train models</Link>
        <Link to="/models">Models</Link>
        <Link to={home + "/jobs"}>Jobs</Link>
      </div>
      {project.can_delete_project && (
        <details>
          <summary>Delete project</summary>
          <p className="help">
            Removes this project from the catalog after a verified SQLite backup under <code>backups/</code>,
            and quarantines working files under <code>_trash/</code> (never permanent wipe).
            Original SVS/source slides under permitted roots are never moved or deleted.
          </p>
          <button className="danger" type="button" disabled={busy} onClick={() => { setError(""); setDeleteOpen(true); }}>
            Delete project permanently…
          </button>
        </details>
      )}
    </details></>}
    {candidate&&<dialog ref={dialog} onCancel={()=>setCandidate(null)} aria-labelledby="trash-title">
      <h2 id="trash-title">Move {candidate.name} to trash?</h2><p>Its boxes and linked cells will disappear from annotation views. The original SVS files stay on disk. Restore the stack from Project tools → Manage stacks → Trash.</p>
      {jobs===null?<p>Checking active jobs…</p>:jobs.length>0&&<p>{jobs.map(j=>j.kind+" · "+j.status).join(", ")} <Link to={home+"/jobs"}>View jobs</Link></p>}
      {error&&<p role="alert">{error}</p>}<button disabled={busy} onClick={()=>setCandidate(null)}>Cancel</button>
      <button className="danger" disabled={busy||jobs===null||jobs.length>0} onClick={()=>change(candidate.id,"trash")}>Move to trash</button>
    </dialog>}
    {deleteOpen && project && (
      <dialog
        ref={deleteDialog}
        onCancel={() => setDeleteOpen(false)}
        aria-labelledby="delete-project-title"
      >
        <h2 id="delete-project-title">Delete {project.name} permanently?</h2>
        <p>
          This cannot be undone from the app. Working annotation data is quarantined under storage <code>_trash/</code>.
          Type the project name to confirm.
        </p>
        <label>
          Project name
          <input
            value={confirmName}
            onChange={(e) => setConfirmName(e.target.value)}
            placeholder={project.name}
            autoComplete="off"
          />
        </label>
        {error && <p role="alert">{error}</p>}
        <button type="button" disabled={busy} onClick={() => setDeleteOpen(false)}>Cancel</button>
        <button
          className="danger"
          type="button"
          disabled={busy || confirmName.trim() !== project.name}
          onClick={() => void deleteProject()}
        >
          Delete permanently
        </button>
      </dialog>
    )}
  </main>;
}
