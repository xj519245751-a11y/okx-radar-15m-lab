import copy
import unittest
from lab_quality import (capture, collect_events, mature, statistics_for, health, cutoff_after,
                         COHORT_SCHEMA, RESULT_SCHEMA, HOUR, DAY)
from radar_lab import GROUPS, STEP, iso

CUT=1798041600000 # aligned below to fixed Beijing review cutoff
CUT=cutoff_after(CUT)
def archive():return {"schema":COHORT_SCHEMA,"cohorts":{}}
def results():return {"schema":RESULT_SCHEMA,"events":{}}
def digest(finish=CUT-10*60000,event="schedule",run="10"):
    slot=finish//STEP*STEP
    def row(i,g,grade):
        return {"symbol":f"COIN{i}-USDT-SWAP","group":g,"grade":grade,
                "liquidity_pass":True,"four_period_warmed":True,"quote_volume_24h":2000000}
    groups={}
    for g in GROUPS:
        aa=[row(9,g,"A")] if g=="short_up" else []
        bb=[row(i,g,"B") for i in range(7)] if g=="short_up" else []
        groups[g]={"A":aa,"B":bb,"verified_A_count":len(aa),"verified_B_count":len(bb),
                   "B_shortlist":[r["symbol"] for r in bb[:3]]}
    d={"schema":"okx-public-digest-v1","engine":"V3.3","rule":"strict-v3.3-liquidity",
       "run_id":run,"event":event,"head_sha":"abc","snapshot_utc":iso(finish-60000),
       "finished_utc":iso(finish),"confirmed_close_15m_utc":iso(slot),
       "policy_revision":0,"groups":groups}
    if finish-60000<slot:d["snapshot_utc"]=iso(slot)
    return d,{"last_run":run,"last_bar":slot,"cycles":[{"slot":iso(slot)}]}

class QualityTests(unittest.TestCase):
    def test_capture_dedup_and_upgrade_before_cutoff(self):
        a=archive();d,s=digest()
        self.assertEqual(capture(a,d,s,"10"),"captured")
        self.assertEqual(capture(a,d,s,"10"),"already_captured_or_older")
        self.assertEqual(len(a["cohorts"]),1)
        self.assertEqual(len(a["cohorts"][str(CUT)]["rows"]),7)
        group=a["cohorts"][str(CUT)]["counts"]["short_up"]
        self.assertEqual(group["priority_B"],3);self.assertEqual(group["comparison_B"],3)
        new,ns=digest(CUT-2*60000,run="11")
        self.assertEqual(capture(a,new,ns,"11"),"captured")
        self.assertEqual(a["cohorts"][str(CUT)]["source_run"],"11")
    def test_no_push_or_outside_window(self):
        a=archive();d,s=digest(event="push")
        self.assertEqual(capture(a,d,s,"10"),"not_scheduled")
        d,s=digest(CUT-2*HOUR)
        self.assertEqual(capture(a,d,s,"10"),"outside_fresh_review_window")
        self.assertEqual(len(a["cohorts"]),0)
    def test_bad_shortlist_rejected(self):
        a=archive();d,s=digest()
        d["groups"]["short_up"]["B_shortlist"]=["COIN6-USDT-SWAP"]
        with self.assertRaises(ValueError):capture(a,d,s,"10")
    def test_future_and_maturity_integrity(self):
        a=archive();d,s=digest();capture(a,d,s,"10");r=results()
        collect_events(a,r,CUT-1);self.assertFalse(r["events"])
        collect_events(a,r,CUT);self.assertEqual(len(r["events"]),14)
        collect_events(a,r,CUT+1);self.assertEqual(len(r["events"]),14)
        def fetch(symbol,bar,begin,end):
            return [[str(t),"100","102","99","101","0","0","0","1"] for t in range(begin,end,STEP)]
        self.assertEqual(mature(r,CUT+HOUR,fetch)["query_groups"],0)
        work=mature(r,CUT+STEP+HOUR+120000,fetch)
        self.assertEqual(work["new_evaluated"],7)
        st,cmp,excluded=statistics_for(list(r["events"].values()))
        self.assertEqual(st["r0|short_up|1h|B_priority"]["positive"],3)
        self.assertTrue(st["r0|short_up|1h|B_priority"]["insufficient_sample"])
        self.assertEqual(cmp["r0|short_up|1h"]["status"],"insufficient_sample")
        self.assertEqual(excluded,0)
    def test_missing_is_unknown_not_negative(self):
        a=archive();d,s=digest();capture(a,d,s,"10");r=results();collect_events(a,r,CUT)
        self.assertEqual(mature(r,CUT+2*HOUR,lambda *x:[])["new_evaluated"],0)
        st,_,_=statistics_for(list(r["events"].values()))
        val=st["r0|short_up|1h|B_priority"]
        self.assertEqual(val["negative"],0);self.assertIsNone(val["direction_fraction_descriptive"])
    def test_frozen_review_not_rewritten(self):
        a=archive();d,s=digest();capture(a,d,s,"10");r=results();collect_events(a,r,CUT)
        a["cohorts"][str(CUT)]["source_run"]="changed"
        with self.assertRaises(ValueError):collect_events(a,r,CUT)
    def test_overlap_excluded_before_grade_split(self):
        a=archive();d,s=digest();capture(a,d,s,"10");r=results();collect_events(a,r,CUT)
        e=next(e for e in r["events"].values() if e["hours"]==6)
        second={**e,"event_id":"overlap","kind":"B_priority",
                "reference_open_utc":iso(CUT+HOUR),"due_close_utc":iso(CUT+7*HOUR)}
        _,_,excluded=statistics_for([e,second]);self.assertEqual(excluded,1)
    def test_health_gap_counts(self):
        a=archive();d,s=digest();capture(a,d,s,"10")
        h=health(s,a,CUT+25*60000)
        self.assertEqual(h["observed_15m_slots"],1)
        self.assertEqual(h["missing_15m_slots"],95)
        self.assertEqual(h["captured_review_slots"],1)
        self.assertEqual(h["status"],"recent_scan")
        self.assertEqual(health(s,a,CUT+4*HOUR)["status"],"stale_or_missing")
if __name__=="__main__":unittest.main()
