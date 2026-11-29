import {useEffect, useState} from 'react';
import {api} from '../lib/api';

type Props={stackId:string,op:any,revision:number,onResolve:(choice:string,revision:number)=>void};
const variants=['base','current','proposed'] as const;
const titles={base:'Before concurrent edits',current:'Current shared annotation',proposed:'After applying my edit to current'};

export default function ConflictReview({stackId,op,revision,onResolve}:Props){
 const [preview,setPreview]=useState<any>(null),[images,setImages]=useState<Record<string,string>>({}),[error,setError]=useState(''),[reload,setReload]=useState(0),[manual,setManual]=useState(false);
 useEffect(()=>{
  const controller=new AbortController();const urls:string[]=[];
  setPreview(null);setImages({});setError('');setManual(false);
  (async()=>{
   try{
    const root=`/api/stacks/${stackId}/conflicts/${op.id}/preview`;
    const metadata=await api(root,{signal:controller.signal});
    const loaded=await Promise.all(variants.map(async variant=>{
     const response=await api<Response>(`${root}/${variant}?expected_revision=${metadata.revision}`,{signal:controller.signal});
     const blob=await response.blob();
     if(controller.signal.aborted)throw new DOMException('Aborted','AbortError');
     const url=URL.createObjectURL(blob);urls.push(url);return [variant,url];
    }));
    if(!controller.signal.aborted){setPreview(metadata);setImages(Object.fromEntries(loaded));}
   }catch(e:any){if(!controller.signal.aborted)setError(e.message||String(e));}
  })();
  return ()=>{controller.abort();urls.forEach(URL.revokeObjectURL);};
 },[stackId,op.id,reload]);
 const stale=!!preview&&preview.revision!==revision;
 return <div className="conflict-review" role="group" aria-label="Conflict comparison">
  <h4>Resolve my {op.type} edit</h4>
  {error?<><p role="alert">Visual comparison unavailable: {error}</p><details><summary>Operation details</summary><pre>{JSON.stringify(op.payload,null,2)}</pre></details><label><input type="checkbox" checked={manual} onChange={e=>setManual(e.target.checked)}/>I inspected all affected cells in the main viewer at revision {revision}.</label></>:!preview?<p>Loading comparison…</p>:<>
   <p>Plane depth: {preview.z_um??'unknown'} µm · native bounds: {preview.bounds_xywh.join(', ')} · reviewed revision {preview.revision}</p>
   <div style={{display:'grid',gridTemplateColumns:'repeat(auto-fit,minmax(160px,1fr))',gap:8}}>
    {variants.map(variant=><figure key={variant} style={{margin:0}}><figcaption>{titles[variant]}</figcaption>{variant==='base'&&!preview.base_available?<p>Historical base unavailable; no annotation is inferred.</p>:<img alt={titles[variant]} src={images[variant]} style={{width:'100%'}}/>}<p>{preview[variant].map((cell:any)=>`${cell.cell_id.slice(0,8)}: grade ${cell.grade}, soma ${cell.soma_status}${cell.notes?`, notes: ${cell.notes}`:''}`).join('; ')||'No cell'}</p></figure>)}
   </div>
   <p>Blue: historical mask. Green: shared mask. Orange: result of replaying this operation. Separate cells retain their identities.</p>
   {stale&&<p role="alert">Annotations changed. Refresh before applying this edit.</p>}
  </>}
  <button onClick={()=>setReload(v=>v+1)}>Refresh comparison</button>
  <button onClick={()=>onResolve('keep_current',revision)}>Keep current</button>
  <button disabled={preview?stale:!manual} onClick={()=>onResolve('apply_proposed',preview?.revision??revision)}>Apply my edit to current</button>
 </div>;
}
