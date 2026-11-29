import {useEffect,useState} from 'react';
import {api} from '../lib/api';
type Choice={snapshot_id:string,split:string,donor_id:string,specimen_id:string,modality:string,stain_matrix:string,depth_mode:string,depth_evidence:string,calibration_confirmed:boolean,z:string[]};
export default function DatasetWizard({projectId,onSubmitted}:{projectId:string,onSubmitted:()=>void}){
 const [options,setOptions]=useState<any[]>([]),[selected,setSelected]=useState<Record<string,Choice>>({}),[step,setStep]=useState(1),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 useEffect(()=>{api(`/api/projects/${projectId}/dataset-options`).then(setOptions).catch(e=>setError(e.message));},[projectId]);
 const update=(id:string,patch:Partial<Choice>)=>{setSelected(previous=>({...previous,[id]:{...previous[id],...patch}}));setStep(1);};
 const rows=options.filter(option=>selected[option.stack_id]);
 function validation(){
  if(rows.length<2)return 'Choose at least two source stacks with independent donors.';
  const splits=new Set<string>(),donors=new Map<string,string>();
  for(const row of rows){const choice=selected[row.stack_id];
   if(!choice.donor_id.trim()||!choice.specimen_id.trim())return 'Enter donor and specimen identifiers for each selection.';
   if(donors.has(choice.donor_id.trim())&&donors.get(choice.donor_id.trim())!==choice.split)return 'The same donor cannot appear in different dataset splits.';
   donors.set(choice.donor_id.trim(),choice.split);splits.add(choice.split);
   if(choice.z.some((z,index)=>z.trim()===''||!Number.isFinite(Number(z))||(index>0&&Number(z)<=Number(choice.z[index-1]))))return 'Enter verified, strictly increasing focal depths for every plane.';
   if(choice.modality==='brightfield'&&!choice.stain_matrix.trim())return 'Choose the reviewed brightfield stain matrix path.';
   if(!choice.calibration_confirmed||choice.depth_evidence.trim().length<8)return 'Confirm physical calibration and explain the acquisition/depth review.';
  }
  return !splits.has('train')||!splits.has('val')?'Include training and validation donors.':'';
 }
 async function submit(){const problem=validation();if(problem){setError(problem);return;}setBusy(true);try{
  const result=await api(`/api/projects/${projectId}/datasets/guided`,{method:'POST',body:JSON.stringify({selections:rows.map(row=>{const choice=selected[row.stack_id];return {...choice,z:undefined,z_positions_um:choice.z.map(Number),pixel_size_x_um:row.pixel_size_x_um,pixel_size_y_um:row.pixel_size_y_um,stain_matrix:choice.stain_matrix||null};})})});
  onSubmitted();if(result.status==='failed')throw new Error('Export submission failed. Inspect the job error below.');
  setError('');setStep(3);
 }catch(e:any){setError(e.message||String(e));}finally{setBusy(false);}}
 return <section className="card" aria-label="Dataset preparation"><h3>Prepare a training dataset</h3><p>Choose frozen snapshots, assign donors to splits, then review acquisition details. No JSON editing or slide upload is required.</p>
 {error&&<p role="alert">{error}</p>}{options.length===0&&<p>Create annotation snapshots first. Only projects you can access appear here.</p>}
 {step===1&&options.map(row=>{const choice=selected[row.stack_id];return <fieldset key={row.stack_id}><legend><label><input type="checkbox" checked={!!choice} onChange={e=>{if(e.target.checked)update(row.stack_id,{snapshot_id:row.snapshots[0].id,split:'train',donor_id:row.donor_id||'',specimen_id:row.specimen_id||'',modality:'brightfield',stain_matrix:'',depth_mode:'projection',depth_evidence:'',calibration_confirmed:false,z:row.planes.map((p:any)=>p.z_um==null?'':String(p.z_um))});else{setSelected(previous=>{const copy={...previous};delete copy[row.stack_id];return copy;});}}}/>{row.project_name} / {row.stack_name}</label></legend>
 {choice&&<div style={{display:'grid',gap:8}}>
 <label>Frozen snapshot<select value={choice.snapshot_id} onChange={e=>update(row.stack_id,{snapshot_id:e.target.value})}>{row.snapshots.map((s:any)=><option key={s.id} value={s.id}>{s.name} · revision {s.revision}</option>)}</select></label>
 <label>Dataset split<select value={choice.split} onChange={e=>update(row.stack_id,{split:e.target.value})}><option value="train">Training</option><option value="val">Validation</option><option value="test">Held-out test</option></select></label>
 <label>Donor identifier<input value={choice.donor_id} onChange={e=>update(row.stack_id,{donor_id:e.target.value})}/></label><label>Specimen identifier<input value={choice.specimen_id} onChange={e=>update(row.stack_id,{specimen_id:e.target.value})}/></label>
 <p>Registered spacing: {row.pixel_size_x_um} × {row.pixel_size_y_um} µm/pixel. Change incorrect spacing in registration before exporting annotations.</p>
 {row.planes.map((plane:any,index:number)=><label key={plane.id}>{plane.name}: depth (µm)<input type="number" step="any" value={choice.z[index]} onChange={e=>update(row.stack_id,{z:choice.z.map((z,i)=>i===index?e.target.value:z)})}/></label>)}
 <label>Input signals<select value={choice.modality} onChange={e=>update(row.stack_id,{modality:e.target.value})}><option value="brightfield">Brightfield RGB with reviewed stain separation</option><option value="engineered">Already packed fluorescence-like RGB</option></select></label>
 {choice.modality==='brightfield'&&<label>Reviewed stain matrix path<input placeholder="/application-storage/stain_matrix.npy" value={choice.stain_matrix} onChange={e=>update(row.stack_id,{stain_matrix:e.target.value})}/></label>}
 <label>Supported reconstruction<select value={choice.depth_mode} onChange={e=>update(row.stack_id,{depth_mode:e.target.value})}><option value="projection">Projected morphology / cross-focus association</option><option value="optical_3d">Reviewed optical 3D reconstruction</option></select></label>
 <label>Acquisition review notes<textarea value={choice.depth_evidence} onChange={e=>update(row.stack_id,{depth_evidence:e.target.value})}/></label>
 <label><input type="checkbox" checked={choice.calibration_confirmed} onChange={e=>update(row.stack_id,{calibration_confirmed:e.target.checked})}/>I verified pixel spacing, plane depths, signal mapping and the supported depth interpretation.</label>
 </div>}</fieldset>;})}
 {step===1&&<button disabled={busy} onClick={()=>{const problem=validation();setError(problem);if(!problem)setStep(2);}}>Review dataset</button>}
 {step===2&&<div><h4>Confirm frozen dataset</h4><ul>{rows.map(row=><li key={row.stack_id}>{row.project_name} / {row.stack_name} — donor {selected[row.stack_id].donor_id} — {selected[row.stack_id].split} — {selected[row.stack_id].depth_mode} — {row.planes.length} planes</li>)}</ul><p>Annotations remain editable, but this export uses only the selected immutable snapshots. Export runs as a cluster job.</p><button onClick={()=>setStep(1)}>Back</button><button disabled={busy} onClick={submit}>{busy?'Submitting…':'Queue reviewed dataset export'}</button></div>}
 {step===3&&<p role="status">Dataset export queued. Its job output will contain dataset.json; live annotation can continue.</p>}
 </section>;
}
