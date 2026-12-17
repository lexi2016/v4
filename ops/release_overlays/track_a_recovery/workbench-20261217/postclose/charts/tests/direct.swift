import Cocoa
import WebKit
let app = NSApplication.shared
app.setActivationPolicy(.prohibited)
let cfg = WKWebViewConfiguration()
cfg.websiteDataStore = .nonPersistent()
let dir=URL(fileURLWithPath:FileManager.default.currentDirectoryPath)
let preview=CommandLine.arguments.contains("preview")
let view=WKWebView(frame:NSRect(x:0,y:0,width:1280,height:875),configuration:cfg)
let page="http://127.0.0.1:18874/research-panel/workbench.html?observation_date=2026-12-18"
view.load(URLRequest(url:URL(string:page)!))
var step=0, attempts=0
let states=["v192","dual","htfz","qgqm","kd","wide","bj","red"]
let js="""
(()=>{
 const q=x=>document.querySelector(x),select=q('#researchGroup'),box=q('#researchStock'),bar=q('.groupSwitch');
 if(!select||!box||!bar)return null;
 const opts=Array.from(select.options).map(n=>n.textContent);
 const pick=group=>{select.value=group;select.dispatchEvent(new Event('change'))};
 const btns=bar.querySelectorAll('button'), text=box.innerText;
 const step=STEP;
 if(!opts.length && step!==13)return null;
 if(step!==13&&(!box.querySelector('h2')||text.includes('正在核实')))return null;
 const date=q('#researchCalendar'), item=q('#groupStocks [aria-current="true"]'), search=q('.groupPane input');
 const res={step,date:date.value,source:bar.innerText,key:select.value,opts,visible:box.getBoundingClientRect().width,code:item?.dataset.code,stock:text.slice(0,1250),missing:q('#loadingState').getBoundingClientRect().width};
 bar.scrollIntoView({block:'start'});
 const plot=q('.priceBox canvas');
 if(!plot || !text.includes('持股评分'))return null;
 const pixels=plot.getContext('2d').getImageData(0,0,plot.width,plot.height).data;
 res.ink=pixels.filter((k,i)=>i%4===3&&k>20).length;
 res.legend=q('.priceBox .quoteStrip').innerText;
 res.selected=[...document.querySelectorAll('.priceBox [aria-pressed=true]')].map(x=>x.textContent);
 if(ACT){
 switch(step){
 case 0:pick('dual');break;
 case 1:pick('htfz');break;
 case 2:pick('qgqm');break;
 case 3:q('.priceBox button').click();break;
 case 4:box.querySelectorAll('.priceBox button')[2].click();box.querySelectorAll('.priceBox button')[4].click();plot.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft'}));break;
 case 5:pick('v192');search.value='920087';search.dispatchEvent(new Event('input'));break;
 case 6:search.value='300767';search.dispatchEvent(new Event('input'));break;

 }
 }
 return res;
})()
"""
func later(_ delay:Double){DispatchQueue.main.asyncAfter(deadline:.now()+delay){check()}}
func check(){
 let key=states[step]
 let code=js.replacingOccurrences(of:"STEP",with:String(step))
 view.evaluateJavaScript(code.replacingOccurrences(of:"ACT",with:"false")){v,err in
  if let val=v as? [String:Any],let data=try? JSONSerialization.data(withJSONObject:val){
   print(String(data:data,encoding:.utf8)!);fflush(stdout)
   let advance={
    view.evaluateJavaScript(code.replacingOccurrences(of:"ACT",with:"true")){_,error in
     if let e=error {print(e);exit(7)}
     step+=1;attempts=0
     if step>=states.count {exit(0)}
     later(0.65)
    }
   }
   if [0,1,2,3,4,5,6,7].contains(step){
    DispatchQueue.main.asyncAfter(deadline:.now()+0.3){
     view.takeSnapshot(with:nil){img,err in
      guard let t=img?.tiffRepresentation,let png=NSBitmapImageRep(data:t)?.representation(using:.png,properties:[:]) else{exit(3)}
      do{try png.write(to:dir.appendingPathComponent(key+".png"),options:.withoutOverwriting)}catch{print(error);exit(4)}
      advance()
     }
    }
   }else{advance()}
  }else{
   attempts+=1
   if attempts>18{
    view.evaluateJavaScript("document.querySelector('.groupSwitch')?.innerText+' / '+document.querySelector('.groupPane')?.innerText+' / '+document.getElementById('researchStock')?.innerText"){v,_ in print("timeout",key, v ?? "missing");exit(2)}
   }else{later(0.5)}
  }
 }
}
DispatchQueue.main.asyncAfter(deadline:.now()+2.4){
 if preview{
  let source=try! String(contentsOf:dir.appendingPathComponent("preview.js"),encoding:.utf8)
  view.evaluateJavaScript(source){v,err in if let error=err{print(error);exit(6)};later(1.2)}
 }else{check()}
}
DispatchQueue.main.asyncAfter(deadline:.now()+60){exit(5)}
app.run()
