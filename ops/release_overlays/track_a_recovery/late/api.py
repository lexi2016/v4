import http.client,json,hashlib,datetime
c=http.client.HTTPConnection('127.0.0.1',18874,timeout=10)
def get(s):
 c.request('GET','/api/v4/'+s)
 r=c.getresponse()
 b=r.read(8*1024**2)
 print(s.split('?')[0],r.status,len(b),hashlib.sha256(b).hexdigest()[:12])
 if r.status!=200:print(b[:145]);return {}
 return json.loads(b)
print(datetime.datetime.now().astimezone().isoformat())
stocks=set();articles=set()
for k in ('0830','0900'):
 a=get('research/hourly?archive_date=20261215&slot='+k)
 print(k,{key:a.get(key) for key in ('status','count','execution_mode','source_publication_id')})
 stocks.update(v['stock_code'] for v in a.get('items',[]) if v.get('stock_code'))
 articles.update(v['article_id'] for v in a.get('items',[]) if v.get('article_id'))
print('article_ids',len(articles),'stocks',len(stocks))
a=get('research/articles?archive_date=20261215')
print({k:len(v) if isinstance(v,(dict,list)) else str(v)[:72] for k,v in a.items() if k in ('status','archive_date','items','source_status','count','total_count','publication_id','source_publications')})
a=get('preselection-pools?date=20261215&limit=200&offset=0')
print([(k,str(v)[:64]) for k,v in a.items() if k in ('trade_date','status','publication_id','counts','a_count','hk_count','a_total','hk_total')])
