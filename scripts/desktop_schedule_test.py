"""Synthetic scheduling fixtures only: no task registration, live UI or network."""
import asyncio
import copy
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location('desktop_schedule', Path(__file__).with_name('desktop-schedule-worker.py'))
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
START = datetime(2030, 1, 1, 10, tzinfo=timezone.utc)


def fixture():
    return {'schema':1, 'job_id':'fixture-plan', 'channel_url':'https://discord.com/channels/@me/123456789012345678',
            'composer_label':'Message @Fixture', 'expected_sender':'owner.test', 'content':'Synthetic check-in',
            'due_times':[(START + timedelta(hours=i)).isoformat() for i in range(6)]}


class FakeMCP:
    def __init__(self, path):
        self.path, self.calls, self.overrides = path, [], {}

    async def __call__(self, name, args):
        state=json.loads((self.path.parent/'state.json').read_text('utf-8'))
        assert state['status']=='pending', 'reservation must precede every tool call'
        self.calls.append((name,copy.deepcopy(args)))
        if name in self.overrides:
            value=self.overrides[name]
            if isinstance(value,BaseException): raise value
            return copy.deepcopy(value)
        if name=='personal_identity': return {'sender':{'username':'owner.test'}}
        if name=='inspect_conversation': return {'sender':{'username':'owner.test'},'channel_url':fixture()['channel_url'], 'composer_label':'Message @Fixture','draft_present':False}
        if name in ('send_personal_message','verify_personal_delivery'):
            return {'status':worker.OBSERVED,'message_id':str(123456789012345678+len(self.calls))}
        raise AssertionError('unexpected tool')

    def count(self, name): return sum(n==name for n,_ in self.calls)


class PlanTests(unittest.TestCase):
    def test_exact_six_hourly_aware_slots(self):
        self.assertEqual(len(worker.validate_job(fixture())),6)
        for mutate in [lambda j:j['due_times'].pop(), lambda j:j['due_times'].append(j['due_times'][-1]),
                       lambda j:j['due_times'].__setitem__(1,(START+timedelta(minutes=30)).isoformat()),
                       lambda j:j['due_times'].__setitem__(0,'2030-01-01T10:00:00')]:
            job=fixture();mutate(job)
            with self.assertRaises((ValueError,TypeError)):worker.validate_job(job)

    def test_validation_preserves_unicode_and_refuses_unsafe_content(self):
        job=fixture();job['content']='ě🙂'*20
        worker.validate_job(job)
        for content in ['','🙂'*901,'@everyone hi','<@123456789012345678>','x\ry']:
            job=fixture();job['content']=content
            with self.assertRaises(ValueError):worker.validate_job(job)

    def test_route_schema_and_job_id_are_bounded(self):
        for key,value in [('schema',True),('job_id','../bad'),('channel_url','https://evil.test/channels/@me/123456789012345678'),('expected_sender','invalid sender')]:
            job=fixture();job[key]=value
            with self.assertRaises(ValueError):worker.validate_job(job)

    def test_fingerprint_binds_content_and_schedule(self):
        original=fixture();changed=fixture();changed['content']='different'
        self.assertNotEqual(worker.fingerprint(original),worker.fingerprint(changed))
        self.assertEqual(worker.fingerprint(original),worker.fingerprint(copy.deepcopy(original)))


class ExecutionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(dir=os.environ.get('PI_SCRATCH_DIR'))
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'job.json'
        self.path.write_text(json.dumps(fixture()),'utf-8')
        self.mcp=FakeMCP(self.path)

    async def run_at(self, now): return await worker.execute_job(self.path,now,self.mcp)

    def state(self): return json.loads((self.path.parent/'state.json').read_text('utf-8'))

    async def test_early_run_makes_no_calls_or_state(self):
        self.assertEqual((await self.run_at(START-timedelta(seconds=1)))['status'],'not_due')
        self.assertEqual(self.mcp.calls,[])
        self.assertFalse((self.path.parent/'state.json').exists())

    async def test_six_slots_send_once_with_distinct_stable_ids(self):
        for i in range(6):
            now=START+timedelta(hours=i)
            self.assertEqual((await self.run_at(now))['status'],worker.OBSERVED)
            self.assertIn((await self.run_at(now))['status'],('already_done','completed'))
        sent=[args for name,args in self.mcp.calls if name=='send_personal_message']
        self.assertEqual(len(sent),6)
        self.assertEqual([x['request_id'] for x in sent],[f'scheduled-fixture-plan-{i}' for i in range(1,7)])
        self.assertTrue(all(x['content']==fixture()['content'] for x in sent))
        self.assertEqual((await self.run_at(START+timedelta(days=1)))['status'],'completed')
        self.assertNotIn(fixture()['content'],json.dumps(self.state()))

    async def test_missing_prior_slot_never_catches_up(self):
        result=await self.run_at(START+timedelta(hours=1))
        self.assertEqual(result['status'],'blocked')
        self.assertEqual(self.state()['reason'],'missed_prior_slot')
        self.assertEqual(self.mcp.calls,[])

    async def test_late_slot_never_sends(self):
        self.assertEqual((await self.run_at(START+timedelta(minutes=6)))['status'],'blocked')
        self.assertEqual(self.mcp.calls,[])

    async def test_sender_mismatch_blocks_before_send(self):
        self.mcp.overrides['personal_identity']={'sender':{'username':'other.user'}}
        self.assertEqual((await self.run_at(START))['status'],'blocked')
        self.assertEqual(self.mcp.count('send_personal_message'),0)

    async def test_composer_mismatch_blocks_before_send(self):
        self.mcp.overrides['inspect_conversation']={'sender':{'username':'owner.test'},'channel_url':fixture()['channel_url'],'composer_label':'Message @Other','draft_present':False}
        self.assertEqual((await self.run_at(START))['status'],'blocked')
        self.assertEqual(self.mcp.count('send_personal_message'),0)

    async def test_existing_draft_blocks_remaining_job(self):
        self.mcp.overrides['inspect_conversation']={'sender':{'username':'owner.test'},'channel_url':fixture()['channel_url'],'composer_label':'Message @Fixture','draft_present':True}
        self.assertEqual((await self.run_at(START))['status'],'blocked')
        count=len(self.mcp.calls)
        self.assertEqual((await self.run_at(START+timedelta(hours=1)))['status'],'blocked')
        self.assertEqual(len(self.mcp.calls),count)
        self.assertEqual(self.mcp.count('send_personal_message'),0)

    async def test_unknown_delivery_gets_one_verification_never_resend(self):
        self.mcp.overrides.update(send_personal_message={'status':'delivery_unknown'},verify_personal_delivery={'status':'delivery_unknown'})
        self.assertEqual((await self.run_at(START))['status'],'blocked')
        self.assertEqual(self.mcp.count('send_personal_message'),1)
        self.assertEqual(self.mcp.count('verify_personal_delivery'),1)
        await self.run_at(START+timedelta(hours=1))
        self.assertEqual(self.mcp.count('send_personal_message'),1)

    async def test_read_only_verification_can_reconcile(self):
        self.mcp.overrides['send_personal_message']={'status':'delivery_unknown'}
        self.assertEqual((await self.run_at(START))['status'],worker.OBSERVED)
        self.assertEqual(self.mcp.count('send_personal_message'),1)
        self.assertEqual(self.mcp.count('verify_personal_delivery'),1)
        sent=next(a for n,a in self.mcp.calls if n=='send_personal_message')
        verified=next(a for n,a in self.mcp.calls if n=='verify_personal_delivery')
        sent.pop('submit_method')
        self.assertEqual(sent,verified)

    async def test_crash_leaves_pending_and_blocks_future_send(self):
        class Interrupted(BaseException): pass
        self.mcp.overrides['personal_identity']=Interrupted()
        with self.assertRaises(Interrupted):await self.run_at(START)
        self.assertEqual(self.state()['status'],'pending')
        calls=len(self.mcp.calls)
        self.assertEqual((await self.run_at(START))['status'],'blocked')
        self.assertEqual(len(self.mcp.calls),calls)

    async def test_changed_plan_is_rejected(self):
        await self.run_at(START)
        job=fixture();job['content']='changed'
        self.path.write_text(json.dumps(job),'utf-8')
        with self.assertRaisesRegex(ValueError,'state_or_plan_changed'):
            await self.run_at(START+timedelta(hours=1))
        self.assertEqual(self.mcp.count('send_personal_message'),1)

    async def test_tool_error_does_not_leak_private_text(self):
        self.mcp.overrides['send_personal_message']=RuntimeError('sensitive fixture error')
        result=await self.run_at(START)
        self.assertEqual(result['status'],'blocked')
        self.assertNotIn('sensitive fixture error',json.dumps(result))
        self.assertNotIn('sensitive fixture error',json.dumps(self.state()))

    @unittest.skipUnless(sys.platform=='win32','Windows job lock')
    async def test_job_lock_refuses_overlap(self):
        with worker.job_lock(self.path.parent):
            with self.assertRaises(OSError):
                with worker.job_lock(self.path.parent):pass


    async def test_inconsistent_completed_state_is_rejected(self):
        state={'schema':1,'job_fingerprint':worker.fingerprint(fixture()),'status':'completed','slots':{}}
        worker.atomic_save(self.path.parent/'state.json',state)
        with self.assertRaisesRegex(ValueError,'inconsistent_completed_state'):
            await self.run_at(START)
        self.assertEqual(self.mcp.calls,[])

    async def test_validate_cli_never_sends_or_writes_state(self):
        import subprocess
        result=subprocess.run([sys.executable,'-B',str(Path(spec.origin)),'--job',str(self.path),'--validate'],capture_output=True,text=True,timeout=15)
        self.assertEqual(result.returncode,0,result.stderr)
        summary=json.loads(result.stdout)
        self.assertEqual(summary['messages_sent'],0)
        self.assertEqual(summary['slots'],6)
        self.assertNotIn(fixture()['content'],result.stdout)
        self.assertFalse((self.path.parent/'state.json').exists())


if __name__=='__main__':unittest.main()
