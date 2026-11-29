import {useEffect,useState} from 'react';
import {api,uid} from '../lib/api';
import ConflictReview from './ConflictReview';

export default function ReviewPanel({stackId,projectId,revision,refreshToken=0,onChanged}:{stackId:string,projectId:string,revision:number,refreshToken?:number,onChanged:()=>void}){
 const [history,setHistory]=useState<any[]>([]),[snapshots,setSnapshots]=useState<any[]>([]),[suggestions,setSuggestions]=useState<any[]>([]),[error,setError]=useState(''),[grade,setGrade]=useState(3),[redo,setRedo]=useState<string|null>(null);
 const [savedCells,setSavedCells]=useState<{snapshot:string,cells:any[]}|null>(null);
 const refresh=async()=>{setHistory(await api(`/api/stacks/${stackId}/history`));setSnapshots((await api(`/api/projects/${projectId}/snapshots`)).filter((s:any)=>s.stack_id===stackId));setSuggestions(await api(`/api/stacks/${stackId}/suggestions`));};
 useEffect(()=>{refresh().catch(e=>setError(String(e)));},[stackId,revision,refreshToken]);
 async function action(fn:()=>Promise<any>){try{setError('');await fn();await refresh();onChanged();}catch(e:any){setError(e.message||String(e));}}
 async function invert(id:string){const result=await api(`/api/stacks/${stackId}/ops/${id}/inverse`,{method:'POST',body:JSON.stringify({client_op_id:uid()})});setRedo(result.op_id);}
 return <section className="panel"><h3>Review & recovery</h3>{error&&<p role="alert">{error}</p>}
 {redo&&<button onClick={()=>action(()=>invert(redo))}>Redo / inverse last undo</button>}
 <h4>Suggestions</h4><label>Acceptance grade <select value={grade} onChange={e=>setGrade(+e.target.value)}>{[0,1,2,3,4,5].map(v=><option key={v}>{v}</option>)}</select></label>
 {suggestions.map(set=><div key={set.id}><strong>Model {set.model_id}</strong>{set.cells.map((cell:any)=><div key={cell.id}>{cell.id} · confidence {cell.confidence??'unknown'}<button onClick={()=>action(()=>api('/api/suggestions/accept',{method:'POST',body:JSON.stringify({suggestion_set_id:set.id,cell_ids:[cell.id],grade})}))}>Accept</button></div>)}</div>)}
 <h4>Snapshots</h4>{snapshots.map(s=><div key={s.id}>{s.name}<button onClick={()=>action(async()=>{setSavedCells({snapshot:s.id,cells:await api(`/api/stacks/${stackId}/snapshots/${s.id}/cells`)});})}>Browse saved cells</button><button onClick={()=>action(async()=>{const ids=prompt('Cell database IDs to restore (comma-separated). Other cells stay unchanged.');if(!ids)return;return api(`/api/stacks/${stackId}/snapshots/${s.id}/restore`,{method:'POST',body:JSON.stringify({cell_ids:ids.split(',').map(v=>v.trim()).filter(Boolean),expected_revision:revision,client_op_id:uid()})});})}>Restore selected cells</button></div>)}
 {savedCells&&<div><strong>Saved cells</strong>{savedCells.cells.map(cell=><div key={cell.id}>{cell.stable_id} · grade {cell.grade} · {cell.planes} planes<button onClick={()=>action(()=>api(`/api/stacks/${stackId}/snapshots/${savedCells.snapshot}/restore`,{method:"POST",body:JSON.stringify({cell_ids:[cell.id],expected_revision:revision,client_op_id:uid()})}))}>Restore this cell</button></div>)}</div>}
 <h4>History</h4>{history.map(op=><div key={op.id}><small>{op.type} · {op.status} · revision {op.revision}</small>{op.can_undo&&<button onClick={()=>action(()=>invert(op.id))}>Undo my operation</button>}{op.can_resolve&&<ConflictReview stackId={stackId} op={op} revision={revision} onResolve={(choice,reviewed)=>action(()=>api(`/api/stacks/${stackId}/conflicts/${op.id}/resolve`,{method:'POST',body:JSON.stringify({choice,expected_revision:reviewed})}))}/>}</div>)}
 </section>;
}

