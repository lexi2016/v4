const assert=require('node:assert/strict');
const {allowed,quality}=require('./capture.cjs');
const host='http://127.0.0.1:18874';
assert(allowed('GET',host+'/?date=20300107&view=a-top200'));
for(const suffix of ['/api/v4/preselection-pools/export','/?market=HK','/trigger','/api/v4/account','/api/v4/workbench/stage?market=HK']) assert(!allowed('GET',host+suffix));
assert(!allowed('POST',host+'/'));
assert(!allowed('GET','https://example.invalid/'));
for(const tone of [0,128,255]) assert(!quality({width:1280,height:800,data:Buffer.alloc(1280*800*4,tone)}).pass);
