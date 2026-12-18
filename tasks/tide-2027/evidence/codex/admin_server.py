"""Local-only operator/UI harness. All state/runtime paths redirected into a new temporary directory."""
import os,sys,tempfile,json,shutil,secrets,atexit
from pathlib import Path
ROOT=Path(__file__).resolve().parents[4]; OUT=Path(__file__).resolve().parent
work=tempfile.TemporaryDirectory(prefix='tide-codex-admin-');atexit.register(work.cleanup); r=Path(work.name)
os.environ['OHG2_ADMIN_DIR']=str(r/'data_lake/admin');os.environ['OPERATOR_AUTH_SECRET']=secrets.token_hex(32);os.environ['PYTHONDONTWRITEBYTECODE']='1'
sys.path.insert(0,str(ROOT/'backend'))
from app.services import dataset_definition_service as ds,dataset_state_service as ss,job_manager as jm,pipeline_service as ps,operator_audit_log as audit
from app.api import admin_datasets as api
from app.models.admin_dataset import DatasetState,ValidationStatus,DeployStatus,NormalizeStatus,StorageStatus
from app.services.file_hash import sha256_file
for m in [ds,ss,ps,api]:m._PROJECT_ROOT=r
ps._SCRIPTS_DIR=ROOT/'scripts';audit.AUDIT_LOG_PATH=r/'data_lake/admin/audit.jsonl'
defs=[x for x in json.loads((ROOT/'data_lake/registry/dataset_definitions.json').read_text()) if x['dataset_id'] in ['TIDE-JMA-JAPAN-2026-001','TIDE-JMA-JAPAN-2027-001']]
for d in defs:d.update(auto_deploy=True,deploy_mode='replace_dir')
p=r/'data_lake/registry/dataset_definitions.json';p.parent.mkdir(parents=True);p.write_text(json.dumps(defs));ds._instance=ds.DatasetDefinitionService(p)
ss._instance=ss.DatasetStateService()
live=r/'data_runtime/backend/tide/jma';shutil.copytree(next((ROOT/'data_lake/_backup').glob('tide_2026_extremes_pre_r1_*/validated')),live)
for d in defs:
    vd=r/d['validated_storage_path'];shutil.copytree(ROOT/d['validated_storage_path'],vd)
    state=DatasetState(dataset_id=d['dataset_id'],validation_status=ValidationStatus.passed,normalize_status=NormalizeStatus.success,storage_status=StorageStatus.stored,deploy_status=DeployStatus.deployable,current_validated_path=str(vd),backup_path=str(live),is_deployable=True)
    ss._instance.save(state)
import app_operator
from fastapi import FastAPI,Request
from fastapi.staticfiles import StaticFiles
from fastapi.testclient import TestClient
client=TestClient(app_operator.app)
result=[]
for d in defs:
    for action in ['deploy','rollback']:
        response=client.post(f"/api/admin/datasets/{d['dataset_id']}/{action}",headers={'Authorization':'Bearer '+os.environ['OPERATOR_AUTH_SECRET']},json={})
        result.append({'dataset':d['dataset_id'],'action':action,'http_status':response.status_code,'body':response.json()})
        assert response.json()['error_code']=='TIDE_GENERATION_MANAGED'
(OUT/'admin_api.json').write_text(json.dumps(result,indent=2,ensure_ascii=False))
def hashes():return {p.name:sha256_file(p) for p in live.iterdir() if p.is_file()}
before=hashes()
@app_operator.app.get('/codex-status')
def status():
    current=hashes();(OUT/'admin_integrity.json').write_text(json.dumps({'before':before,'after':current,'unchanged':before==current},indent=2));return {'unchanged':before==current}
# Use an ephemeral authenticated session through actual login, not a real operator secret.
@app_operator.app.get('/codex-login')
def login():return {'token':os.environ['OPERATOR_AUTH_SECRET']}
app_operator.app.mount('/',StaticFiles(directory=ROOT/'operator/frontend-admin',html=True),name='static')
app=FastAPI();app.mount('/admin',app_operator.app)
import uvicorn
uvicorn.run(app,host='127.0.0.1',port=8879,log_level='warning')
