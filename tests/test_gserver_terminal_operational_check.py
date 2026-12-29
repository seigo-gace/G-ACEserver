"""Isolated operational-check and Owner pair lifecycle regressions."""
import contextlib
import io
import json
import subprocess
import types
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import gserver_terminal_operational_check as operational


SRC = Path(operational.__file__).read_text(encoding="utf-8")
def load(src):
 ns={"__file__":"/isolated/scripts/gserver_terminal_operational_check.py","__name__":"fixture"}
 exec(compile(src,"<exact-source>","exec"),ns);return ns
def scenario(host="active", tunnel="active", local=True, public=True, backup=True, busy=False, delay=False, lost=False, fail_tunnel=False):
 ns=load(SRC);states={ns["SERVICES"][0]:host,ns["SERVICES"][1]:tunnel};calls=[];locked=[False];tick=[0];checks=[0]
 @contextlib.contextmanager
 def exclusion():
  if busy:raise ns["PairRecoveryError"]("OWNER_WRITER_BUSY")
  locked[0]=True
  try:yield
  finally:locked[0]=False
 def verify():
  checks[0]+=1
  return backup and (not lost or checks[0]<4)
 def run(argv,timeout=30):
  assert locked[0] and argv[:2]==["systemctl","--user"]
  unit=argv[-1];assert unit in states
  if argv[2]=="is-active":
   state=states[unit]
   if state=="activating":states[unit]="active"
   return types.SimpleNamespace(stdout=state,returncode=0)
  assert argv[2]=="start";calls.append(unit)
  if fail_tunnel and unit==ns["SERVICES"][1]:return types.SimpleNamespace(stdout="",returncode=1)
  states[unit]="activating" if delay and unit==ns["SERVICES"][0] else "active"
  return types.SimpleNamespace(stdout="",returncode=0)
 def health(url,*,local=False,timeout=10):
  assert locked[0] and timeout<=10
  return {"state":"READY" if (locals_ok if local else public) else "UNAVAILABLE"}
 locals_ok=local
 ns.update(owner_writer_exclusion=exclusion,run=run,health_observation=health,time=types.SimpleNamespace(monotonic=lambda:tick[0],sleep=lambda d:tick.__setitem__(0,tick[0]+d)))
 try:r=ns["_restore_ready_pair"](verify,timeout=5)
 except ns["PairRecoveryError"] as e:r={"state":"REFUSED","failure":str(e)}
 assert not locked[0]
 return r,calls
H="gserver-terminal-host.service";T="gserver-terminal-cloudflared.service"
class PairRestorationTests(unittest.TestCase):
    def test_restore_owner_pair_and_refusal_cases(self):
        for args,wanted,calls in [
         ({}, "PAIR_LOCAL_PUBLIC_READY",[]),
         ({"tunnel":"inactive"},"PAIR_LOCAL_PUBLIC_READY",[T]),
         ({"host":"inactive","tunnel":"inactive"},"PAIR_LOCAL_PUBLIC_READY",[H,T]),
         ({"host":"inactive","tunnel":"inactive","delay":True},"PAIR_LOCAL_PUBLIC_READY",[H,T]),
         ({"host":"inactive","tunnel":"active"},"PAIR_RESTORE_UNVERIFIED",[]),
         ({"local":False},"PAIR_RESTORE_UNVERIFIED",[]),
         ({"public":False},"PAIR_RESTORE_UNVERIFIED",[]),
         ({"host":"inactive","tunnel":"inactive","fail_tunnel":True},"PAIR_RESTORE_UNVERIFIED",[H,T]),
         ({"host":"inactive","tunnel":"inactive","lost":True},"PAIR_RESTORE_UNVERIFIED",[H]),
         ({"backup":False},"REFUSED",[]),
         ({"busy":True},"REFUSED",[])
         ]:
         r,c=scenario(**args);assert r["state"]==wanted and c==calls,(args,r,c)
         if wanted=="PAIR_LOCAL_PUBLIC_READY":assert r["gateway_dispatch"] is False and r["result_publication"]=="NOT_VERIFIED"
        
    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux flock/memfd fixture")
    def test_existing_global_writer_lock_exclusion(self):
        import os, fcntl, stat
        ns=load(SRC)
        memfd=os.memfd_create("fixture-owner-writer")
        info=os.fstat(memfd);owner=12345
        class LockPath:
         def lstat(self):return types.SimpleNamespace(st_uid=owner,st_mode=stat.S_IFREG|0o600,st_dev=info.st_dev,st_ino=info.st_ino)
        opened=[]
        def open_fixture(path,flags):
         assert flags & os.O_NOFOLLOW
         fd=os.open("/proc/self/fd/"+str(memfd),os.O_RDONLY);opened.append(fd);return fd
        ns["OWNER_WRITER_LOCK"]=LockPath()
        ns["os"]=types.SimpleNamespace(geteuid=lambda:owner,open=open_fixture,fstat=os.fstat,close=os.close,O_RDONLY=os.O_RDONLY,O_NOFOLLOW=os.O_NOFOLLOW)
        for mode in (fcntl.LOCK_SH,fcntl.LOCK_EX):
         fcntl.flock(memfd,mode|fcntl.LOCK_NB)
         try:
          with ns["owner_writer_exclusion"]():raise AssertionError("busy accepted")
         except ns["PairRecoveryError"] as e:assert str(e)=="OWNER_WRITER_BUSY"
         finally:fcntl.flock(memfd,fcntl.LOCK_UN)
        with ns["owner_writer_exclusion"]():
         try:fcntl.flock(memfd,fcntl.LOCK_SH|fcntl.LOCK_NB)
         except BlockingIOError:pass
         else:raise AssertionError("owner lock not exclusive")
        fcntl.flock(memfd,fcntl.LOCK_SH|fcntl.LOCK_NB);fcntl.flock(memfd,fcntl.LOCK_UN)
        os.close(memfd)
        
