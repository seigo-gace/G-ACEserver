#!/usr/bin/env python3
"""Read-only post-power-loss checks; no stop/start, spool claim, repair or secrets."""
import json
import os
from pathlib import Path
import subprocess
import sys
import urllib.request

from gserver_apps import AppError, run, DOCKER_SOCKET
from local_docker import docker_command

# This program runs inside the existing Core. Token/SQLite rows never leave it.
CORE_CHECK = '''import os,json,pathlib,sqlite3,urllib.request
result={'owner_storage':'NOT_VERIFIED','sqlite_quick_check':'NOT_VERIFIED'}
try:
 opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
 key=pathlib.Path(os.environ['GSERVER_AUTH_FILE']).read_text().strip()
 for route in ('ready','files'):
  req=urllib.request.Request('http://127.0.0.1:8765/'+route,headers={'Authorization':'Bearer '+key})
  with opener.open(req,timeout=5) as r:
   if r.status!=200: raise ValueError()
 result['owner_storage']='PASS'
except Exception:
 result['owner_storage']='FAIL'
try:
 p=pathlib.Path(os.environ['GSERVER_BOT_SPOOL_DIR'])/'bot-events.sqlite3'
 if not p.is_file() or p.is_symlink(): raise ValueError()
 with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=4) as c:
  c.execute('PRAGMA query_only=ON')
  if c.execute('PRAGMA quick_check').fetchall()!=[('ok',)]: raise ValueError()
  result['spool_rows']=c.execute('SELECT count(*) FROM events').fetchone()[0]
 result['sqlite_quick_check']='PASS'
except Exception:
 result['sqlite_quick_check']='FAIL'
print(json.dumps(result))
'''


def main():
    result = {'scope': 'post_power_loss_current_read_only',
              'automatic_windows_to_wsl_start': 'NOT_VERIFIED',
              'pre_post_data_comparison': 'NOT_AVAILABLE',
              'complete_restore_acceptance': 'NOT_COMPLETE'}
    result.update(core_http='NOT_VERIFIED',container_healthy='NOT_VERIFIED',
                  owner_storage='NOT_VERIFIED',sqlite_quick_check='NOT_VERIFIED')
    try:
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with client.open('http://127.0.0.1:18765/health', timeout=4) as response:
            result['core_http'] = 'PASS' if response.status == 200 else 'FAIL'
    except (OSError, ValueError):
        result['core_http'] = 'FAIL'
    docker = docker_command()
    try:
        # Only State, never full inspect with container environment.
        state = json.loads(run(docker + ['inspect','--format','{{json .State}}','gace-gserver-gserver-1']))
        if not isinstance(state,dict):
            raise ValueError()
        result['container_healthy'] = 'PASS' if state.get('Health',{}).get('Status') == 'healthy' else 'FAIL'
        if state.get('Running') is True or result['container_healthy']=='PASS':
            value = json.loads(run(docker + ['exec','gace-gserver-gserver-1','python3','-c',CORE_CHECK]))
            if not isinstance(value,dict):
                raise ValueError()
            for key in ('owner_storage','sqlite_quick_check'):
                if value.get(key) in ('PASS','FAIL','NOT_VERIFIED'):
                    result[key]=value[key]
            if type(value.get('spool_rows')) is int and value['spool_rows']>=0:
                result['spool_rows']=value['spool_rows']
            elif result['sqlite_quick_check']=='PASS':
                result['sqlite_quick_check']='NOT_VERIFIED'
    except (AppError, OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    if all(result[key]=='PASS' for key in ('core_http','container_healthy','owner_storage','sqlite_quick_check')):
        result['current_recovery_checks']='PASS'
    else:
        result['current_recovery_checks']='NOT_VERIFIED'
        print(json.dumps(result))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    sys.exit(main())
