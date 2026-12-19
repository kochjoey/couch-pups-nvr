'use strict';
// Load before the player. Only send bounded categories, never error text or request URLs.
const browserLog=(()=>{
  const key='nvr.reportQueue.v1';
  const types=['Error','TypeError','ReferenceError','SyntaxError','RangeError','InvalidStateError','NotAllowedError','SecurityError','NetworkError','QuotaExceededError','AbortError'];
  const scripts=['app.js','settings.js','direct.js','playback.js','forms.js','hls.min.js','nacl-fast.min.js','manual.js','diagnostics.js'];
  const number=n=>Number.isSafeInteger(n)&&n>0&&n<=10000000?n:0;
  const batches=[];
  let timer,busy=false,delay=1500,next=0;
  try{
    const saved=JSON.parse(sessionStorage.getItem(key)||'[]');
    if(Array.isArray(saved))for(const b of saved.slice(-8)){
      if(/^[0-9a-f]{32}$/.test(b?.batch)&&Array.isArray(b.rows)&&b.rows.length<=12)batches.push(b);
    }
  }catch{}
  function persist(){
    try{
      if(batches.length)sessionStorage.setItem(key,JSON.stringify(batches));
      else sessionStorage.removeItem(key);
    }catch{}
  }
  function schedule(ms){
    if(!timer&&!busy&&batches.length)timer=setTimeout(flush,Math.max(ms,next-Date.now()));
  }
  async function flush(){
    timer=null;
    const b=batches[0];
    if(!b||busy)return;
    busy=true;
    next=Date.now()+2200;
    b.sent=true;
    persist();
    const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),12000);
    try{
      // Separate fetches prevent a failed report from generating a new report.
      const signal=controller.signal,path='/api/diagnostics';
      const auth=await fetch('/api/diagnostics-key',{cache:'no-store',signal});
      if(!auth.ok)throw Error();
      const {key,account}=await auth.json();
      if(b.owner&&account!==b.owner){batches.shift();return;}
      const data={batch:b.batch,rows:b.rows};
      if(!key&&location.protocol==='http:'&&!['localhost','127.0.0.1'].includes(location.hostname))throw Error();
      const body=key?protectForm(path,data,key):data;
      const response=await fetch(path,{method:'POST',signal,
        headers:{'Content-Type':'application/json','X-NVR-Request':'1'},body:JSON.stringify(body)});
      if(!response.ok&&response.status!==400)throw Error();
      batches.shift();
      delay=2200;
      document.getElementById('browserDiagnostics')?.redraw?.();
    }catch{delay=Math.min(60000,delay*2);}
    finally{
      clearTimeout(timeout);
      busy=false;
      persist();
      schedule(delay);
    }
  }
  function currentScreen(){
    return location.pathname==='/manual'?'Manual':document.querySelector('#focus[open]')?'Camera':
      document.body?.classList.contains('monitor-mode')?'Monitor':
      ({manual:'Manual',live:'Home',recordings:'Playback',settings:'Settings',admin:'Administration'})[document.body?.dataset.view?.split('/')[0]]||'Starting';
  }
  function scriptDetail(message){
    if(typeof message!=='string')return;
    for(const [pattern,value] of [
      [/cannot read (?:properties|property) of null/i,'nullRead'],
      [/cannot read (?:properties|property) of undefined/i,'undefinedRead'],
      [/is not a function/i,'notFunction'],[/is not defined/i,'notDefined'],
      [/failed to fetch|networkerror when attempting to fetch/i,'fetchFailed'],
      [/quota.*exceed/i,'quota'],[/play.*user.*interact/i,'blockedPlay'],
      [/not valid JSON|unexpected end of JSON/i,'invalidJson']
    ])if(pattern.test(message))return value;
  }
  function playerDetail(error){
    const reasons=['manifestLoadError','manifestLoadTimeOut','manifestParsingError',
      'manifestIncompatibleCodecsError','levelLoadError','levelLoadTimeOut','fragLoadError',
      'fragLoadTimeOut','fragParsingError','bufferAppendError','bufferFullError',
      'bufferAddCodecError','bufferStalledError','mediaError','networkError','otherError',
      'muxError','keySystemError'];
    return reasons.find(k=>k===error.details)||reasons.find(k=>k===error.type);
  }
  function capture(kind,{type,file,line,column,code,detail,at=Date.now(),screen=currentScreen()}={}){
    if(location.protocol==='file:')return;
    const current={at,kind,screen,type:types.includes(type)?type:'',file:scripts.includes(file)?file:'',
      line:number(line),column:number(column),code:number(code),count:1};
    if(detail)current.detail=detail;
    let owner='';
    try{owner=state.account?.name||'';}catch{} // The app may still be loading.
    let b=batches.at(-1);
    if(!b||b.sent||b.owner!==owner||b.rows.length>=12){
      const id=Array.from(crypto.getRandomValues(new Uint8Array(16)),x=>x.toString(16).padStart(2,'0')).join('');
      b={batch:id,rows:[],owner};
      if(batches.length===8)batches.splice(1,1);
      batches.push(b);
    }
    const previous=b.rows.find(r=>current.at-r.at<60000&&['kind','screen','type','file','line','column','code','detail'].every(k=>r[k]===current[k]));
    if(previous){previous.count=Math.min(9999,previous.count+1);previous.at=current.at;}
    else b.rows.push(current);
    persist();
    schedule(450);
  }
  window.addEventListener('error',e=>{
    if(e instanceof ErrorEvent){
      capture('Script error',{type:e.error?.name,detail:scriptDetail(e.error?.message||e.message),file:e.filename?.split('/').pop(),line:e.lineno,column:e.colno});
    }else if(e.target instanceof HTMLVideoElement){
      if(e.target.error?.code>1)capture('Video error',{code:e.target.error.code});
    }else if(e.target instanceof HTMLScriptElement||e.target instanceof HTMLLinkElement)capture('Resource failed',{
      detail:e.target instanceof HTMLScriptElement?'scriptLoad':'styleLoad',
      file:e.target instanceof HTMLScriptElement?e.target.src.split('/').pop():''});
  },true);
  window.addEventListener('unhandledrejection',e=>{
    const error=e.reason;
    const match=typeof error?.stack==='string'&&error.stack.match(/\/(\w+(?:\.min)?\.js):(\d+):(\d+)/);
    capture('Unhandled rejection',{type:error?.name,detail:scriptDetail(error?.message),file:match?.[1],line:+match?.[2],column:+match?.[3]});
  });
  window.addEventListener('online',()=>{clearTimeout(timer);timer=null;schedule(300);});
  schedule(450);
  function fallback(video,code){
    const screen=currentScreen(),at=Date.now();
    let pending=true;
    const done=(started=false)=>{
      if(!pending)return;
      pending=false;clearTimeout(timeout);
      video.removeEventListener('playing',playing);
      window.removeEventListener('pagehide',exit);
      capture('Low delay failed',{screen,at,code:code+(started?DirectLive.resumed:0)});
    };
    const playing=()=>done(true),exit=()=>done();
    const timeout=setTimeout(exit,12000);
    video.addEventListener('playing',playing);
    window.addEventListener('pagehide',exit);
    return exit;
  }
  return {capture,fallback,playerDetail};
})();
