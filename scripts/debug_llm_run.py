import os, time, json, logging, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

for line in open('.env', encoding='utf-8'):
    line = line.strip()
    if line and not line.startswith('#') and '=' in line:
        k, _, v = line.partition('=')
        os.environ.setdefault(k.strip(), v.strip())
os.environ['APP_ENV'] = 'test'
logging.basicConfig(level=logging.ERROR)

from runtime import config
config.LLM_PROVIDER = 'real'
from runtime.bootstrap import run_bootstrap
run_bootstrap()
from fastapi.testclient import TestClient
from runtime.api.app import app

client = TestClient(app)
H = {'X-Tenant-Id': 't1'}
scenario = sys.argv[1] if len(sys.argv) > 1 else 'ticket_triage_v1'
r = client.post('/api/v1/tasks', headers=H, json={
    'user_id': 't1_analyst_1', 'scenario_id': scenario, 'input': {'customer_id': 'c_zhang'}})
run_id = r.json()['run_id']
for _ in range(180):
    time.sleep(0.5)
    body = client.get(f'/api/v1/tasks/{run_id}', headers=H).json()
    if body['status'] in ('SUCCEEDED', 'PARTIAL_SUCCEEDED', 'FAILED', 'WAITING_APPROVAL'):
        break
print('status:', body['status'], body.get('error_code'))
steps = client.get(f'/api/v1/tasks/{run_id}/steps', headers=H).json()['steps']
for s in steps:
    print(' ', s['step_id'], s['status'], s['error_code'])
