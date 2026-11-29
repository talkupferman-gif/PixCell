import { useState, useEffect } from "react";
import { api } from "../lib/api";

export type Overlay = { id: string; xyxy: number[]; color: string; score: number; run: string; proposal: number; reviewed: boolean; owner: string | null };
type Run = {id:string;name:string;scope:string;status:string;completed:number;total:number;processed:boolean;error?:string};
export function DetectorRuns({project,tile,version,onOverlay,onError}:{
  project:string;tile:string;version:number;onOverlay:(v:Overlay[])=>void;onError:(s:string)=>void
}) {
  const [models,setModels]=useState<{id:string;name:string;metrics:any}[]>([]);
  const [side,setSide]=useState("");
  const [files,setFiles]=useState<string[]>([]);
  const [file,setFile]=useState("");
  const [name,setName]=useState("");
  const [model,setModel]=useState("");
  const metrics=models.find(m=>m.id===model)?.metrics;
  const [runs,setRuns]=useState<Run[]>([]);
  const [first,setFirst]=useState("");
  const [second,setSecond]=useState("");
  const [threshold,setThreshold]=useState(.4);
  const [message,setMessage]=useState("");
  const [pending,setPending]=useState(false);
  const [tick,setTick]=useState(0);
  const base="/api/detection-tiles/"+tile+"/detector-runs";
  const registry="/api/projects/"+project+"/box-detectors";
  useEffect(()=>{
    let active=true;
    async function refresh(){
      const [catalog,history]=await Promise.all([api(registry),api(base)]);
      if(active){setModels(catalog.models);setFiles(catalog.files);setRuns(history);}
    }
    const refreshSafe=()=>refresh().catch(e=>active&&onError(e.message));
    refreshSafe();
    const timer=setInterval(refreshSafe,6000);
    return ()=>{active=false;clearInterval(timer);};
  },[registry,base,tick]);
  const ready=runs.filter(r=>r.status==="completed").map(r=>r.id).join(",");
  useEffect(()=>{
    let active=true;
    onOverlay([]);
    Promise.all([first,second].map(async(id,index)=>{
      if(!id||!ready.split(",").includes(id)||(index===1&&id===first))return [];
      const rows=await api(base+"/"+id+"?threshold="+threshold);
      return rows.filter((r:any)=>!r.reviewed).map((r:any)=>({
        id:id+"/"+r.id,run:id,proposal:r.id,xyxy:r.saved?.xyxy||r.xyxy,reviewed:r.reviewed,
        owner:r.owner,score:r.score,color:r.saved?"#0066ff":index===0?"#ff922b":"#e974ff"
      }));
    })).then(async groups=>{
      const errors=side&&model?await api("/api/detection-tiles/"+tile+"/box-validation/"+model+"/"+side):[];
      const markers=errors.map((r:any,i:number)=>({id:"error/"+i,run:"",proposal:0,xyxy:r.xyxy,
        reviewed:true,owner:tile,score:r.score||0,color:r.kind==="miss"?"#f03e3e":r.kind==="loose fit"?"#ffd43b":"#20c997"}));
      const neighbors=await api("/api/detection-tiles/"+tile+"/neighbor-boxes");
      const saved=neighbors.map((b:any)=>({...b,id:"saved/"+b.id,color:"#0066ff",reviewed:true,score:0,run:"",proposal:0}));
      if(active)onOverlay([...groups.flat(),...markers,...saved]);
    }).catch(e=>active&&onError(e.message));
    return ()=>{active=false;};
  },[first,second,ready,threshold,base,version,tile,side,model]);
  async function submit(scope:"tile"|"plane"|"register"){
    setPending(true);
    try{
      const registration=scope==="register";
      const job=await api(registration?registry:base,{method:"POST",body:JSON.stringify(
        registration?{checkpoint:file,name,family:"cellfinder-v1.2"}:{model_id:model,scope})});
      if(job.error)throw Error(job.error);
      setMessage(job.id.slice(0,8)+" · "+job.status);
      if(!registration)setFirst(job.id);
      setTick(n=>n+1);
    }catch(e:any){onError(e.message);}finally{setPending(false);}
  }
  const pick=(label:string,value:string,change:(v:string)=>void)=><label className={label==="Orange"?"orange-overlay":"magenta-overlay"}>{label} <select value={value} onChange={e=>change(e.target.value)}>
    <option value="">Hidden</option>{runs.map(r=><option key={r.id} value={r.id}>{r.name} · {r.id.slice(0,8)}</option>)}
  </select></label>;
  return <details className="card detector-panel"><summary>Box detectors</summary>
    <div className="detector-controls">
    <label>Detector <select value={model} onChange={e=>setModel(e.target.value)}>
      <option value="">Choose version</option>{models.map(m=><option key={m.id} value={m.id}>{m.name}</option>)}
    </select></label>
    <button disabled={!model||pending} onClick={()=>submit("tile")}>Run on tile</button>
    <button disabled={!model||pending} onClick={()=>submit("plane")}>Run on whole plane</button>
    </div>
    <details><summary>Register CellFinder checkpoint</summary>
      <select aria-label="Cluster checkpoint" value={file} onChange={e=>setFile(e.target.value)}><option value="">Choose cluster file</option>{files.map(f=><option key={f}>{f}</option>)}</select>
      <input aria-label="Version name" placeholder="Version name" value={name} onChange={e=>setName(e.target.value)}/>
      <button disabled={!file||!name.trim()||pending} onClick={()=>submit("register")}>Validate and register</button>
    </details>
    <div className="detector-controls">{pick("Orange",first,setFirst)} {pick("Magenta",second,setSecond)}
      <label> Minimum confidence <input type="number" step=".05" min=".05" max="1" value={threshold} onChange={e=>setThreshold(Math.min(1,Math.max(.05,Number(e.target.value))))}/></label>
    </div>{runs.filter(r=>r.id===first||r.id===second).map(r=><div key={r.id}>{r.name} · {r.status} · {r.completed}/{r.total} tiles · {r.processed?"tile processed":"tile unprocessed"} {r.error}</div>)}
    {metrics?.validation && <fieldset><legend>Held-out donor validation</legend>
      <table><thead><tr><th>Version</th><th>Precision</th><th>Recall</th><th>AP50</th><th>Matched IoU</th></tr></thead>
      <tbody>{[["Parent",metrics.parent_validation],["Fine-tuned",metrics.validation]].map(([label,m])=>
        <tr key={label}><th>{label}</th>{["precision","recall","ap50","matched_iou"].map(k=><td key={k}>{m[k]?.toFixed(3)??"—"}</td>)}</tr>)}</tbody></table>
      <label>Tile errors <select value={side} onChange={e=>setSide(e.target.value)}><option value="">Hidden</option><option value="parent">Parent</option><option value="child">Fine-tuned</option></select></label>
      <span> Red: missed · Green: false positive · Yellow: loose box</span></fieldset>}
    {runs.filter(r=>(r.id===first||r.id===second)&&["failed","canceled"].includes(r.status)).map(r=>
      <button key={r.id} onClick={()=>api(base+"/"+r.id+"/retry",{method:"POST"}).then(j=>{setFirst(j.id);setTick(n=>n+1);}).catch(e=>onError(e.message))}>Retry {r.name}</button>)}
    <output>{message}</output></details>;
}

