"""Quota plus one segregated clock sample per exchange. Never subscribe or use historical APIs."""
import datetime,json,logging.handlers,sys
class Console(logging.StreamHandler):
    def __init__(self,*args,**kwargs):super().__init__(sys.stderr)
logging.handlers.TimedRotatingFileHandler=Console
import futu
ctx=futu.OpenQuoteContext(host='127.0.0.1',port=11111)
try:
    rc,q=ctx.query_subscription(is_all_conn=True)
    if rc:raise RuntimeError("QUOTA_NOT_CONFIRMED")
    info=dict(rc=rc,used=q['total_used'],free=q['remain'],total=q['total_used']+q['remain'],own=q['own_used'])
    clock={}
    for code in ('SH.600000','SZ.000001','HK.00700'):
        rc,frame=ctx.get_market_snapshot([code])
        clock[code]=str(frame.iloc[0]['update_time']) if not rc and len(frame)==1 and frame.iloc[0]['code']==code else None
    print('AUDIT',json.dumps(dict(at=datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).isoformat(),
                                  final=info,sample_clock=clock,history_calls=0,subscription_changes=0)))
finally:
    ctx.close()
