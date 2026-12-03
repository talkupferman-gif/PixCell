"""Exercise a release candidate using an isolated copy of the pilot database."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import time

from fastapi.testclient import TestClient

from annotator_platform.app import app
from annotator_platform.config import get_settings


def request(client, method, path, **kwargs):
    response = client.request(method, "/api" + path, **kwargs)
    response.raise_for_status()
    return response.json()


def run(family):
    qa = Path(os.environ["ANNOTATOR_CONFIG"]).resolve().parent
    settings = get_settings()
    assert settings.storage_root.resolve() == qa / "storage"
    project = settings.auth.self_service_project_id
    with sqlite3.connect(qa / "qa.db") as db:
        rows = db.execute("""select t.id,t.stack_id,t.plane_id,p.absolute_path,t.boxes_json,t.x,t.y
            from detection_tiles t join stack_planes p on p.id=t.plane_id
            join source_stacks s on s.id=t.stack_id where s.project_id=? and length(t.boxes_json)>2
            order by length(t.boxes_json) desc limit 2""",(project,)).fetchall()
    assert len(rows)==2
    # Smoke subsets share a slide. Their metrics verify plumbing only.
    snapshot = []
    for index,(tile,stack,plane,slide,data,x,y) in enumerate(rows):
        boxes = [b["xyxy"] for b in json.loads(data) if not b.get("deleted")]
        box=next(b for b in boxes if b[2]-b[0]<800 and b[3]-b[1]<800)
        a,b,c,d=box
        ox=max(0,int((a+c)/2)-512); oy=max(0,int((b+d)/2)-512)
        labels=[v for v in boxes if ox<=v[0]<v[2]<=ox+1024 and oy<=v[1]<v[3]<=oy+1024]
        snapshot.append(dict(tile_id=tile,version=1,rect=[ox,oy,1024,1024],donor="smoke-only",
                             split=["train","val"][index],slide=slide,boxes=labels))
    payload=json.dumps(snapshot,sort_keys=True).encode()
    dataset=hashlib.sha256(payload).hexdigest()
    folder=settings.storage_root / "simple_datasets" / project / "reviewed_tiles"
    folder.mkdir(parents=True,exist_ok=True)
    (folder/(dataset+".json")).write_bytes(payload)
    base=f"/projects/{project}"
    catalog=base+"/box-detectors"
    with TestClient(app) as client:
        guest=request(client,"POST","/auth/guest")
        client.headers["Authorization"]="Bearer "+guest["access_token"]
        tile_path=lambda i:f"/detection-tiles/{rows[i][0]}/detector-runs"
        assert client.post("/api"+tile_path(0),json={"model_id":"x"}).status_code==403
        user=request(client,"POST","/auth/signup",json={"username":"smoke-"+secrets.token_hex(5),"password":secrets.token_urlsafe(24)})
        client.headers["Authorization"]="Bearer "+user["access_token"]
        models=request(client,"GET",catalog)["models"]
        seed=next(m for m in models if m["architecture"]==family and m["metrics"].get("seed"))
        # Running detectors is a manager action: a self-service editor must be refused.
        denied=client.post("/api"+tile_path(0),json={"model_id":seed["id"],"family":family})
        assert denied.status_code==403 and "owner or admin" in denied.json()["detail"], denied.text
        me=request(client,"GET","/auth/me")
        with sqlite3.connect(qa/"qa.db") as db:  # private QA copy only
            db.execute("update project_members set role='owner' where project_id=? and user_id=?",(project,me["id"]))
        assert client.post("/api"+tile_path(0),json={"model_id":seed["id"],"family":"cellfinder-v1.2"}).status_code==422
        jobs=[]
        def submit(path,body):
            row=request(client,"POST",path,json=body)
            assert not row.get("error"), row
            jid=row["id"]
            jobs.append(jid)
            print(family,"submitted",path,jid,flush=True)
            return jid
        def wait(jid):
            for _ in range(540):
                jobs_list=request(client,"GET",base+"/jobs")
                job=next(r for r in jobs_list if r["id"]==jid)
                if job["status"]=="completed": return job
                if job["status"] in ("failed","canceled"):raise RuntimeError(job)
                time.sleep(4)
            raise TimeoutError(jid)
        preds=[submit(tile_path(i),dict(model_id=seed["id"],family=family,scope="tile")) for i in range(2)]
        trained=submit(catalog+"/train",dict(model_id=seed["id"],family=family,name="Smoke "+family,dataset_id=dataset,epochs=1,lr=0.0001))
        wait(trained)
        child=next(m for m in request(client,"GET",catalog)["models"] if m["metrics"].get("training_job")==trained)
        assert child["parent"]==seed["id"] and child["metrics"]["validation"] is not None
        preds.append(submit(tile_path(0),dict(model_id=child["id"],scope="tile")))
        counts=[]
        for n,jid in enumerate(preds):
            wait(jid)
            items=request(client,"GET",tile_path(n%2)+"/"+jid,params={"threshold":0.4})
            counts.append(len(items))
        report=dict(family=family,jobs=jobs,seed=seed["id"],child=child["id"],counts=counts,metrics=child["metrics"]["validation"])
        (qa/(family+".json")).write_text(json.dumps(report,indent=2))
        print(json.dumps(report),flush=True)


if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("family",choices=["bbbc-yolov5","yolo11","rtdetr","rfdetr-small"])
    run(p.parse_args().family)
