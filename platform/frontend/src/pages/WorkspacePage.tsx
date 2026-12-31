import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import AnnotationCanvas, { ToolMode } from "../components/AnnotationCanvas";
import NeighborView from "../components/NeighborView";
import ReviewPanel from "../components/ReviewPanel";
import {remember,forget,drafts} from "../lib/draftQueue";
import { api, uid, getToken } from "../lib/api";
const EMPTY_COVERAGE:any[]=[];

export default function WorkspacePage() {
  const { stackId } = useParams();
  const [stack, setStack] = useState<any>(null);
  const [planeIndex, setPlaneIndex] = useState(0);
  const [mode, setMode] = useState<ToolMode>("draw");
  const [showMasks, setShowMasks] = useState(true);
  const [showOutlines, setShowOutlines] = useState(false);
  const [fillOpacity, setFillOpacity] = useState(0.35);
  const [cells, setCells] = useState<any[]>([]);
  const [coverage,setCoverage]=useState<any[]>([]),[showCoverage,setShowCoverage]=useState(true);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [revision, setRevision] = useState(0);
  const [reviewEpoch,setReviewEpoch]=useState(0);
  const [saveState, setSaveState] = useState<"saved" | "pending" | "conflict" | "disconnected">("saved");
  const [regionId, setRegionId] = useState<string | null>(null);
  const [drawingRegion, setDrawingRegion] = useState(false);
  const [presence, setPresence] = useState<any[]>([]);
  const [view,setView]=useState<any>(null);
  const [modelCells,setModelCells]=useState<any[]>([]),[showSuggestions,setShowSuggestions]=useState(true);

  const [error, setError] = useState("");
  const [coverageKind,setCoverageKind]=useState("fully_annotated");
  const [branchRadius,setBranchRadius]=useState(2);
  useEffect(()=>setPlaneIndex(0),[regionId]);

  const planes = stack?.planes?.filter((p: any) => !p.missing && (!regionId || stack.work_regions.find((r:any)=>r.id===regionId)?.plane_ids.includes(p.id))) || [];
  const plane = planes[planeIndex];
  const displayCells=useMemo(()=>showSuggestions?[...cells,...modelCells]:cells,[cells,modelCells,showSuggestions]);
  useEffect(()=>{if(!plane||!showSuggestions){setModelCells([]);return;}let current=true;api(`/api/stacks/${stackId}/suggestions`).then(sets=>{if(!current)return;const index=stack.planes.findIndex((p:any)=>p.id===plane.id);setModelCells(sets.flatMap((set:any)=>set.cells.filter((c:any)=>c.bbox_zyx&&index>=c.bbox_zyx[0]&&index<c.bbox_zyx[0]+c.shape[0]).map((c:any)=>({id:`suggestion:${set.id}:${c.id}`,stable_id:c.id,color:'#ffab40',mask:{x:c.bbox_zyx[2],y:c.bbox_zyx[1],width:c.shape[2],height:c.shape[1],suggestion_url:`/api/stacks/${stackId}/suggestions/${set.id}/cells/${encodeURIComponent(c.id)}/planes/${plane.id}`}}))));}).catch(e=>setError(String(e)));return()=>{current=false;};},[plane?.id,showSuggestions,revision]);
  const region = useMemo(() => {
    if (!regionId || !stack) return null;
    return stack.work_regions.find((w: any) => w.id === regionId) || null;
  }, [regionId, stack]);

  const refreshStack = useCallback(async () => {
    const s = await api(`/api/stacks/${stackId}`);
    setStack(s);
    setRevision(s.revision);
  }, [stackId]);

  const refreshAnnotations = useCallback(async () => {
    if (!plane) return;
    const r = region || { x: 0, y: 0, width: plane.width, height: plane.height };
    const res = await api(
      `/api/stacks/${stackId}/annotations?plane_id=${plane.id}&x=${r.x}&y=${r.y}&width=${r.width}&height=${r.height}`
    );
    setCells(res.cells);
    setCoverage(res.coverage||[]);
    setRevision(res.revision);
  }, [stackId, plane, region]);
  const refreshRef=useRef(refreshAnnotations);
  refreshRef.current=refreshAnnotations;

  useEffect(() => {
    refreshStack().catch((e) => setError(String(e.message || e)));
  }, [refreshStack]);

  useEffect(() => {
    refreshAnnotations().catch(() => {});
  }, [refreshAnnotations]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target=e.target as HTMLElement;
      if(target?.closest('input,textarea,select,[contenteditable="true"]'))return;
      if (e.key === "x" || e.key === "X") setShowMasks((v) => !v);
      if (e.key === "z" || e.key === "Z") setShowOutlines((v) => !v);
      if (e.key === "[") setPlaneIndex((i) => Math.max(0, i - 1));
      if (e.key === "]") setPlaneIndex((i) => Math.min(planes.length - 1, i + 1));
      if (e.key === "b" || e.key === "B") setMode("branch");
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [planes.length]);

  useEffect(() => {
    if (!stackId) return;
    const proto = location.protocol === "https:" ? "wss" : "ws";
    let ws:WebSocket,canceled=false,timer:ReturnType<typeof setTimeout>;
    function connect(){
    if(canceled)return;
    ws = new WebSocket(`${proto}://${location.host}/ws/stacks/${stackId}?token=${encodeURIComponent(getToken() || "")}`);
    ws.onopen = () => {
      ws.send(JSON.stringify({ type: "hello" }));
      setSaveState("saved");
      refreshRef.current().catch(()=>{});
    };
    ws.onclose = () => {if(!canceled){setSaveState("disconnected");timer=setTimeout(connect,1500);}};
    ws.onmessage = (ev) => {
      const msg = JSON.parse(ev.data);
      if (msg.type === "presence") setPresence(msg.users || []);
      if (msg.type === "op_applied") refreshRef.current().catch(()=>{});
    };
    }
    connect();
    return () => {canceled=true;clearTimeout(timer);ws?.close();};
  }, [stackId]);

  const draftOwner=(()=>{try{return JSON.parse(atob((getToken()||'').split('.')[1].replace(/-/g,'+').replace(/_/g,'/'))).sub;}catch{return 'signed-out';}})();
  useEffect(()=>{
    let canceled=false;
    const replay=async()=>{if(!stackId)return;for(const item of drafts(stackId,draftOwner)){if(canceled)return;try{const result=await api(`/api/stacks/${stackId}/ops`,{method:'POST',body:JSON.stringify(item)});forget(stackId,draftOwner,item.client_op_id);if(result.status==='conflict'){setSaveState('conflict');setReviewEpoch(v=>v+1);}else setSaveState('saved');}catch{setSaveState('disconnected');return;}}if(!canceled)refreshRef.current().catch(()=>{});};
    replay();window.addEventListener('online',replay);const timer=setInterval(replay,5000);
    return()=>{canceled=true;window.removeEventListener('online',replay);clearInterval(timer);};
  },[stackId,draftOwner]);
  async function sendOp(op_type: string, payload: any) {
    setSaveState("pending");
    const item={client_op_id:uid(),base_revision:revision,op_type,payload};
    remember(stackId!,draftOwner,item);
    try {
      const res = await api(`/api/stacks/${stackId}/ops`, {
        method: "POST",
        body: JSON.stringify(item),
      });
      forget(stackId!,draftOwner,item.client_op_id);
      if (res.status === "conflict") {
        setSaveState("conflict");
        setReviewEpoch(v=>v+1);
        await refreshAnnotations();
        return res;
      }
      setRevision(res.result_revision);
      setSaveState("saved");
      await refreshAnnotations();
      return res;
    } catch (e: any) {
      setSaveState("disconnected");
      setError(String(e.message || e));
    }
  }

  async function onLoopComplete(points: { x: number; y: number }[]) {
    if(selectedIds.some(id=>id.startsWith("suggestion:"))){setError("Accept the suggestion before editing its human annotation");return;}
    if (drawingRegion && plane) {
      const xs = points.map((p) => p.x);
      const ys = points.map((p) => p.y);
      const x = Math.min(...xs);
      const y = Math.min(...ys);
      const width = Math.max(...xs) - x;
      const height = Math.max(...ys) - y;
      const wr = await api(`/api/stacks/${stackId}/work-regions`, {
        method: "POST",
        body: JSON.stringify({
          name: `Region ${stack.work_regions.length + 1}`,
          x,
          y,
          width,
          height,
          plane_ids: planes.map((p: any) => p.id),
          completion_score: 1,
        }),
      });
      setDrawingRegion(false);
      await refreshStack();
      setRegionId(wr.id);
      return;
    }
    const pts = points.map((p) => [p.x, p.y]);
    if (mode === "erase") {
      await sendOp("erase", { plane_id: plane.id, points: pts, cell_ids: selectedIds });
    } else if (mode === "coverage") {
      const xs = points.map((p) => p.x);
      const ys = points.map((p) => p.y);
      await sendOp("coverage", {
        kind: coverageKind,
        plane_id: plane.id,
        x: Math.min(...xs),
        y: Math.min(...ys),
        width: Math.max(...xs) - Math.min(...xs),
        height: Math.max(...ys) - Math.min(...ys),
      });
    } else if (mode === "soma" && selectedIds.length === 1) {
      await sendOp("soma",{cell_id:selectedIds[0],plane_id:plane.id,points:pts});
    } else if (selectedIds.length === 1 && mode === "draw") {
      await sendOp("add_to_cell", { cell_id: selectedIds[0], plane_id: plane.id, points: pts });
    } else {
      await sendOp("draw_new", { plane_id: plane.id, points: pts, grade: 0 });
    }
  }

  async function onBranchComplete(centerline: { x: number; y: number }[], radius: number) {
    if(selectedIds.some(id=>id.startsWith('suggestion:'))){setError('Accept the suggestion before editing its human annotation');return;}
    if (!selectedIds.length) {
      setError("Select a cell before branch tracing");
      return;
    }
    await sendOp("branch_trace", {
      cell_id: selectedIds[0],
      plane_id: plane.id,
      centerline: centerline.map((p) => [p.x, p.y]),
      radii: centerline.map(() => radius),
    });
  }

  async function setGrade(g: number) {
    if(selectedIds.some(id=>id.startsWith('suggestion:'))){setError('Choose an acceptance grade in Review & recovery');return;}
    for (const id of selectedIds) await sendOp("grade", { cell_id: id, grade: g });
  }

  async function linkSelected() {
    if (selectedIds.length < 2) return;
    await sendOp("link", {
      target_cell_id: selectedIds[0],
      source_cell_ids: selectedIds.slice(1),
      cell_ids: selectedIds,
      grade_choice: Number(prompt("Grade for the linked cell (0–5)", "0") ?? "0"),
    });
  }

  async function commitSnapshot() {
    await api("/api/snapshots", {
      method: "POST",
      body: JSON.stringify({ stack_id: stackId, name: `snap-${Date.now()}`, notes: "" }),
    });
    alert("Snapshot committed (immutable training freeze)");
  }

  if (!stack || !plane) {
    return <div style={{ padding: "1rem" }}>{error || "Loading stack…"}</div>;
  }

  const prevPlane = planes[Math.max(0, planeIndex - 1)];
  const nextPlane = planes[Math.min(planes.length - 1, planeIndex + 1)];

  return (
    <div className="workspace">
      <aside className="panel">
        <Link to={`/projects/${stack.project_id}`}>← Project</Link>
        <h3>{stack.name}</h3>
        <Link to={`/stacks/${stackId}/cascade`}>Two-stage boxes & triplets</Link>
        <div className="status-pill">{saveState}</div>
        <div className="muted" style={{ marginTop: 8 }}>
          Collaborators: {presence.map((u) => u.username).join(", ") || "just you"}
        </div>
        <h4>Tools</h4>
        <div className="toolbar">
          {(["select", "draw", "erase", "branch", "soma", "coverage"] as ToolMode[]).map((m) => (
            <button key={m} className={mode === m ? "active" : ""} onClick={() => setMode(m)}>
              {m}
            </button>
          ))}
          <label>Branch radius (px)<input type="number" min="0.5" max="100" step="0.5" value={branchRadius} onChange={e=>setBranchRadius(Number(e.target.value))}/></label>
          <select value={coverageKind} onChange={e=>setCoverageKind(e.target.value)}><option value="fully_annotated">Fully annotated</option><option value="background">Known background</option><option value="uncertain">Uncertain</option></select>
          <label><input type="checkbox" checked={showSuggestions} onChange={e=>setShowSuggestions(e.target.checked)}/>Model suggestions (orange)</label>
          <label><input type="checkbox" checked={showCoverage} onChange={e=>setShowCoverage(e.target.checked)}/>Annotation regions</label>
          <button onClick={() => setShowMasks((v) => !v)}>Masks (X)</button>
          <button onClick={() => setShowOutlines((v) => !v)}>Outlines (Z)</button>
          <label className="muted">
            Opacity
            <input
              type="range"
              min={0.1}
              max={0.9}
              step={0.05}
              value={fillOpacity}
              onChange={(e) => setFillOpacity(Number(e.target.value))}
            />
          </label>
          {[1, 2, 3, 4, 5].map((g) => (
            <button key={g} onClick={() => setGrade(g)}>
              Q{g}
            </button>
          ))}
          <button onClick={linkSelected}>Same cell</button>
          <button
            onClick={() =>
              selectedIds[0] &&
              sendOp("delete", { cell_id: selectedIds[0], cell_ids: selectedIds })
            }
          >
            Delete
          </button>
          <button className="primary" onClick={commitSnapshot}>
            Commit snapshot
          </button>
        </div>
        <h4>Work regions</h4>
        <button onClick={() => setDrawingRegion(true)}>Draw new region</button>
        <div className="cell-list" style={{ marginTop: 8 }}>
          <button className={!regionId ? "active" : ""} onClick={() => setRegionId(null)}>
            Whole slide
          </button>
          {stack.work_regions
            .slice()
            .sort((a: any, b: any) => a.completion_score - b.completion_score)
            .map((w: any) => (
              <button key={w.id} className={regionId === w.id ? "active" : ""} onClick={() => setRegionId(w.id)}>
                {w.name} · {w.completion_score}/10
              </button>
            ))}
        </div>
        <h4>Cells</h4>
        <div className="cell-list">
          {cells.map((c) => (
            <button
              key={c.id}
              className={selectedIds.includes(c.id) ? "active" : ""}
              style={{ borderLeft: `4px solid ${c.color}` }}
              onClick={() => setSelectedIds([c.id])}
            >
              {c.stable_id} · G{c.grade}
            </button>
          ))}
        </div>
      </aside>

      <div className="canvas-wrap">
        <AnnotationCanvas
          onViewport={setView}
          branchRadius={branchRadius}
          planeId={plane.id}
          width={plane.width}
          height={plane.height}
          levels={plane.levels || 1}
          mode={drawingRegion ? "draw" : mode}
          showMasks={showMasks}
          showOutlines={showOutlines}
          fillOpacity={fillOpacity}
          cells={displayCells}
          coverage={showCoverage?coverage:EMPTY_COVERAGE}
          selectedIds={selectedIds}
          region={region}
          onSelect={(ids, additive) =>
            setSelectedIds((prev) => (additive ? Array.from(new Set([...prev, ...ids])) : ids))
          }
          onLoopComplete={onLoopComplete}
          onBranchComplete={onBranchComplete}
        />
        <div className="zbar">
          <input aria-label="Focal plane" type="range" min="0" max={planes.length-1} value={planeIndex} onChange={e=>setPlaneIndex(Number(e.target.value))}/>
          <button onClick={() => setPlaneIndex((i) => Math.max(0, i - 1))} disabled={planeIndex === 0}>
            Prev [
          </button>
          <span>
            Plane {planeIndex + 1}/{planes.length} · z={plane.z_um ?? "?"} µm · {plane.filename}
          </span>
          <button
            onClick={() => setPlaneIndex((i) => Math.min(planes.length - 1, i + 1))}
            disabled={planeIndex >= planes.length - 1}
          >
            ] Next
          </button>
          <div className="neighbor">
            <NeighborView stackId={stackId!} plane={planeIndex>0?prevPlane:null} view={view} revision={revision} onChoose={()=>setPlaneIndex(i=>Math.max(0,i-1))}/>
            <NeighborView stackId={stackId!} plane={planeIndex<planes.length-1?nextPlane:null} view={view} revision={revision} onChoose={()=>setPlaneIndex(i=>Math.min(planes.length-1,i+1))}/>
          </div>
          {error && <span className="status-pill bad">{error}</span>}
        </div>
      </div>

      <aside className="panel right">
        <h3>Inspector</h3>
        {selectedIds[0] ? (
          (() => {
            const c = cells.find((x) => x.id === selectedIds[0]);
            if (!c) return <p className="muted">Selected cell not on this plane</p>;
            return (
              <div className="help">
                <div>
                  <strong>{c.stable_id}</strong>
                </div>
                <div>Grade {c.grade} (whole 3D cell)</div>
                <div>Soma: {c.soma_status}</div>
                <div>Origin: {c.origin}</div>
                <div>Review: {c.review_status}</div>
                <div>Truncated: {String(c.truncated)}</div>
                <div>Notes: {c.notes || "—"}</div>
                <div>Revision: {c.revision}</div>
                <button
                  onClick={() =>
                    sendOp("set_soma_status", { cell_id: c.id, soma_status: "known_absent" })
                  }
                >
                  Mark soma absent
                </button>
              </div>
            );
          })()
        ) : (
          <p className="muted">Select a cell</p>
        )}
        <ReviewPanel stackId={stackId!} projectId={stack.project_id} revision={revision} refreshToken={reviewEpoch} onChanged={refreshAnnotations}/>
        <h4>Calibration</h4>
        <div className="help">
          {stack.pixel_size_x_um} × {stack.pixel_size_y_um} µm/px
        </div>
      </aside>
    </div>
  );
}


