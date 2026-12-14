ObjC.import("Foundation")
ObjC.import("Vision")
let data=$.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile
let request=$.VNRecognizeTextRequest.alloc.init
request.recognitionLanguages=$(['zh-Hans','en-US'])
request.recognitionLevel=0
request.usesLanguageCorrection=false
let handler=$.VNImageRequestHandler.alloc.initWithDataOptions(data,$({}))
if(!handler.performRequestsError($([request]),null)) throw Error('OCR')
let result=[]
for(let i=0;i<request.results.count;i++) {
 let item=request.results.objectAtIndex(i),b=item.boundingBox
 result.push([Math.round(b.origin.x*2280),Math.round((1-b.origin.y-b.size.height/2)*3936),ObjC.unwrap(item.topCandidates(1).firstObject.string)])
}
JSON.stringify(result)
