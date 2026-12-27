// The bulk uploader shows a file as done only when the server holds all of it (file_size in the answer);
// a shorter one is sent again.
//   node tests/js/bulk-upload-size.test.js

const fs=require('fs');
const path=require('path');
const pagePath=process.env.PAGE||path.join(__dirname,'..','..','default-pages','bulk-image-uploader.html');
const text=fs.readFileSync(pagePath,'utf8');

// Cut out the single-file upload function: brace-matching from its opening.
const start=text.indexOf('function upload(file,id,retries)');
if(start<0)throw new Error('the single-file upload function was not found');
let depth=0,i=start,end=-1;
for(;i<text.length;i++){
  const ch=text[i];
  if(ch==='{')depth++;
  else if(ch==='}'){depth--; if(depth===0){end=i+1;break}}
}
if(end<0)throw new Error('the single-file upload function was not closed');
const fn=text.slice(start,end);

// Fake XMLHttpRequest: captures the instance so the fake response can be delivered.
class FakeXHR{
  constructor(){this.status=200;this.responseText='';this.upload={};}
  open(){}
  setRequestHeader(){}
  send(){FakeXHR.last=this;}
}

function runScenario(answer){
  const setQICalls=[],enqueueCalls=[],timers=[];
  const file={name:'photo.jpg',size:100,type:'image/jpeg'};
  const src=`
const XMLHttpRequest=FakeXHR;
const setTimeout=(cb)=>{cb();};   // fire retries so the enqueue call is seen
const clearTimeout=()=>{};
let ups=[];let activeUploads=0;   // the page reassigns both of these
const CHUNK_OVER=90*1024*1024;
const uploadChunked=()=>{};   // upload() references it for big files
const setQI=(id,pct,st)=>{setQICalls.push({st});};
const enqueue=(file,id,retries)=>{enqueueCalls.push({retries});};
const keepForRetry=()=>{};
const drainQueue=()=>{};
const ext=n=>(n.split('.').pop()||'').toLowerCase();
const cat=()=> 'img';
const files=[];
const renderThrottled=()=>{};
const updateStorThrottled=()=>{};
const sent=()=>{};
const curable=()=>'';
const tryLater=()=>true;
const readIntoMemory=f=>Promise.resolve(new Uint8Array(f.size));
const multipartBody=(f,name,buf,type)=>({body:new Uint8Array(buf.byteLength),contentType:'multipart/form-data'});
const window={};
${fn}
`;
  eval(src); // declares the fakes in this scope, defines upload()
  upload(file,7,0);
  // wait for the readIntoMemory promise chain to finish and the send to fire
  return new Promise(resolve=>setTimeout(()=>{
    FakeXHR.last.responseText=JSON.stringify(answer);
    FakeXHR.last.onload();          // deliver the fake server answer
    resolve({setQICalls,enqueueCalls,timers});
  },30));
}

(async()=>{
  // Scenario A: server answer {url, file_size equal to file.size} -> must be shown as done.
  const okRes=await runScenario({url:'/uploads/photo.jpg',original_name:'photo.jpg',file_size:100});
  const doneShown=okRes.setQICalls.some(c=>c.st==='ok');

  // Scenario B: server answer {url, file_size smaller than the file} -> must NOT be
  // shown as done, and must be retried (enqueue again).
  const shortRes=await runScenario({url:'/uploads/photo.jpg',original_name:'photo.jpg',file_size:90});
  const doneShownB=shortRes.setQICalls.some(c=>c.st==='ok');
  const retried=shortRes.enqueueCalls.some(c=>c.retries>0);

  if(doneShown && !doneShownB && retried){
    console.log('OK bulk-upload-size');
    process.exit(0);
  }else{
    console.log('FAIL bulk-upload-size: done='+doneShown+' doneOnShort='+doneShownB+' retried='+retried);
    process.exit(1);
  }
})();