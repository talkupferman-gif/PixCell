// Persistent operation IDs make retries idempotent. No slide pixels are stored.
export type Draft={client_op_id:string,base_revision:number,op_type:string,payload:any};
const key=(stack:string,user:string)=>`astroseg-drafts-v1:${user}:${stack}`;
export function drafts(stack:string,user:string):Draft[]{try{return JSON.parse(localStorage.getItem(key(stack,user))||'[]');}catch{return [];}}
export function remember(stack:string,user:string,item:Draft){const rows=drafts(stack,user);if(!rows.some(r=>r.client_op_id===item.client_op_id)){rows.push(item);localStorage.setItem(key(stack,user),JSON.stringify(rows));}}
export function forget(stack:string,user:string,id:string){localStorage.setItem(key(stack,user),JSON.stringify(drafts(stack,user).filter(r=>r.client_op_id!==id)));}
