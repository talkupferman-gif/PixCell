import pytest
from test_correctness import setup_stack

def draw(client,headers,stack,identity='one'):
    return client.post(f"/api/stacks/{stack['id']}/ops",headers=headers,json={'client_op_id':identity,'base_revision':0,'op_type':'draw_new','payload':{'plane_id':stack['planes'][0]['id'],'points':[[10,10],[30,10],[30,30],[10,30]]}}).json()

def test_undo_redo_and_conflict_guard(client,auth_header,fixture_dir):
    _,stack=setup_stack(client,auth_header,fixture_dir);created=draw(client,auth_header,stack)
    url=f"/api/stacks/{stack['id']}"
    undone=client.post(f"{url}/ops/{created['op_id']}/inverse",headers=auth_header,json={'client_op_id':'undo'})
    assert undone.status_code==200,undone.text
    rows=client.get(url+'/annotations',params={'plane_id':stack['planes'][0]['id']},headers=auth_header).json()['cells'];assert rows==[]
    redone=client.post(f"{url}/ops/{undone.json()['op_id']}/inverse",headers=auth_header,json={'client_op_id':'redo'})
    assert redone.status_code==200,redone.text
    cid=created['result']['cell_id']
    client.post(url+'/ops',headers=auth_header,json={'client_op_id':'grade','base_revision':redone.json()['result_revision'],'op_type':'grade','payload':{'cell_id':cid,'grade':4}})
    stale=client.post(f"{url}/ops/{redone.json()['op_id']}/inverse",headers=auth_header,json={'client_op_id':'stale'})
    assert stale.status_code==409

def test_history_and_conflict_resolution(client,auth_header,fixture_dir):
    _,stack=setup_stack(client,auth_header,fixture_dir);created=draw(client,auth_header,stack)
    url=f"/api/stacks/{stack['id']}";cid=created['result']['cell_id']
    first=client.post(url+'/ops',headers=auth_header,json={'client_op_id':'gradeA','base_revision':1,'op_type':'grade','payload':{'cell_id':cid,'grade':4}}).json()
    conflict=client.post(url+'/ops',headers=auth_header,json={'client_op_id':'gradeB','base_revision':1,'op_type':'grade','payload':{'cell_id':cid,'grade':3}}).json()
    assert conflict['status']=='conflict'
    result=client.post(f"{url}/conflicts/{conflict['op_id']}/resolve",headers=auth_header,json={'choice':'apply_proposed','expected_revision':first['result_revision']})
    assert result.status_code==200,result.text
    assert result.json()['status']=='applied'
    history=client.get(url+'/history',headers=auth_header).json();assert any(h['can_undo'] for h in history)

def test_snapshot_restore_is_scoped_and_versioned(client,auth_header,fixture_dir):
    _,stack=setup_stack(client,auth_header,fixture_dir);created=draw(client,auth_header,stack)
    url=f"/api/stacks/{stack['id']}";cid=created['result']['cell_id']
    snapshot=client.post('/api/snapshots',headers=auth_header,json={'stack_id':stack['id'],'name':'before'}).json()
    grade=client.post(url+'/ops',headers=auth_header,json={'client_op_id':'change','base_revision':1,'op_type':'grade','payload':{'cell_id':cid,'grade':4}}).json()
    response=client.post(f"{url}/snapshots/{snapshot['id']}/restore",headers=auth_header,json={'cell_ids':[cid],'expected_revision':grade['result_revision'],'client_op_id':'restore'})
    assert response.status_code==200,response.text
    cells=client.get(url+'/annotations',params={'plane_id':stack['planes'][0]['id']},headers=auth_header).json()['cells']
    assert cells[0]['grade']==0
