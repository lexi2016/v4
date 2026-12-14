"""Only request missing projections, in bounded issuer batches."""
from datetime import timedelta
import re
import time
from .notices import request, require, reason, EM, cn_group, smoke


def chunks(codes, step):
    for i in range(0,len(codes),step):
        yield codes[i:i+step]


def boards(stocks):
    for group in chunks([c for c,s in stocks.items() if not s.get('board')], 40):
        try:
            r = request('https://datacenter-web.eastmoney.com/api/data/v1/get',params={
                'reportName':'RPT_F10_BASIC_ORGINFO','columns':'SECURITY_CODE,SECURITY_NAME_ABBR,EM2016',
                'filter':'(SECURITY_CODE in ("'+'","'.join(group)+'"))','pageSize':50},timeout=5).json()['result']
            for x in r['data']:
                c=x['SECURITY_CODE']
                require(c in group,'BOARD_ISSUER')
                stocks[c].update(board=x['EM2016'],board_source='EM_F10')
        except Exception as e:
            for c in group:
                stocks[c]['board_gap']=reason(e)


def em_group(group,day):
    out = {c:[] for c in group}
    data = request(EM,params=dict(sr=-1,page_size=100,page_index=1,ann_type='A',
        stock_list=','.join(group),client_source='web',begin_time=str(day-timedelta(days=4)),
        end_time=str(day)),timeout=5).json()['data']
    require(len(data['list'])==data['total_hits'],'EM_PARTIAL')
    for x in data['list']:
        require(re.fullmatch('AN[0-9]+',x['art_code']) and
                str(day-timedelta(days=4))<=x['notice_date'][:10]<=str(day),'EM_DATE')
        for row in x['codes']:
            if row['stock_code'] in out:
                out[row['stock_code']].append(dict(title=x['title'],notice_date=x['notice_date'][:10],
                    source_url='https://pdf.dfcfw.com/pdf/H2_'+x['art_code']+'_1.pdf'))
    return out


def supplement(stocks,day):
    boards(stocks)
    for group in chunks([c for c,x in stocks.items() if 'cninfo_gap' in x],10):
        try:
            fallback=em_group(group,day)
            for c,rows in fallback.items():
                s=stocks[c]
                s['em_announcements']=rows
                if rows and s['evidence_type']=='UNKNOWN':
                    s.update(driver_source='EM_ANN_5D',driver_fact=rows[0]['title'],
                             source_url=rows[0]['source_url'],evidence_type='CONTEXT_ONLY')
        except Exception as e:
            for c in group:
                stocks[c]['em_ann_gap']=reason(e)
    for s in stocks.values():
        if s['evidence_type']=='UNKNOWN':
            s.update(driver_source='EM_BOARD' if s.get('board') else 'UNKNOWN',driver_fact=None,
                     source_url='https://quote.eastmoney.com/center/gridlist.html#hs_a_board')


def grouped_cn(stocks,day):
    try:
        ids,control = smoke(day)
    except Exception as e:
        ids,control = {},dict(error=reason(e))
    stopped = control.get('error')
    for prefix in ('6','0','3','9','4','8'):
        for group in chunks([c for c in stocks if c.startswith(prefix)],8):
            try:
                require(not stopped,stopped)
                rows=cn_group(group,ids,day-timedelta(days=4),day)
                for c in group:
                    stocks[c].update(announcements=rows[c],cninfo_count=len(rows[c]))
                time.sleep(.22)
            except Exception as e:
                if reason(e) in ('SOURCE_HTTP_403','SOURCE_HTTP_429'):
                    stopped=reason(e)
                for c in group:
                    stocks[c]['cninfo_gap']=reason(e)
    return control
