import copy
import unittest
from radar_lab import GROUPS,BARS,STEP,initial_state,apply_report,iso,validate_report,evaluate_event,mature_events,performance

BASE=1_800_000_000_000//STEP*STEP

def fixture(slot, grade='B', quality=True, include=True, bad_close=False):
    row={'instId':'TEST-USDT-SWAP','last':'100','ticker_utc':iso(slot+180000),'detail_errors':{},
         'volume24':{'quote_usdt':20_000_000,'start_utc':iso(slot-86400000),'end_utc':iso(slot),'bar':'15m'},
         'liquidity_quality':{'rule':'strict-v3.3-liquidity','tier':'10m_plus','liquidity_pass':quality},
         'multi_timeframe':{b:{'count':249,'confirmed_close_utc':iso(slot-STEP if bad_close and b=='15m' else slot),
              'close':100,'structure':'test_fixture','trend':'bullish'} for b in BARS},
         'groups':{g:{'grade':grade if g=='short_up' else 'C','base_grade':'A','reasons':[]} for g in GROUPS}}
    groups={g:{x:0 for x in 'ABC'} for g in GROUPS}
    if include:
        for g in GROUPS:groups[g][row['groups'][g]['grade']]=1
    return {'engine':'V3.3','rule':'strict-v3.3-liquidity','config':{'mode':'multi','request_id':'lab-auto-1','min_quote_volume':1000000,'volume_bar':'15m','symbols':[]},'snapshot_utc':iso(slot+180000),'finished_utc':iso(slot+300000),'records':[row] if include else [],'groups':groups,'volume_eligible':int(include),'target_count':1,'crypto_count':1,'four_period_complete':int(include),'unknown_category':0,'detail_missing':0,'volume_missing':0 if include else 1}

def scan(state,slot,grade='B',**kw):
    return apply_report(state,fixture(slot,grade,**kw),'1','lab-auto-1')

class LabTests(unittest.TestCase):
    def test_baseline_then_new_then_continuous_then_clear(self):
        s=initial_state();self.assertEqual(scan(s,BASE,'B')['new_count'],0)
        self.assertEqual(scan(s,BASE+STEP,'A')['new_count'],1)
        self.assertEqual(scan(s,BASE+STEP*2,'A')['new_count'],0)
        self.assertTrue(scan(s,BASE+STEP*2,'B')['duplicate_or_stale'])
        self.assertEqual(scan(s,BASE+STEP*3,'B')['new_count'],0)
        self.assertEqual(scan(s,BASE+STEP*4,'A')['new_count'],1)
        self.assertTrue(s['events'][1]['overlap'])
    def test_initial_A_not_new_and_missing_does_not_clear(self):
        s=initial_state();self.assertEqual(scan(s,BASE,'A')['new_count'],0)
        scan(s,BASE+STEP,include=False)
        self.assertEqual(scan(s,BASE+2*STEP,'A')['new_count'],0)
    def test_missed_slot_never_replayed(self):
        s=initial_state();scan(s,BASE,'B')
        out=scan(s,BASE+2*STEP,'A')
        self.assertEqual(out['new_count'],0);self.assertEqual(out['missing_slots_since_prior'],1)
    def test_base_a_is_not_final_a(self):
        s=initial_state();scan(s,BASE,'B')
        self.assertEqual(scan(s,BASE+STEP,'B')['new_count'],0)
    def test_fail_closed_on_stale_or_quality_or_summary(self):
        for r in [fixture(BASE,'A',quality=False),fixture(BASE,'A',bad_close=True)]:
            with self.assertRaises(ValueError):validate_report(r,'lab-auto-1')
        r=fixture(BASE,'A');r['groups']['short_up']['A']=0
        with self.assertRaises(ValueError):validate_report(r,'lab-auto-1')
    def test_future_exact_interval_and_overlap(self):
        s=initial_state();scan(s,BASE,'B');scan(s,BASE+STEP,'A')
        e=s['events'][0];from radar_lab import millis
        start=millis(e['reference_open_utc']);end=millis(e['due_close_utc'])
        self.assertGreater(start,millis(e['observed_complete_utc']))
        rows=[[str(start+i*STEP),'100','103','98','101','0','0','0','1'] for i in range((end-start)//STEP)]
        with self.assertRaises(ValueError):evaluate_event(e,rows[:-1])
        result=evaluate_event(e,rows);self.assertEqual(result['direction_hit'],'positive')
        self.assertEqual(mature_events(s,end+120000,lambda *args:rows),1)
        self.assertEqual(performance(s)['short_up']['evaluated_nonoverlap'],1)
        self.assertTrue(performance(s)['short_up']['insufficient_sample'])
    def test_missing_forward_not_counted_as_failure(self):
        s=initial_state();scan(s,BASE,'B');scan(s,BASE+STEP,'A')
        from radar_lab import millis
        e=s['events'][0];end=millis(e['due_close_utc'])
        mature_events(s,end+120000,lambda *args:[])
        self.assertEqual(e['status'],'missing_retry')
        self.assertEqual(performance(s)['short_up']['evaluated_nonoverlap'],0)

if __name__=='__main__':unittest.main()
