import numpy as np
import pytest
import torch
from astroseg.volume_loss import volume_loss
from astroseg.volume_semisupervised import teacher_loss,UnlabeledVolumeDataset

def inputs(grade):
    shape=(1,2,1,16,16)
    output={'mask_logits':torch.zeros(shape,requires_grad=True),'objectness_logits':torch.zeros(1,2,requires_grad=True),'semantic_logits':torch.zeros(1,1,2,16,16,requires_grad=True),'embeddings':torch.randn(1,1,4,16,16,requires_grad=True)}
    mask=torch.ones(1,1,16,16,dtype=torch.bool)
    target={'masks':mask,'somas':torch.zeros_like(mask),'soma_known':torch.tensor([False]),'valid':torch.ones(1,16,16,dtype=torch.bool),'grades':torch.tensor([grade])}
    return output,target

@pytest.mark.parametrize('grade',[0,2,3])
def test_untrusted_grades_never_teach_precise_shape(grade):
    output,target=inputs(grade);loss,_=volume_loss(output,[target]);loss.backward()
    assert output['mask_logits'].grad.abs().sum()==0
    assert output['semantic_logits'].grad is None or output['semantic_logits'].grad.abs().sum()==0
    if grade==3:assert output['objectness_logits'].grad.abs().sum()>0

def test_grade4_shape_gradient_is_weaker():
    grads=[]
    for grade in [4,5]:
        output,target=inputs(grade);loss,_=volume_loss(output,[target]);loss.backward();grads.append(output['mask_logits'].grad.abs().sum())
    assert grads[0]==pytest.approx(float(grads[1])*.5,rel=1e-5)

def test_consistency_and_pseudo_have_real_gradients_and_ignore_query_order():
    student,_=inputs(5);teacher={k:v.detach().clone()+3 for k,v in student.items()}
    valid=torch.ones(1,1,16,16,dtype=torch.bool)
    consistency,pseudo=teacher_loss(student,teacher,valid,.8,.5)
    assert consistency>0 and pseudo>0
    (consistency+pseudo).backward();assert student['mask_logits'].grad.abs().sum()>0
    reverse={**teacher,'mask_logits':teacher['mask_logits'].flip(1),'objectness_logits':teacher['objectness_logits'].flip(1)}
    c,p=teacher_loss(student,reverse,valid,.8,.5)
    assert float(c)==pytest.approx(float(consistency));assert float(p)==pytest.approx(float(pseudo))

def test_unlabeled_sampler_needs_no_annotations(tmp_path):
    from test_volume import make_stack
    from astroseg.volume_data import fit_normalization
    stack=make_stack(tmp_path/'stack');stats=fit_normalization([stack],size=32)
    stack.data.pop('annotations')
    sample=UnlabeledVolumeDataset([stack],stats,patch_size=16)[0]
    assert sample['image'].shape==(5,6,16,16)

def test_finetune_and_consistency_smoke(tmp_path):
    from test_volume import make_stack
    from astroseg.volume_io import atomic_json
    from astroseg.volume_train import VolumeConfig,train_volume
    torch.set_num_threads(2)
    train=make_stack(tmp_path/'train','train','train');make_stack(tmp_path/'val','val','val')
    atomic_json(tmp_path/'dataset.json',{'schema_version':1,'stacks':['train/stack.json','val/stack.json']})
    base=VolumeConfig(width=8,queries=2,epochs=1,samples_per_stack=1,val_samples_per_stack=1,patch_size=16)
    parent=train_volume(tmp_path/'dataset.json',tmp_path/'parent',base)
    train.data.pop('annotations');train.data['stack_id']='unlabeled';atomic_json(tmp_path/'train'/'unlabeled.json',train.data)
    atomic_json(tmp_path/'unlabeled.json',{'schema_version':1,'stacks':['train/unlabeled.json']})
    cfg=VolumeConfig(**{**base.__dict__,'consistency_weight':.1,'pseudo_label_weight':.1})
    fine=train_volume(tmp_path/'dataset.json',tmp_path/'fine',cfg,init_from=parent,unlabeled_dataset=tmp_path/'unlabeled.json')
    state=torch.load(fine,map_location='cpu',weights_only=False)
    assert state['parent_checkpoint']==str(parent.resolve())
    assert state['teacher'] is not None
    assert 'train_consistency_loss' in state['metrics']

def test_roi_exports_global_coordinates_and_selected_planes(tmp_path,monkeypatch):
    from test_volume import make_stack,mocked_checkpoint
    from astroseg.volume_regions import predict_regions
    from astroseg.volume_io import Annotations
    stack=make_stack(tmp_path/'input','pilot','test')
    checkpoint,_,_=mocked_checkpoint(monkeypatch,tmp_path)
    results=predict_regions(checkpoint,stack.path,[{'x':4,'y':4,'width':24,'height':24,'plane_indices':[1]}],tmp_path/'regions',qc_limit=0)
    labels=Annotations(results[0]['path'],stack.shape)
    crop=labels.crop([0,1,2],0,0,32)
    assert not crop['masks'][:,0].any() and not crop['masks'][:,2].any()
    assert crop['masks'][:,1,8:12,8:28].any()
    assert all(cell.attrs['bbox_zyx'][1]>=8 for cell in labels.cells)

def test_pseudolabel_dataset_is_versioned_and_positive_only(tmp_path,monkeypatch):
    from test_volume import make_stack,mocked_checkpoint
    from astroseg.volume_io import atomic_json,load_dataset,Annotations
    import astroseg.volume_predict as predictor
    import astroseg.volume_pseudolabels as pseudo
    stack=make_stack(tmp_path/'input','training-only','train')
    stack.data.pop('annotations');atomic_json(stack.path,stack.data)
    checkpoint,calibration,_=mocked_checkpoint(monkeypatch,tmp_path)
    monkeypatch.setattr(pseudo,'load_volume_model',predictor.load_volume_model)
    atomic_json(tmp_path/'dataset.json',{'schema_version':1,'stacks':['input/stack.json']})
    result=pseudo.generate_pseudolabels(checkpoint,tmp_path/'dataset.json',tmp_path/'pseudo',calibration=calibration)
    source=load_dataset(result)[0];labels=Annotations(source.resolve(source.data['annotations']),source.shape)
    assert labels.root.attrs['origin']=='pseudo'
    assert len(labels.cells)==2
    assert not labels.root['valid'][0,0,0]

def test_resume_preserves_history_and_epoch(tmp_path):
    from test_volume import make_stack
    from astroseg.volume_io import atomic_json
    from astroseg.volume_train import VolumeConfig,train_volume
    torch.set_num_threads(2)
    make_stack(tmp_path/'train','train','train');make_stack(tmp_path/'val','val','val')
    atomic_json(tmp_path/'dataset.json',{'schema_version':1,'stacks':['train/stack.json','val/stack.json']})
    cfg=VolumeConfig(width=8,queries=2,epochs=1,samples_per_stack=1,val_samples_per_stack=1,patch_size=16)
    train_volume(tmp_path/'dataset.json',tmp_path/'run',cfg)
    cfg.epochs=2
    train_volume(tmp_path/'dataset.json',tmp_path/'run',cfg,resume_from=tmp_path/'run')
    state=torch.load(tmp_path/'run'/'last.pt',map_location='cpu',weights_only=False)
    import json
    assert state['epoch']==2 and len(json.loads((tmp_path/'run'/'history.json').read_text()))==2
