const fs=require('node:fs'),assert=require('node:assert/strict')
const src=fs.readFileSync(process.argv[2],'utf8')
const piece=src.slice(src.indexOf('  const base=\'/api/v4/research/workbench/days/'),src.indexOf('  async function openStock(row)'))
const model=new Function(piece+'\nreturn model')()
const [old,native]=JSON.parse(fs.readFileSync(0,'utf8'))
assert.equal(model(old,'20261217','20261216').rows.length,19)
const run=d=>model(d,'20261218','20261217')
const got=run(native)
assert.equal(got.rows.length,50)
assert.deepEqual(got.rows.filter(v=>v.red).map(v=>v.symbol),['300767.SZ'])
for(const change of [p=>p.complete=false,p=>p.rows.pop(),p=>p.rows[0].market='HK',p=>p.rows[0].orders_sent=true,p=>p.rows[0].signal_date='20261216',p=>p.source_binding.manifest_sha256='broken',p=>p.rows.at(-1).v5_red_status='CLEAR',p=>p.rows[0].symbol=p.rows[1].symbol]){
 const copy=structuredClone(native);change(copy.pools[0]);assert.throws(()=>run(copy))
}
console.log('live precompute=19 native=50 red=1. Eight negative checks passed.')