def fake(ns, host="active",tunnel="active", local=200,public=200,gw="PASS",read_only=False):
 calls=[]
 def run(argv,timeout=30):
  if argv[0]=="systemctl":return types.SimpleNamespace(stdout=host if argv[-1]==ns["SERVICES"][0] else tunnel,returncode=0)
  assert argv[0]=="curl"
  islocal=argv[-1]==ns["LOCAL_HEALTH"];code=local if islocal else public
  if code is None:raise subprocess.TimeoutExpired(argv,10)
  if "\\n%{http_code}" in argv:
   if islocal:assert "--noproxy" in argv
   out=(json.dumps({"ok":True,"service":"gserver-terminal-host"}) if code==200 else "private body")+"\n"+str(code)
   return types.SimpleNamespace(stdout=out,returncode=0)
  return types.SimpleNamespace(stdout='{"ok":true,"service":"gserver-terminal-host"}',returncode=0 if code==200 else 22)
 def gateway():
  calls.append("dispatch");return gw,"fixture"
 ns["run"]=run;ns["gateway_roundtrip"]=gateway
 buf=io.StringIO()
 with contextlib.redirect_stdout(buf):
  rc=ns["main"](["--read-only"] if read_only else []) if "observe" in ns else ns["main"]()
 text=buf.getvalue();assert "private body" not in text
 return rc,json.loads(text.splitlines()[-1]),calls
class OperationalReadinessTests(unittest.TestCase):
    def test_operational_and_read_only_state_classification(self):
        new=load(SRC)
        for kwargs,rc0,classification,n in [
         ({},0,"LOCAL_AND_PUBLIC_READY",1),
         ({"read_only":True},0,"LOCAL_AND_PUBLIC_READY",0),
         ({"public":530},1,"PUBLIC_TRANSPORT_UNVERIFIED",0),
         ({"tunnel":"inactive","public":530},1,"TUNNEL_INACTIVE_OWNER_START_ELIGIBILITY_REQUIRED",0),
         ({"local":503,"public":530},1,"HOST_NOT_READY_OWNER_CHECK_REQUIRED",0),
         ({"local":None},1,"HOST_NOT_READY_OWNER_CHECK_REQUIRED",0),
         ({"gw":"SKIP"},1,"LOCAL_AND_PUBLIC_READY",1),
         ({"tunnel":"activating","public":503},1,"TUNNEL_STATE_UNVERIFIED",0),
         ({"read_only":True,"public":530},1,"PUBLIC_TRANSPORT_UNVERIFIED",0),
         ({"host":"inactive","tunnel":"inactive","public":530},1,"HOST_NOT_READY_OWNER_CHECK_REQUIRED",0),
         ]:
         rc,r,c=fake(new,**kwargs);assert (rc,r["classification"],len(c))==(rc0,classification,n),(kwargs,rc,r,c)
        

if __name__ == "__main__":
    unittest.main()
