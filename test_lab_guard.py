"""Synthetic guard tests; not actual market or scheduler evidence."""
import contextlib
import io
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
import unittest
from lab_guard import assess, main, PATH, BACKUP_CRON
from radar_lab import initial_state, apply_report, iso
from lab_digest import build_digest
from test_radar_lab import fixture, BASE

SHA="a"*40
NOW=BASE+12*60_000
def valid():
    r=fixture(BASE,"B")
    s=initial_state();apply_report(s,r,"1","lab-auto-1")
    d=build_digest(r,s,"1",SHA,"schedule")
    run={"id":1,"head_sha":SHA,"head_branch":"main","path":PATH,
         "status":"completed","conclusion":"success","event":"schedule",
         "updated_at":iso(BASE+6*60000)}
    return d,s,run

class GuardTests(unittest.TestCase):
    def assert_recovery(self,d,s,run,reason,now=NOW):
        result=assess(d,s,now,lambda rid:run)
        self.assertEqual(result["decision"],"run_recovery")
        self.assertEqual(result["reason"],reason)
    def test_skip_only_verified_fresh_scheduled(self):
        d,s,r=valid()
        result=assess(d,s,NOW,lambda rid:r)
        self.assertEqual(result["decision"],"skip_fresh")
        self.assertEqual(result["source_run"],"1")
    def test_push_cannot_suppress_recovery(self):
        d,s,r=valid();d["event"]="push"
        self.assert_recovery(d,s,r,"prior_digest_not_scheduled")
    def test_stale_cannot_suppress_recovery(self):
        d,s,r=valid()
        self.assert_recovery(d,s,r,"stale_digest",BASE+29*60000)
    def test_future_cannot_suppress_recovery(self):
        d,s,r=valid()
        self.assert_recovery(d,s,r,"invalid_or_future_timestamps",BASE+4*60000)
    def test_wrong_state_cannot_suppress_recovery(self):
        d,s,r=valid();s["last_run"]="999"
        self.assert_recovery(d,s,r,"state_mismatch")
    def test_incomplete_coverage_cannot_suppress_recovery(self):
        d,s,r=valid();d["coverage"]["four_period_complete"]=0
        self.assert_recovery(d,s,r,"coverage_below_backup_gate")
    def test_summary_mismatch_cannot_suppress_recovery(self):
        d,s,r=valid();d["groups"]["short_up"]["B_count"]=0
        self.assert_recovery(d,s,r,"summary_count_mismatch")
    def test_shortlist_mismatch_cannot_suppress_recovery(self):
        d,s,r=valid();d["groups"]["short_up"]["B_shortlist"]=[]
        self.assert_recovery(d,s,r,"verified_candidate_mismatch")
    def test_failed_or_wrong_source_cannot_suppress_recovery(self):
        d,s,r=valid()
        for key,val in (("conclusion","failure"),("status","in_progress"),("event","push"),
                        ("head_sha","b"*40),("head_branch","wrong"),("path","other.yml")):
            with self.subTest(key=key):
                self.assert_recovery(d,s,{**r,key:val},"source_run_not_verified_success")
    def test_missing_source_api_cannot_suppress_recovery(self):
        d,s,r=valid()
        def fail(_):raise OSError("network")
        self.assertEqual(assess(d,s,NOW,fail)["reason"],"source_run_lookup_failed")

    def test_cli_backup_skip_and_push_scan_outputs(self):
        d,s,r=valid()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/"latest-digest.json").write_text(json.dumps(d))
            (root/"state.json").write_text(json.dumps(s))
            event_path=root/"event.json";event_path.write_text(json.dumps({"schedule":BACKUP_CRON}))
            output=root/"github_output"
            with patch.dict(os.environ,{"GITHUB_EVENT_NAME":"schedule","GITHUB_EVENT_PATH":str(event_path),
                                        "GITHUB_RUN_ID":"42","GITHUB_OUTPUT":str(output)}), \
                 patch("sys.argv",["lab_guard.py","--source",tmp,"--now-ms",str(NOW)]), \
                 patch("lab_guard.source_run",return_value=r), contextlib.redirect_stdout(io.StringIO()):
                main()
            self.assertEqual(output.read_text(),"run_scan=false\n")
            output.unlink()
            with patch.dict(os.environ,{"GITHUB_EVENT_NAME":"push","GITHUB_EVENT_PATH":str(event_path),
                                        "GITHUB_RUN_ID":"43","GITHUB_OUTPUT":str(output)}), \
                 patch("sys.argv",["lab_guard.py","--source",tmp,"--now-ms",str(NOW)]), \
                 patch("lab_guard.source_run",return_value=r), contextlib.redirect_stdout(io.StringIO()):
                main()
            self.assertEqual(output.read_text(),"run_scan=true\n")

if __name__=="__main__":
    unittest.main()
