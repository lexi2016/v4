import AppKit
import WebKit
let base = URL(fileURLWithPath: CommandLine.arguments[1],isDirectory:true)
let file = base.appendingPathComponent("HTFZ_039_000547_FULL_HISTORY_SIGNALS.html")
let app=NSApplication.shared
app.setActivationPolicy(.prohibited)
final class Check:NSObject,WKNavigationDelegate {
    var web:WKWebView!
    var width=1340
    func load(_ w:Int) {
        width=w
        let conf=WKWebViewConfiguration()
        conf.websiteDataStore = .nonPersistent()
        web=WKWebView(frame:NSRect(x:0,y:0,width:w,height:980),configuration:conf)
        web.navigationDelegate=self
        web.loadFileURL(file,allowingReadAccessTo:file)
    }
    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        let test = """
        (()=>{try{
          let n=0;function check(ok,s){if(!ok)throw Error(s);n++}
          check(D.length===7511 && ids.length===27,'dataset');
          check(document.querySelectorAll('#trades tr').length===27,'ledger');
          for (const b of document.querySelectorAll('[data-p]')){b.click();check(R>L,'window'+b.dataset.p)}
          preset('all');check(marks.length>=27,'markers');check(L===0&&R===7510,'scale');
          for(const tr of document.querySelectorAll('#trades tr')){
             tr.click();check(sel===+tr.dataset.i,'link');
             let m=marks.find(m=>m.i===sel);check(!!m,'marker');
             plot.dispatchEvent(new MouseEvent('pointermove',{clientX:plot.getBoundingClientRect().left+m.x,clientY:plot.getBoundingClientRect().top+m.y}));
             check(tip.textContent.includes('H60')&&tip.textContent.includes(date(D[sel].day)),'hover '+sel);
             $('homeKey').click();check(sel===D[+tr.dataset.i].T,'key')
          }
          for(const a of P.anchors){$('anchor').value=a;$('anchor').onchange({target:$('anchor')});check($('before').children.length===10,'before');$('goto').click();check(D[sel].day===a,'goto')}
          $('year').value=2019;$('year').onchange({target:$('year')});check(D[L].day.startsWith('2019'),'year');
          $('from').value='2025-10-22';$('to').value='2025-11-14';$('apply').click();check(D[L].day==='20251022'&&D[R].day==='20251114','range');
          $('s1').click();check(!show,'toggle');$('s1').click();
          $('more').click();$('less').click();$('reset').click();check(R-L+1===120,'reset');
          $('anchor').value='20251114';inspect('20251114');preset('super');window.scrollTo(0,0);
          check(document.documentElement.scrollWidth<=innerWidth+1,'overflow '+document.documentElement.scrollWidth);
          return 'PASS '+n+' '+innerWidth+' '+$('range').textContent;
        }catch(e){return 'FAIL '+e.message+' '+e.stack}})()
        """
        webView.evaluateJavaScript(test) { v,e in
            print(v ?? "no value",e ?? "")
            guard let res=v as? String, res.hasPrefix("PASS") else {exit(1)}
            webView.takeSnapshot(with:nil){image,err in
                guard let data=image?.tiffRepresentation,let png=NSBitmapImageRep(data:data)?.representation(using:.png,properties:[:]) else {print("snapshot error");exit(2)}
                try! png.write(to:base.appendingPathComponent("preview-\(self.width).png"))
                if self.width>400 {self.load(390)} else {exit(0)}
            }
        }
    }
}
let check=Check()
check.load(1340)
DispatchQueue.main.asyncAfter(deadline:.now()+60){print("timeout");exit(3)}
app.run()
