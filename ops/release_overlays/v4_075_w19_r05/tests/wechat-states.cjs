const fs=require('node:fs'),assert=require('node:assert/strict')
const deps=process.env.BB+'/build/node_modules/'
const {parse,compileScript}=require(deps+'vue/compiler-sfc')
const {transformSync}=require(deps+'esbuild')
const {webkit}=require(process.env.PW)
const source=process.env.WEB+'/src/'
const filename='WechatMentionPool.vue'
const component=parse(fs.readFileSync(source+'components/research/'+filename,'utf8'),{filename}).descriptor
const convert=code=>transformSync(code,{loader:'ts',format:'cjs',target:'es2022'}).code
const code=convert(compileScript(component,{id:'wx',inlineTemplate:true}).content)
const words=convert(fs.readFileSync(source+'app_shell/chinese.ts','utf8'))
;(async()=>{
 const browser=await webkit.launch({headless:true}),errors=[],network=[],checked=[]
 try{
 for (const [state,phrase,original] of [['NOT_CONFIGURED','尚未配置','NOT_CONFIGURED'],['MISSING','当前版本缺少提及记录','REPORT_ONLY'],['NOT_INDEXED','没有已登记的归档','NOT_INDEXED'],['READY','当前市场或搜索条件','READY']]){
 const c=await browser.newContext({offline:true})
 const p=await c.newPage()
 p.on('request',r=>network.push(r.url()));p.on('console',m=>{if(m.type()==='error')errors.push(m.text())});p.on('pageerror',e=>errors.push(e.message))
 await p.setContent('<div id="root"></div>')
 await p.addScriptTag({path:deps+'vue/dist/vue.global.prod.js'})
 await p.evaluate(({state,code,words})=>{
  const locals={exports:{}}
  new Function('module','exports',words)(locals,locals.exports)
  const loadWechatMentions=async()=>({status:state,returned:0,total:0,items:[],provenance:[],cannot_confirm:[],summary_status:'REPORT_ONLY'})
  const comp={exports:{}}
  new Function('module','exports','require',code)(comp,comp.exports,k=>k==='vue'?Vue:k.includes('chinese')?locals.exports:{loadWechatMentions})
  Vue.createApp(comp.exports.default,{articleDate:'20261214'}).mount('#root')
 },{state,code,words})
 const body=await p.locator('body').innerText()
 assert(body.includes(phrase)&&!body.includes(original)&&!body.includes('REPORT_ONLY'))
 await p.locator('details.q-details summary').click({timeout:3000})
 assert((await p.locator('details.q-details').innerText()).includes(original))
 checked.push(state)
 await c.close()
 }
 }finally{await browser.close()}
 assert(!errors.length&&!network.length)
 console.log(JSON.stringify({mode:'compiled component, synthetic statuses',checked,errors,network}))
})().catch(e=>{console.error(e.message.slice(0,380));process.exit(1)})
