"""Measure the failure-injection site from the frozen test without changing its input."""
import sys, inspect
from unittest.mock import patch
import caller_test as test
from caller_candidate import build
source=build()[0].splitlines()
events=[]
def observe(frame,event,arg):
    if event=='line' and frame.f_code.co_filename=='<isolated-v14-caller>':
        n=frame.f_lineno
        text=source[n-1].strip()
        if any(key in text for key in ('validate_scheduler_lane(', 'freeze = issue(', 'freeze = {"status": "EXPIRED"', 'except SchedulerLaneExpired:')):
            events.append((n,text))
    return observe
previous=sys.gettrace()
try:
    sys.settrace(observe)
    with patch.object(test.chain.signer,'issue',side_effect=AssertionError('must not issue')) as issue:
        test.chain.run('expire_after_dispatch',job=test.candidate(),audit=test)
        assert issue.call_count==0
finally:
    sys.settrace(previous)
print(events)
assert len([x for x in events if 'validate_scheduler_lane(' in x[1]])==3
assert any('freeze = {"status": "EXPIRED"' in x[1] for x in events)
print('post-dispatch validation reached, signer calls 0, status EXPIRED')
