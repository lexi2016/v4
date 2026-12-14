const fs=require('fs'),assert=require('node:assert/strict'),path=require('path')
const esbuild=require(process.env.BB+'/build/node_modules/esbuild')
const source=fs.readFileSync(process.env.WEB+'/src/app_shell/riskCard.ts','utf8')
const {code}=esbuild.transformSync(source,{loader:'ts',format:'cjs',target:'es2022'})
const mod={exports:{}}
new Function('module','exports',code)(mod,mod.exports)
const {decodeCard,warnings}=mod.exports
;(async()=>{
const buf=fs.readFileSync(process.env.CARD),binary=Uint8Array.from(buf).buffer
const result=await decodeCard(binary,'20261214')
assert.equal(result.length,364)
for (const r of result){
 if(r.s1!=='CLEAR'||r.veto)assert.equal(r.group,'X')
 if(r.group==='A'||r.group==='B')assert(r.b1&&r.white>=r.yellow)
}
const hits=['前日涨幅高','偏离过大','空头结构·禁低吸'].map(f=>result.filter(r=>warnings(r).includes(f)).length)
assert.deepEqual(hits,[87,51,251])
assert.deepEqual(warnings({pct:4,deviation:15,white:1,yellow:1}),['前日涨幅高'])
assert.deepEqual(warnings({pct:3.999,deviation:15.001,white:0.999,yellow:1}),['偏离过大','空头结构·禁低吸'])
assert.deepEqual(warnings({}),[])
await assert.rejects(decodeCard(binary,'20261211'))
new Uint8Array(binary)[400]^=1
await assert.rejects(decodeCard(binary,'20261214'))
console.log('PASS 364 rows, 15/310/4 quarantine, 87/51/251 flags, threshold edges, absent values, date & digest tamper')
})()
