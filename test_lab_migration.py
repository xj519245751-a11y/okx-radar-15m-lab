import copy,unittest,datetime as dt
from test_radar_lab import fixture,BASE
from radar_lab import initial_state,apply_report,iso,STEP
from lab_digest import build_digest
from lab_weekly import prepare,check
import okx_radar_engine as e
class MigrationTests(unittest.TestCase):
    def make(self,grade="B"):
        r=fixture(BASE,grade);s=initial_state();apply_report(s,r,"1","lab-auto-1")
        return r,s
    def test_b_without_a(self):
        r,s=self.make()
        d=build_digest(r,s,"1","sha","push")
        g=d["groups"]["short_up"]
        self.assertEqual(g["verified_B_count"],1)
        self.assertEqual(g["B"][0]["grade"],"B")
        self.assertEqual(g["verified_A_count"],0)
        self.assertEqual(g["B_shortlist"],["TEST-USDT-SWAP"])
    def test_missing_b_excluded(self):
        r=fixture(BASE,"B",quality=False);s=initial_state();apply_report(s,r,"1","lab-auto-1")
        d=build_digest(r,s,"1","sha","push")
        self.assertEqual(d["groups"]["short_up"]["B_count"],1)
        self.assertEqual(d["groups"]["short_up"]["verified_B_count"],0)
    def test_stale_digest_not_replayed(self):
        r,s=self.make()
        with self.assertRaises(ValueError):build_digest(r,s,"2","sha","push")
    def test_weekly_blocks_incomplete(self):
        p={"schema":e.EVO_SCHEMA,"revision":0,"groups":{},"last_epoch_end":None};cfg=prepare("1")
        d={"engine":"V3.5-evolution","config":cfg,"before_policy":p,"required_cohort":sorted(e.EVO_COHORT),
            "quote_status":"UNVERIFIED","full_live_v33_validation":False,"successful_symbols":11,
            "failed_symbols":1,"complete":False}
        self.assertEqual(check({"evolution":d},p,cfg)[0],p)
        d["before_policy"]={**p,"revision":1}
        with self.assertRaises(ValueError):check({"evolution":d},p,cfg)
    def test_weekly_checkpoint_no_promotion(self):
        p={"schema":e.EVO_SCHEMA,"revision":0,"groups":{},"last_epoch_end":None};cfg=prepare("1")
        d={"engine":"V3.5-evolution","config":cfg,"before_policy":p,"required_cohort":sorted(e.EVO_COHORT),
            "quote_status":"UNVERIFIED","full_live_v33_validation":False,"successful_symbols":12,
            "failed_symbols":0,"complete":True,"fresh_epoch":True,"window_start_utc":iso(BASE),
            "validation1_start_utc":iso(BASE+32*86400000),"validation2_start_utc":iso(BASE+46*86400000),
            "epoch_end_utc":iso(BASE+60*86400000),"groups":{g:{"champion_filters":[],"promote":False} for g in e.BT_GROUPS},
            "promotion":False,"checkpoint_changed":True}
        d["next_policy"]={**p,"last_epoch_end":d["epoch_end_utc"]}
        self.assertEqual(check({"evolution":d,"missing_history_windows":0},p,cfg)[0],d["next_policy"])
        d["next_policy"]["groups"]={"long_up":["atr_1"]}
        with self.assertRaises(ValueError):check({"evolution":d,"missing_history_windows":0},p,cfg)
if __name__=="__main__":unittest.main()
