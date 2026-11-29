import {useEffect,useState} from 'react';
import AnnotationCanvas from './AnnotationCanvas';
import {api} from '../lib/api';
export default function NeighborView({stackId,plane,view,revision,onChoose}:{stackId:string,plane:any,view:any,revision:number,onChoose:()=>void}){
 const [cells,setCells]=useState<any[]>([]);
 useEffect(()=>{if(!plane||!view)return;let current=true;const timer=setTimeout(()=>api(`/api/stacks/${stackId}/annotations?plane_id=${plane.id}&x=${Math.max(0,view.x)}&y=${Math.max(0,view.y)}&width=${view.width}&height=${view.height}`).then(result=>{if(current)setCells(result.cells);}).catch(()=>{}),120);return()=>{current=false;clearTimeout(timer);};},[plane?.id,view,revision]);
 if(!plane)return <div>No neighboring plane</div>;
 return <div onDoubleClick={onChoose} style={{height:150,position:'relative'}}><AnnotationCanvas readOnly syncView={view} planeId={plane.id} width={plane.width} height={plane.height} levels={plane.levels||1} mode="select" showMasks showOutlines={false} fillOpacity={.3} cells={cells} selectedIds={[]} onSelect={()=>{}} onLoopComplete={()=>{}} onBranchComplete={()=>{}}/><small style={{position:'absolute',top:0,background:'#000a'}}>{plane.filename} · {plane.z_um??'?'} µm · double-click to open</small></div>;
}
