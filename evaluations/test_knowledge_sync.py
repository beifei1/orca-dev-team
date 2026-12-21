"""Git metadata, single-flight, fail-closed and QMD verification; no real index writes."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import knowledge_sync as ks


class KnowledgeSyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        for key, value in (("user.name","Test"),("user.email","test@example.invalid"),("commit.gpgsign","false"),("core.hooksPath",os.devnull)):
            self.git("config",key,value)
        (self.repo/"README.md").write_text("# initial")
        (self.repo/"private.txt").write_text("private data")
        self.base = self.commit()
        self.ref="refs/remotes/origin/main"
        self.git("update-ref", self.ref, self.base)
        self.knowledge=self.root/"knowledge"
        self.folder=self.knowledge/"projects"/"project"
        self.folder.mkdir(parents=True)
        (self.folder/"BUSINESS.md").write_text("business")
        (self.knowledge/"README.md").write_text("shared")
        self.config=self.root/"config"/"index.yml"
        self.config.parent.mkdir()
        self.config.write_text("fixture config")
        self.db=self.root/"cache"/"qmd"/"index.sqlite"
        self.db.parent.mkdir(parents=True)
        self.state=self.root/"state"
        self.registry=self.root/"projects.json"
        rid="1a46a28c-6933-4d2c-9c3c-4c997aaaf939"
        self.registry.write_text(json.dumps({"version":1,"projects":{"project":{"title":"Project","qmd_collection":"project",
            "repositories":{rid:{"name":"repo","path":str(self.repo)}}}}}))
        self.policy=self.root/"policy.json"
        self.policy.write_text(json.dumps({"version":2,"qmd":{"executable":"/fake/qmd","version":"2.9.0"},
            "knowledge":{"root":str(self.knowledge),"config":str(self.config),"database":str(self.db),
            "config_sha256":hashlib.sha256(self.config.read_bytes()).hexdigest(),"shared_collection":"knowledge-shared"},
            "projects":[{"id":"project","context":"Project","sources":[{"repo_id":rid,"ref":self.ref,"baseline":self.base,"documents":["README.md"]}]}]}))
        self.fail=False
        self.calls=[]
        self.original=ks.run_command
        self.patcher=patch.object(ks,"run_command",self.fake_command)
        self.patcher.start(); self.addCleanup(self.patcher.stop)

    def git(self,*args):
        return subprocess.run(["git","-C",str(self.repo),*args],capture_output=True,text=True,check=True).stdout.strip()

    def commit(self):
        self.git("add","-A"); self.git("commit","-qm","fixture")
        return self.git("rev-parse","HEAD")

    def advance(self,text):
        (self.repo/"README.md").write_text(text)
        sha=self.commit();self.git("update-ref",self.ref,sha);return sha

    def fake_command(self,args,cwd,env,timeout,label,allowed=(0,)):
        if args[0]!="/fake/qmd":
            return self.original(args,cwd,env,timeout,label,allowed)
        self.calls.append(args[-1])
        self.assertEqual(args[1:3],["--index","index"])
        self.assertEqual(env["INDEX_PATH"],str(self.db))
        if args[-1]=="--version":
            return subprocess.CompletedProcess(args,0,stdout=b"qmd 2.9.0")
        if args[-1]=="embed":
            if self.fail:
                raise ks.MaintenanceError("embed failed")
            with sqlite3.connect(self.db) as db:
                db.execute("CREATE TABLE IF NOT EXISTS documents (path, collection, hash, active)")
                db.execute("CREATE TABLE IF NOT EXISTS content_vectors (hash, seq, total_chunks)")
                db.execute("DELETE FROM documents");db.execute("DELETE FROM content_vectors")
                for collection,folder in (("project",self.folder),("knowledge-shared",self.knowledge)):
                    for p in folder.glob("*.md"):
                        digest=hashlib.sha256(p.read_bytes()).hexdigest()
                        db.execute("INSERT INTO documents VALUES (?,?,?,1)",(p.name,collection,digest))
                        db.execute("INSERT INTO content_vectors VALUES (?,0,1)",(digest,))
        return subprocess.CompletedProcess(args,0,stdout=b"")

    def invoke(self,*args,exit=0):
        import contextlib,io
        o,e=io.StringIO(),io.StringIO()
        argv=["knowledge_sync.py",*args,"--policy",str(self.policy),"--registry",str(self.registry),"--state",str(self.state)]
        with patch.object(sys,"argv",argv), contextlib.redirect_stdout(o),contextlib.redirect_stderr(e):
            result=ks.main()
        self.assertEqual(result,exit,e.getvalue())
        return json.loads(o.getvalue() if exit==0 else e.getvalue())

    def begin(self):
        return self.invoke("begin","--project","project")

    def complete(self,run,decision="no_change",exit=0):
        return self.invoke("complete","--run-id",run,"--decision",decision,"--summary","reviewed pinned README",exit=exit)

    def state_data(self):
        return json.loads((self.state/"state.json").read_text())

    def test_bootstrap_stable_only_and_idempotence(self):
        plan=self.begin()
        self.assertTrue(plan["first_review"])
        self.assertEqual(plan["changes"][0]["to"],self.base)
        self.assertEqual(set(plan["changes"][0]["objects"]),{"README.md"})
        self.assertNotIn("private data",json.dumps(plan))
        self.assertEqual(self.begin()["status"],"busy")
        self.assertTrue(self.complete(plan["run_id"])["checkpoint_advanced"])
        self.assertEqual(self.begin()["status"],"unchanged")
        self.assertEqual(self.invoke("refresh-index")["status"],"unchanged")
        self.assertEqual(self.calls,["--version","update","embed"])
        (self.repo/"README.md").write_text("dirty")
        self.commit()  # only working branch advanced
        self.assertEqual(self.begin()["status"],"unchanged")

    def test_failed_embed_retains_pending_and_retries(self):
        plan=self.begin();self.fail=True
        self.assertIn("embed failed",self.complete(plan["run_id"],exit=1)["error"])
        self.assertFalse(self.state_data()["projects"])
        self.assertEqual(self.state_data()["pending"]["run_id"],plan["run_id"])
        self.fail=False
        self.complete(plan["run_id"])
        self.assertIsNone(self.state_data()["pending"])

    def test_drift_blocks_and_abort_keeps_checkpoint(self):
        r=self.begin();self.complete(r["run_id"])
        sha=self.advance("second");p=self.begin();self.advance("third")
        self.assertIn("snapshot changed",self.complete(p["run_id"],exit=1)["error"])
        self.assertEqual(self.state_data()["projects"]["project"]["sources"]["repo"]["commit"],self.base)
        self.invoke("abort","--run-id",p["run_id"],"--reason","verified old run stopped")
        self.assertEqual(self.begin()["changes"][0]["from"],self.base)
        self.assertNotEqual(sha,self.state_data()["pending"]["snapshot"]["sources"]["repo"]["commit"])

    def test_decision_and_deletion_gate(self):
        r=self.begin()
        (self.folder/"BUSINESS.md").write_text("updated")
        self.assertIn("Decision does not match",self.complete(r["run_id"],exit=1)["error"])
        self.complete(r["run_id"],"updated")
        r=self.invoke("begin","--project","project","--audit")
        (self.folder/"BUSINESS.md").unlink()
        self.assertIn("deletion blocked",self.complete(r["run_id"],"updated",exit=1)["error"])

    def test_rewind_and_config_change_block(self):
        old=self.begin();self.complete(old["run_id"])
        new=self.advance("second");r=self.begin();self.complete(r["run_id"])
        self.git("update-ref",self.ref,self.base)
        self.assertIn("did not advance",self.invoke("begin","--project","project",exit=1)["error"])
        self.git("update-ref",self.ref,new)
        self.config.write_text("changed")
        self.assertIn("config changed",self.invoke("list",exit=1)["error"])

    def test_shared_changes_are_reindexed_without_git_checkpoint(self):
        r=self.begin();self.complete(r["run_id"])
        before=self.state_data()["projects"]
        (self.knowledge/"README.md").write_text("updated shared")
        self.assertEqual(self.invoke("refresh-index")["status"],"refreshed")
        self.assertEqual(self.state_data()["projects"],before)

if __name__=="__main__":
    unittest.main()
