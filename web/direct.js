'use strict';
// Share one fetch across the visible feeds. Cursors belong to this viewer only.
const DirectLive=(()=>{
  // Stable report codes. Only these categories leave the player, never URLs,
  // error text or camera credentials. Zero is a report from an older viewer.
  const reason={frames:1,stalled:2,format:3,decode:4,buffer:5,play:6,restart:7,queue:8,setup:9};
  const details=[
    'The viewer did not report the cause.',
    'No new video data arrived for 9 seconds.',
    'The video stopped advancing for 12 seconds.',
    'The browser could not use the incoming video or audio format.',
    'The browser reported a media playback error.',
    'The browser could not add video to its playback buffer.',
    'The browser could not start playback.',
    'The live stream restarted during playback.',
    'The browser fell behind while buffering live video.',
    'The browser could not prepare its live video player.'
  ];
  // For this report kind only, 100 + reason means buffered playback started.
  const resumed=100;
  function fallbackInfo(code){
    const confirmed=code>resumed&&code<resumed+details.length;
    const detail=details[confirmed?code-resumed:code]||details[0];
    return detail+' '+(confirmed?'Buffered video started. You may see a few seconds of delay.':
      'The viewer tried buffered video. Playback was not confirmed.');
  }
  const tracks=new Set();
  let running=false;
  // Use the same playback age for all cameras on screen. Build extra
  // headroom after a stall, then return to the live edge. Coalesce waits
  // from the same burst across the grid. Leave deliberate pauses alone.
  let reserve=0,boosted=-Infinity;
  function margin(now){
    return Math.max(0,reserve-Math.max(0,now-boosted-12000)/45000);
  }
  function protect(now){
    if(now-boosted<2000)return;
    reserve=Math.min(.6,margin(now)+.2);
    boosted=now;
  }
  function targetAge(){
    let main=false,capped=false,uneven=false;
    for(const t of tracks){
      main||=t.key.endsWith('.main');capped||=t.capped;uneven||=t.smooth;
    }
    const grid=tracks.size>=3,heavy=grid&&main;
    // Keep a little more room for uneven packet timing and for decoders
    // sharing a grid. A capped stream is re-encoded and arrives in batches.
    let base=heavy ? .48 : grid ? .44 : .40;
    if(uneven)base=heavy ? .72 : .58;
    if(capped)base=1.05;
    return Math.min(1.45,base+margin(performance.now()));
  }
  const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function poll(){
    if(running)return;
    running=true;
    while(tracks.size){
      const start=performance.now();
      const batch=[...tracks];
      const keys=new URLSearchParams();
      for(const t of batch)keys.append('track',t.key+'.'+t.cursor);
      const control=new AbortController(),timer=setTimeout(()=>control.abort(),4000);
      try{
        const r=await fetch('/live/fragments?'+keys,{cache:'no-store',signal:control.signal});
        if(!r.ok)throw Error();
        const data=new Uint8Array(await r.arrayBuffer());
        let offset=data.indexOf(10)+1;
        if(!offset)throw Error();
        const rows=JSON.parse(new TextDecoder().decode(data.subarray(0,offset)));
        for(const [index,seq,age,init,size] of rows){
          const track=batch[index];
          if(tracks.has(track)&&track.cursor!==seq){
            try{
              track.push(data.subarray(offset,offset+size),init,start-age);
              track.cursor=seq;
            }catch{track.fail(reason.setup);}
          }
          offset+=size;
        }
      }catch{await sleep(350);}
      finally{clearTimeout(timer);}
      if(tracks.size)await sleep(Math.max(10,72-(performance.now()-start)));
    }
    running=false;
  }
  function codec(data){
    // Read AVC profile, compatibility flags and level from FFmpeg's avcC box.
    let avc='',audio=false;
    for(let i=0;i<data.length-8;i++){
      if(data[i]===109&&data[i+1]===111&&data[i+2]===111&&data[i+3]===102)break;
      if(data[i]===97&&data[i+1]===118&&data[i+2]===99&&data[i+3]===67)
        avc=Array.from(data.slice(i+5,i+8),n=>n.toString(16).padStart(2,'0')).join('');
      if(data[i]===109&&data[i+1]===112&&data[i+2]===52&&data[i+3]===97)audio=true;
    }
    const type='video/mp4; codecs="avc1.'+avc+(audio?',mp4a.40.2':'')+'"';
    if(!avc||!MediaSource.isTypeSupported(type))return null;
    return type;
  }
  function attach(v,key,fallback,capped,smooth){
    const pending=[];
    let source=null,url=null,buffer=null,latest=0,started=false,closed=false;
    const track={key,cursor:0,fail,push,capped,smooth};
    const signal=new AbortController();
    let lastFrame=performance.now(),lastProgress=lastFrame,position=-1;
    const watch=setInterval(()=>{
      const now=performance.now();
      if(document.hidden||v.dataset.paused==='yes'){lastProgress=lastFrame=now;return;}
      if(v.currentTime!==position){lastProgress=now;position=v.currentTime;}
      if(now-lastFrame>9000)fail(reason.frames);
      else if(now-lastProgress>12000)fail(reason.stalled);
    },1000);
    function dispose(){
      if(closed)return;
      closed=true;tracks.delete(track);clearInterval(watch);signal.abort();
      if(!tracks.size){reserve=0;boosted=-Infinity;}
      if(url)URL.revokeObjectURL(url);
      v.playbackRate=1;v.removeAttribute('src');v.load();
      pending.length=0;
      delete v.dataset.lag;
    }
    function fail(code){
      if(closed)return;
      dispose();fallback(code);
    }
    let drift=0,lastSeek=-Infinity;
    function pace(){
      if(!v.buffered.length||!latest||v.dataset.paused==='yes')return;
      const n=v.buffered.length-1,end=v.buffered.end(n),begin=v.buffered.start(n);
      const target=targetAge();
      if(!started&&end-begin<target)return;
      // Estimate when the newest buffered frame reached the recorder. All
      // cameras chase the same age without relying on their individual clocks.
      const age=Math.max(0,(performance.now()-latest)/1000);
      const lag=end-v.currentTime+age;
      v.dataset.lag=String(Math.round(lag*1000));
      // Large H.264 frames make seeking expensive. Avoid repeatedly flushing
      // the decoder while it's still catching up to the last seek.
      // A slow request can look like a large lag. Only seek if there is
      // actually enough playable video ahead for a safe landing.
      const behind=end-v.currentTime>target+(tracks.size>=3 ? 1.2 : .75);
      if(v.seeking)return;
      if(!started||v.currentTime<begin-.05||(behind&&performance.now()-lastSeek>5000)){
        lastSeek=performance.now();
        v.currentTime=Math.max(begin,end-Math.max(target*.75,target-age));
        drift=0;v.playbackRate=1;
      }else{
        // A single late packet should not change playback speed.
        drift=.8*drift+.2*(lag-target);
        const rate=drift<-.14 ? .94 : drift<-.05 ? .98 :
          drift>.25 ? 1.10 : drift>.06 ? 1.04 : 1;
        if(Math.abs(v.playbackRate-rate)>.001)v.playbackRate=rate;
      }
      if(!started){
        started=true;
        v.play().catch(()=>{if(!closed&&v.dataset.paused!=='yes')fail(reason.play);});
      }
    }
    function drain(){
      if(closed||!buffer||buffer.updating)return;
      try{
        if(buffer.buffered.length&&buffer.buffered.start(0)<buffer.buffered.end(buffer.buffered.length-1)-20){
          buffer.remove(0,buffer.buffered.end(buffer.buffered.length-1)-10);
          return;
        }
        if(pending.length){
          // Append several complete fragments together on slower devices.
          const batch=pending.splice(0,8);
          latest=batch[batch.length-1][1];
          if(batch.length===1)buffer.appendBuffer(batch[0][0]);
          else{
            const bytes=new Uint8Array(batch.reduce((n,[a])=>n+a.length,0));
            let offset=0;
            for(const [a] of batch){bytes.set(a,offset);offset+=a.length;}
            buffer.appendBuffer(bytes);
          }
        }
      }catch{fail(reason.buffer);}
    }
    function push(bytes,init,time){
      lastFrame=performance.now();
      if(init){
        if(source)return fail(reason.restart);
        const type=codec(bytes);
        if(!type)return fail(reason.format);
        source=new MediaSource();
        source.addEventListener('sourceopen',()=>{
          try{
            buffer=source.addSourceBuffer(type);
            buffer.addEventListener('error',()=>fail(reason.buffer),{signal:signal.signal});
            buffer.addEventListener('updateend',()=>{pace();drain();},{signal:signal.signal});
            drain();
          }catch{fail(reason.setup);}
        },{once:true,signal:signal.signal});
        url=URL.createObjectURL(source);v.src=url;
      }
      if(pending.length>32)return fail(reason.queue);
      // Do not retain a whole grid response in a slow source buffer.
      const queued=!buffer||buffer.updating||pending.length;
      pending.push([queued ? bytes.slice() : bytes,time]);drain();
    }
    v.dataset.transport='direct';v.preload='auto';v.autoplay=false;
    v.addEventListener('error',()=>fail(reason.decode),{signal:signal.signal});
    v.addEventListener('waiting',()=>{
      if(started&&!v.paused&&!v.seeking&&v.dataset.paused!=='yes'&&performance.now()-lastSeek>700)
        protect(performance.now());
    },{signal:signal.signal});
    v.addEventListener('play',pace,{signal:signal.signal});
    tracks.add(track);
    queueMicrotask(poll);
    return dispose;
  }
  return {attach,fallbackInfo,resumed};
})();
