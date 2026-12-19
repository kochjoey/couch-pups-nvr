'use strict';
const $=(s)=>document.querySelector(s);
const el=(tag,text,cls)=>{const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const button=(label,fn,cls)=>{const n=el('button',label,cls);n.type='button';n.onclick=fn;return n;};
const note=(msg,ok=false)=>{const n=$('#notice');n.textContent=msg;n.hidden=!msg;n.classList.toggle('success',ok);};
const clock=()=>{$('#clock').textContent=new Date().toLocaleTimeString([], {hour:'numeric',minute:'2-digit',second:'2-digit'});
  for(const n of document.querySelectorAll('.liveClock:not([hidden])'))n.textContent=$('#clock').textContent;
};
clock();setInterval(clock,1000);
let draft=null,revision=0;
let state={cameras:[]};let view='live';let room='';let generation=0;let edit=null;

let idleTimer,suppressTouchClick=false;
const watching=()=>document.body.classList.contains('monitor-mode')||document.body.classList.contains('watch-mode');
function wakeControls(){
  clearTimeout(idleTimer);
  document.body.classList.remove('view-idle');
  if(!watching()||document.querySelector('dialog[open]:not(#focus)'))return;
  idleTimer=setTimeout(hideControls,displayPrefs().idle*1000);
}
function hideControls(){
  if(!watching()||document.querySelector('dialog[open]:not(#focus)'))return;
  if(document.querySelector('.tilePad .presetList:not([hidden]),#dockPtz:not([hidden]) .presetList:not([hidden])'))return;
  document.body.classList.add('view-idle');
  const panel=$('#dockPtz'),ptz=$('[aria-controls="dockPtz"]');
  if(panel&&!panel.hidden){panel.hidden=true;ptz?.setAttribute('aria-expanded','false');}
  document.querySelectorAll('.card.toolsOpen').forEach(card=>card.showTools(false));
  document.querySelector('.tilePad')?.dismiss?.();
}
document.addEventListener('pointermove',e=>{
  if(e.pointerType==='touch'||!watching())return;
  wakeControls();
},{passive:true});
document.addEventListener('pointerdown',e=>{
  if(!watching()||document.querySelector('dialog[open]:not(#focus)'))return;
  
  const tile=e.target.closest('.card');
  // A wrapped toolbar can cover the entire tap target on a dense phone grid.
  if(tile&&e.pointerType==='touch'&&tile.clientHeight>=175&&document.body.classList.contains('view-idle'))tile.showTools(true);
  suppressTouchClick=e.pointerType==='touch'&&document.body.classList.contains('view-idle');
  wakeControls();
},true);
document.addEventListener('pointercancel',()=>{suppressTouchClick=false;},true);
document.addEventListener('click',e=>{
  if(suppressTouchClick){suppressTouchClick=false;e.preventDefault();e.stopImmediatePropagation();}
},true);
document.addEventListener('keydown',e=>{
  if(!watching())return;
  wakeControls();
},true);
let gridPlayers=[];let focusPlayers=[];let recordPage=0;let recordCamera='';let recordDate='';let disposePlayback;
const monitors=()=>[...(state.monitors||[])].sort((a,b)=>byName.compare(a.name,b.name));
const homeMonitors=()=>state.monitor_custom?state.monitors:monitors();
function personalOrder(items,key){
  const rank=new Map((state.preferences?.[key]||[]).map((id,i)=>[id,i]));
  // Start with accessible items in name order. Unranked items stay alphabetical.
  return items.sort((a,b)=>(rank.get(a.id)??rank.size)-(rank.get(b.id)??rank.size));
}
const galleryMonitors=()=>personalOrder(monitors(),'galleryOrder');
const byName=new Intl.Collator(undefined,{numeric:true,sensitivity:'base'});
const alphabetical=()=>[...state.cameras].sort((a,b)=>byName.compare(a.name,b.name));
const homeCameras=()=>personalOrder(alphabetical(),'homeOrder');
const selectedMonitor=()=>room==='wall'?{id:room,name:'All cameras',cameras:homeCameras().map(c=>c.id)}:monitors().find(m=>m.id===room);
const admin=()=>state.account?.role!=='viewer';
const can=key=>admin()||!!state.account?.permissions?.includes(key);
const personalView=()=>view==='settings'||view.startsWith('settings/');
const managing=()=>view.startsWith('admin/');
const cameraCount=n=>n+' camera'+(n===1?'':'s');
const monitorNames=id=>monitors().filter(m=>m.cameras.includes(id)).map(m=>m.name);

const gb=(b)=>b===null?'Unavailable':(b/(1024**3)).toFixed(1)+' GiB';
const cam=id=>state.cameras.find(c=>c.id===id);
const streamLabel=q=>q==='sub'?'Low bandwidth':'Full quality';
const sessionQuality=new Map();
function focusQuality(c){
  if(!c.sub_set)return 'main';
  if(sessionQuality.has(c.id))return sessionQuality.get(c.id);
  try{return localStorage.getItem('nvr.focus.'+c.id)==='sub'?'sub':'main';}catch{return 'main';}
}
function rememberQuality(c,q){
  sessionQuality.set(c.id,q);
  try{localStorage.setItem('nvr.focus.'+c.id,q);}catch{}
}
function showResolution(v,q,where,signal){
  const label=()=>v.dataset.transport==='jpeg'?'Compatibility':streamLabel(q);
  const present=()=>{where.textContent=v.videoWidth&&v.videoHeight
    ?label()+' · '+v.videoWidth+' × '+v.videoHeight
    :label()+' · Connecting…';};
  present();
  for(const event of ['loadedmetadata','resize','playing'])v.addEventListener(event,present,{signal});
  v.addEventListener('error',()=>{where.textContent=label()+' · Stream unavailable';},{signal});
}
async function api(path,body){
  if(body!==undefined&&(state.boxed||(location.protocol==='http:'&&!['localhost','127.0.0.1'].includes(location.hostname)))){
    body=protectForm(path,body,(await api('/api/form-key')).key);
  }
  let r;
  try{
    r=await fetch(path,body===undefined?{cache:'no-store'}:{
      method:'POST',headers:{'Content-Type':'application/json','X-NVR-Request':'1'},body:JSON.stringify(body)});
  }catch(e){
    if(!updateDialog&&e.name!=='AbortError'&&!document.hidden)browserLog.capture('Recorder unreachable');
    throw e;
  }
  if(r.status>=500&&!path.startsWith('/api/diagnostics'))browserLog.capture('Server error',{code:r.status});
  if(r.status===401){location.replace('/login');throw Error('Sign in again.');}
  const o=await r.json();
  if(!r.ok)throw new Error(o.error||'Request failed');
  return o;
}
function navButton(glyph,label,handler){
  const b=dockButton(glyph,label,handler);
  b.className='navLink';delete b.dataset.tip;
  b.append(el('span',label));return b;
}
function iconLabel(icon,label,action,cls='ghost'){
  const b=dockButton(icon,label,action);b.className=cls+' labeled';b.append(el('span',label));delete b.dataset.tip;return b;
}
const profile=$('#profile'),profileToggle=$('#profileToggle'),profileMenu=$('#profileMenu');
function toggleProfile(open){
  profileMenu.hidden=!open;
  profileToggle.setAttribute('aria-expanded',String(open));
}
profileToggle.onclick=()=>toggleProfile(profileMenu.hidden);
profile.addEventListener('keydown',e=>{
  if(e.key==='Escape'&&!profileMenu.hidden){
    e.preventDefault();toggleProfile(false);profileToggle.focus();
  }else if(e.key==='ArrowDown'||e.key==='ArrowUp'){
    e.preventDefault();toggleProfile(true);
    const actions=[...profileMenu.querySelectorAll('button')];
    const index=actions.indexOf(document.activeElement);
    const next=e.key==='ArrowDown'?index+1:(index<=0?actions.length-1:index-1);
    actions[next%actions.length].focus();
  }
});
document.addEventListener('pointerdown',e=>{
  if(!profileMenu.hidden&&!profile.contains(e.target))toggleProfile(false);
});
document.addEventListener('focusin',e=>{
  if(!profileMenu.hidden&&!profile.contains(e.target))toggleProfile(false);
});
function renderProfile(){
  const me=state.account;
  profile.hidden=!me;
  toggleProfile(false);
  if(!me)return;
  drawAvatar($('#avatar'),me.avatar);
  const item=(icon,label,run)=>iconLabel(icon,label,()=>{
    toggleProfile(false);profileToggle.focus();run();
  });
  const settings=item('settings','Settings',()=>navTo('settings',''));
  if(personalView())settings.setAttribute('aria-current','page');
  profileMenu.replaceChildren(
    div('profileInfo',el('strong',me.name),el('small',admin()?'Administrator':'Viewer')),
    settings,...(admin()?[item('shield','Admin settings',()=>navTo('admin/users',''))]:[]),
    item('book','User manual',()=>navTo('manual','')),
    item('logout','Sign out',async()=>{
      try{await api('/api/sign-out',{});location.replace('/login');}
      catch(e){note(e.message);}
    })
  );
}
const overlayCorners=[['top-left','Top left'],['top-right','Top right'],
  ['bottom-left','Bottom left'],['bottom-right','Bottom right']];
const displayKey=()=>'nvr.display.'+(state.account?.name||'local');
let display=null,rotation=null;
const rotatable=()=>monitors().filter(m=>m.cameras.some(cam));
function displayPrefs(){
  if(display)return display;
  let data;
  try{data=JSON.parse(localStorage.getItem(displayKey()));}catch{}
  let playbackOrder=data?.playbackOrder;
  if(!playbackOrder)try{playbackOrder=JSON.parse(localStorage.getItem('nvr.playbackOrder.'+(state.account?.name||'local')));}catch{}
  display={
    playbackOrder:Array.isArray(playbackOrder)?playbackOrder:[],
    migrated:data?.migrated===true,
    // A pre-upgrade global choice seeds existing monitors only.
    qualities:data?.qualities||Object.fromEntries([...monitors().map(m=>m.id),'wall'].map(id=>[id,data?.quality||'auto'])),
    layouts:data?.layouts||{},
    markerTypes:Array.isArray(data?.markerTypes)?data.markerTypes:null,
    tileSize:['small','medium','large'].includes(data?.tileSize)?data.tileSize:'small',
    gallerySize:['small','medium','large'].includes(data?.gallerySize)?data.gallerySize:'medium',
    grids:data?.grids||{},featured:data?.featured||{},
    overlayCorner:overlayCorners.some(([id])=>id===data?.overlayCorner)?data.overlayCorner:'bottom-left',
    nameCorner:overlayCorners.find(([id])=>id===data?.nameCorner)?.[0],
    timeCorner:overlayCorners.find(([id])=>id===data?.timeCorner)?.[0],
    showName:data?.showName===true,showTime:data?.showTime===true,
    startup:typeof data?.startup==='string'?data.startup:'',
    chime:data?.chime===true,rememberAudio:data?.rememberAudio===true,
    liveAudio:Array.isArray(data?.liveAudio)?data.liveAudio:[],
    reviewAudio:Array.isArray(data?.reviewAudio)?data.reviewAudio:[],
    range:ranges.some(([v])=>v===data?.range)?data.range:900,
    skip:[5,10,15,30,60].includes(data?.skip)?data.skip:10,
    idle:[3,5,10,20].includes(data?.idle)?data.idle:3,
    transport:data?.transport==='jpeg'?'jpeg':data?.transport==='hls'||(!data?.transport&&legacyBuffered())?'hls':'direct',
    seconds:Number.isInteger(data?.seconds)&&data.seconds>=10&&data.seconds<=3600?data.seconds:60,
    ids:Array.isArray(data?.ids)?data.ids:null
  };
  if(data?.quality&&!data.qualities)saveDisplay();
  return display;
}
function saveDisplay(){
  try{localStorage.setItem(displayKey(),JSON.stringify(display));}
  catch{note('Display preferences will last until you reload this page.');}
}
// Send field-level changes in order. A delayed status response must not
// replace an edit that the recorder is still committing.
let preferenceWrite=Promise.resolve(),preferenceVersion=0,pendingPreferences=0;
function writePreferences(changes,seed=false){
  if(!state.account)return Promise.resolve();
  pendingPreferences++;
  preferenceVersion++;
  const request=preferenceWrite.then(()=>api('/api/profile/preferences',{changes,seed})).finally(()=>{
    pendingPreferences--;
    preferenceVersion++;
  });
  preferenceWrite=request.catch(()=>note('Could not sync viewing preferences. Check the connection and try again.'));
  return request;
}
function savePreference(key,value,monitor){
  const prefs=displayPrefs();
  if(monitor)prefs[key][monitor]=value;
  else prefs[key]=value;
  saveDisplay();
  writePreferences({[key]:monitor?{[monitor]:value}:value});
}
function syncPreferences(first){
  if(!state.account||!state.preferences)return;
  const prefs=displayPrefs(),remote=state.preferences;
  if(first&&!prefs.migrated){
    // Import old non-default choices only where the account has no saved
    // value. A second browser cannot overwrite a previously synced choice.
    const seed={};
    for(const key of ['showName','showTime'])if(prefs[key])seed[key]=true;
    if(prefs.overlayCorner!=='bottom-left')seed.overlayCorner=prefs.overlayCorner;
    if(can('archive')){
      if(prefs.range!==900)seed.range=prefs.range;
      if(prefs.skip!==10)seed.skip=prefs.skip;
      if(prefs.markerTypes)seed.markerTypes=prefs.markerTypes.filter(k=>Object.hasOwn(eventTypes,k));
      const valid=new Set([...state.cameras,...(state.removed||[])].map(c=>c.id));
      if(prefs.playbackOrder.length)seed.playbackOrder=prefs.playbackOrder.filter(id=>valid.has(id));
    }
    for(const m of monitors()){
      const mode=prefs.grids[m.id],id=prefs.featured[m.id];
      if(['left','right'].includes(mode))(seed.grids??={})[m.id]=mode;
      if(m.cameras.includes(id))(seed.featured??={})[m.id]=id;
    }
    const migrated=()=>{prefs.migrated=true;saveDisplay();};
    if(Object.keys(seed).length)writePreferences(seed,true).then(migrated,()=>{});
    else migrated();
  }
  const oldRange=prefs.range,oldMarkers=JSON.stringify(prefs.markerTypes);
  const grid=()=>JSON.stringify([prefs.grids[room],prefs.featured[room]]);
  const before=grid();
  for(const [key,value] of Object.entries(remote)){
    if(key==='galleryOrder'||key==='homeOrder')continue;
    prefs[key]=first&&['grids','featured'].includes(key)?{...prefs[key],...value}:value;
  }
  if(first)return;
  if(oldRange!==prefs.range)playbackPosition.span=prefs.range;
  if(oldMarkers!==JSON.stringify(prefs.markerTypes))document.dispatchEvent(new Event('markerchange'));
  if(view==='live'&&room&&before!==grid()&&$('.cameraGrid'))arrangeMonitor($('.cameraGrid'));
  for(const n of document.querySelectorAll('.liveLabels'))n.refresh?.();
}
const autoHint='Auto adjusts quality to tile size and playback performance.';
function monitorMode(id){
  const mode=displayPrefs().qualities[id];
  return ['low','high'].includes(mode)?mode:'auto';
}
// Start conservatively on small tiles. Once video arrives, use actual tile
// size, delivered frames and playback progress to adapt one feed at a time.
function screenPixels(width,height){
  return width*height*Math.min(devicePixelRatio||1,2)**2;
}
function monitorQuality(c,count){
  if(!c.sub_set)return 'main';
  if(playbackMode()==='jpeg')return 'sub';
  const mode=monitorMode(room);
  if(mode!=='auto')return mode==='low'?'sub':'main';
  return (count>=3&&(navigator.hardwareConcurrency||8)<=4)||navigator.connection?.saveData||screenPixels(innerWidth,innerHeight)/count<130000?'sub':'main';
}
function adaptiveGrid(grid){
  let nextChange=0,pending=null;
  const samples=new WeakMap();
  function sample(card,now){
    const v=card.querySelector('video');
    if(!card.switchStream||!v||v.dataset.transport==='jpeg'||v.dataset.paused==='yes'){
      samples.delete(card);return;
    }
    const r=card.getBoundingClientRect();
    const pixels=screenPixels(r.width,r.height);
    const visible=r.bottom>0&&r.top<innerHeight;
    const main=card.dataset.stream==='main';
    const stats=v.getVideoPlaybackQuality?.();
    const frames=stats?.totalVideoFrames||0,drops=stats?.droppedVideoFrames||0;
    let s=samples.get(card);
    if(!s){
      s={bad:0,good:0,small:0,hold:0,penalty:0,since:now};
      samples.set(card,s);
    }
    const last=s.last;
    s.last={v,now,frames,drops,position:v.currentTime};
    if(!last||last.v!==v||now-last.now>5000||frames<last.frames){
      s.bad=s.good=s.small=0;s.since=now;return;
    }
    const elapsed=now-last.now;
    const decoded=frames-last.frames;
    const dropping=decoded>=10&&(drops-last.drops)/decoded>.10;
    const stalled=(v.currentTime-last.position)*1000<elapsed*.55;
    const slow=stalled||dropping||Number(v.dataset.lag)>2500;
    const small=!visible||pixels<95000||navigator.connection?.saveData;
    s.small=small?s.small+elapsed:0;
    s.bad=slow?Math.min(12000,s.bad+elapsed):Math.max(0,s.bad-elapsed);
    s.good=slow||!visible||v.readyState<2?0:s.good+elapsed;
    if(now<s.hold||now<nextChange||pending)return;
    const pressure=s.bad>=5500&&now-s.since>=8000;
    if(main){
      if(!pressure&&s.small<8000)return;
    }else{
      // An upgrade is useful only when the visible tile can use the pixels.
      if(small||s.good<22000||pixels<Math.max(150000,v.videoWidth*v.videoHeight*1.12))return;
    }
    return {card,s,main,pressure};
  }
  function adjust(){
    const now=performance.now();
    if(document.hidden||monitorMode(room)!=='auto')return;
    const options=Array.from(grid.children,card=>sample(card,now)).filter(Boolean);
    const choice=options.find(o=>o.main)||options[0];
    if(!choice)return;
    const {card,s,main,pressure}=choice;
    pending=card;
    card.switchStream(main?'sub':'main',ok=>{
      const at=performance.now();
      pending=null;
      nextChange=at+(main?2500:6000);
      if(!ok){s.hold=at+60000;return;}
      if(main&&pressure)s.penalty=at-s.since>180000?1:Math.min(s.penalty+1,4);
      s.hold=at+(main&&pressure?30000*2**(s.penalty-1):0);
    });
  }
  const timer=setInterval(adjust,2000);
  gridPlayers.push(()=>{clearInterval(timer);pending?.cancelSwitch();});
}
function modes(label,options,value,change){
  const group=div('modes');
  group.setAttribute('role','group');group.setAttribute('aria-label',label);
  for(const [key,text] of options){
    const b=button(text,()=>{
      if(b.getAttribute('aria-pressed')==='true')return;
      for(const item of group.children)item.setAttribute('aria-pressed',String(item===b));
      change(key);
    });
    b.setAttribute('aria-pressed',String(value===key));group.append(b);
  }
  return group;
}
function qualityOptions(id=room,title='Monitor quality'){
  const choices=modes(title,[['auto','Auto'],['low','Low'],['high','High']],monitorMode(id),mode=>{
    displayPrefs().qualities[id]=mode;saveDisplay();
    if(room!==id)return;
    const ids=selectedMonitor()?.cameras||[];
    if(mode==='auto'||[...document.querySelectorAll('.cameraGrid .card')].some(card=>{
      const c=cam(card.dataset.id);
      return c&&monitorQuality(c,ids.length)!==card.dataset.stream;
    }))render();
  });
  const block=div('qualityOptions',el('strong',title),choices);
  if(room)block.append(el('small',autoHint));
  return block;
}
// Leave the preference unset until a user explicitly switches layouts.
function useStack(id){
  return compactViewer.matches&&displayPrefs().layouts[id]!=='grid';
}
function layoutButton(id,apply){
  const b=dockButton('grid','Grid',()=>{
    const prefs=displayPrefs();
    prefs.layouts[id]=useStack(id)?'grid':'stack';
    saveDisplay();update();
  });
  b.classList.add('layoutSwitch');
  function update(){
    const stack=useStack(id);
    b.title=stack?'Show grid':'Stack videos';
    setDockIcon(b,stack?'grid':'stack',b.title);
    apply(stack);
  }
  b.updateLayout=update;update();return b;
}
function stopRotation(){
  if(rotation)clearInterval(rotation.timer);
  rotation=null;
}
function advanceMonitor(){
  if(!rotation)return;
  const groups=rotatable().filter(m=>rotation.ids.includes(m.id));
  if(groups.length<2){stopRotation();monitorNavigation();return;}
  const index=groups.findIndex(m=>m.id===room);
  room=groups[(index+1)%groups.length].id;
  history.replaceState(history.state,'','#monitor='+encodeURIComponent(room));
  rotation.due=performance.now()+rotation.seconds*1000;
  render();
}
function startRotation(ids,seconds){
  stopRotation();
  const target=ids.includes(room)?room:ids[0],unchanged=target===room;
  if(!unchanged){
    room=target;history.replaceState(history.state,'','#monitor='+encodeURIComponent(room));
  }
  rotation={ids,seconds,due:performance.now()+seconds*1000,timer:setInterval(()=>{
    if(document.hidden||document.querySelector('dialog[open],.tilePad,.card.toolsOpen')){
      rotation.due=performance.now()+seconds*1000;return;
    }
    if(performance.now()>=rotation.due)advanceMonitor();
  },500)};
  if(unchanged)monitorNavigation();else render();
}
// Keep stream nodes in place while changing the visible grid.
function placeGrid(grid,items,mode,featured){
  grid.style.gridTemplateColumns='';
  grid.style.gridTemplateRows='';
  for(const item of items)item.style.gridArea='';
  if(mode==='equal'||items.length<2||grid.classList.contains('stacked'))return;
  const big=items.find(n=>n.dataset.id===featured)||items[0];
  const rest=items.filter(n=>n!==big);
  // Up to three companions form a side strip. Larger groups wrap below.
  const columns=Math.max(3,Math.ceil(Math.sqrt(items.length+3)));
  const strip=items.length<=4?rest.length:2*(columns-2);
  const lower=rest.length-strip;
  const rows=lower>0?Math.ceil(lower/columns):0;
  const sideRows=items.length<=4?strip:2;
  const right=mode==='right';
  grid.style.gridTemplateColumns='repeat('+columns+',minmax(0,1fr))';
  grid.style.gridTemplateRows='repeat('+(sideRows+rows)+',minmax(0,1fr))';
  big.style.gridArea='1 / '+(right?columns-1:1)+' / span '+sideRows+' / span 2';
  for(const [i,item] of rest.entries()){
    if(i<strip){
      const row=1+Math.floor(i/(columns-2)),col=(right?1:3)+i%(columns-2);
      item.style.gridArea=row+' / '+col;
    }else{
      const j=i-strip,width=Math.min(columns,lower-Math.floor(j/columns)*columns);
      const row=sideRows+1+Math.floor(j/columns);
      const start=1+Math.round((j%columns)*columns/width);
      const end=1+Math.round((j%columns+1)*columns/width);
      item.style.gridArea=row+' / '+start+' / auto / '+end;
    }
  }
}
function gridMode(id=room){
  const mode=displayPrefs().grids[id];
  return ['left','right'].includes(mode)?mode:'equal';
}
function arrangeMonitor(grid){
  placeGrid(grid,[...grid.children],compactViewer.matches?'equal':gridMode(),displayPrefs().featured[room]);
}
function gridOptions(panel){
  const cameras=selectedMonitor().cameras.map(cam).filter(Boolean);
  if(cameras.length<2)return;
  const prefs=displayPrefs();
  const choose=selectSetting('Featured camera',cameras.map(c=>[c.id,c.name]),prefs.featured[room],id=>{
    savePreference('featured',id,room);arrangeMonitor($('.cameraGrid'));
  });
  choose.hidden=gridMode()==='equal';
  const group=modes('Grid layout',[['equal','Equal'],['left','Large left'],['right','Large right']],gridMode(),mode=>{
    savePreference('grids',mode,room);
    choose.hidden=mode==='equal';
    arrangeMonitor($('.cameraGrid'));
  });
  for(const [index,b] of [...group.children].entries()){
    const sample=div('gridPreview');
    sample.setAttribute('aria-hidden','true');
    for(const c of cameras)sample.append(el('i'));
    const columns=cameras.length<=4?2:cameras.length===8||cameras.length>9?4:3;
    placeGrid(sample,[...sample.children],['equal','left','right'][index]);
    if(!index)sample.style.gridTemplateColumns='repeat('+columns+',1fr)';
    b.prepend(sample);
  }
  panel.append(div('gridOptions',el('strong','Grid layout'),group,choose));
}
function overlayOptions(){
  const prefs=displayPrefs();
  function change(key,value){
    savePreference(key,value);
    for(const n of document.querySelectorAll('.liveLabels'))n.refresh?.();
  }
  const option=(key,label)=>checkSetting(label,prefs[key],value=>change(key,value));
  const corner=(key,label)=>selectSetting(label,overlayCorners,prefs[key]||prefs.overlayCorner,value=>change(key,value));
  return div('liveOptions',el('strong','Live overlays'),
    div('overlayRow',option('showName','Camera name'),corner('nameCorner','Name position')),
    div('overlayRow',option('showTime','Local time'),corner('timeCorner','Time position')));
}
// Digital zoom is a view transform only. It never moves the camera or changes media.
function digitalZoom(host){
  let scale=1,x=0,y=0,drag=null,pinch=null,gesture=0,blockClick=false;
  const clamp=(v,limit)=>Math.max(-limit,Math.min(limit,v));
  const reset=button('',()=>zoom(1,0,0),'zoomReset');
  reset.hidden=true;reset.title='Reset zoom to 100%';
  host.append(reset);
  const active=e=>!e.target.closest('.tileTools,.tilePad,.cardFoot,.zoomReset,.tileLock');
  function zoom(next,left,top,dx=0,dy=0){
    const v=host.querySelector('video');
    if(!v||!Number.isFinite(next))return;
    const r=host.getBoundingClientRect();
    if(!r.width||!r.height)return;
    const target=Math.min(8,Math.max(1,next));
    const factor=target/scale;
    // Account for pillarboxing, letterboxing and display aspect overrides.
    const ratio=v.closest('.correctAspect')?v.offsetWidth/v.offsetHeight:v.videoWidth/v.videoHeight;
    const width=ratio?Math.min(r.width,r.height*ratio):r.width;
    const height=ratio?Math.min(r.height,r.width/ratio):r.height;
    x=clamp(x*factor+(left-r.left-r.width/2)*(1-factor)+dx,Math.max(0,(width*target-r.width)/2));
    y=clamp(y*factor+(top-r.top-r.height/2)*(1-factor)+dy,Math.max(0,(height*target-r.height)/2));
    scale=target;
    host.classList.toggle('magnified',scale>1);
    host.style.setProperty('--pictureZoom','translate('+x+'px,'+y+'px) scale('+scale+')');
    reset.hidden=scale===1;
    reset.textContent=Math.round(100*scale)+'% ↺';
    reset.setAttribute('aria-label','Reset zoom from '+Math.round(100*scale)+'%');
  }
  host.addEventListener('wheel',e=>{
    if(!active(e)||!e.deltaY||e.altKey||e.metaKey)return;
    if(!e.ctrlKey&&scale===1&&host.closest('.stacked')&&e.deltaY>0)return;
    e.preventDefault();
    if(gesture||pinch)return;
    const delta=e.deltaY*(e.deltaMode===1?16:e.deltaMode===2?host.clientHeight:1);
    zoom(scale*Math.exp(-clamp(delta*(e.ctrlKey ? .01 : .002),.55)),e.clientX,e.clientY);
  },{passive:false});
  // Safari emits gesture events for a trackpad pinch. Touch pinches use
  // touch coordinates instead, so a single finger can scroll stacked tiles.
  for(const type of ['gesturestart','gesturechange','gestureend']){
    host.addEventListener(type,e=>{
      if(!active(e))return;
      e.preventDefault();
      if(type==='gestureend'){gesture=0;return;}
      if(pinch||!e.scale)return;
      if(type==='gesturestart'){gesture=e.scale;return;}
      const r=host.getBoundingClientRect();
      if(gesture)zoom(scale*e.scale/gesture,e.clientX??r.left+r.width/2,e.clientY??r.top+r.height/2);
      gesture=e.scale;
    },{passive:false});
  }
  function pair(touches){
    const [a,b]=touches;
    return {x:(a.clientX+b.clientX)/2,y:(a.clientY+b.clientY)/2,
      distance:Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY)};
  }
  host.addEventListener('touchstart',e=>{
    if(e.touches.length!==2||!active(e)||![...e.touches].every(t=>host.contains(t.target)))return;
    e.preventDefault();drag=null;gesture=0;blockClick=true;pinch=pair(e.touches);
  },{passive:false});
  host.addEventListener('touchmove',e=>{
    if(!pinch||e.touches.length!==2)return;
    e.preventDefault();
    const next=pair(e.touches);
    if(pinch.distance)zoom(scale*next.distance/pinch.distance,pinch.x,pinch.y,next.x-pinch.x,next.y-pinch.y);
    pinch=next;
  },{passive:false});
  for(const type of ['touchend','touchcancel'])host.addEventListener(type,()=>{pinch=null;gesture=0;});
  host.addEventListener('pointerdown',e=>{
    if(!e.isPrimary||e.button!==0||!active(e))return;
    blockClick=false;
    if(scale>1)drag={id:e.pointerId,x:e.clientX,y:e.clientY};
  });
  host.addEventListener('pointermove',e=>{
    if(!drag||drag.id!==e.pointerId||pinch)return;
    const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
    if(!blockClick&&Math.hypot(dx,dy)<4)return;
    if(!blockClick&&host.isConnected)host.setPointerCapture(e.pointerId);
    blockClick=true;
    zoom(scale,e.clientX,e.clientY,dx,dy);
    drag.x=e.clientX;drag.y=e.clientY;
  });
  for(const type of ['pointerup','pointercancel','lostpointercapture'])host.addEventListener(type,e=>{
    if(drag?.id===e.pointerId)drag=null;
  });
  host.addEventListener('click',e=>{
    if(blockClick&&e.detail&&active(e)){e.preventDefault();e.stopPropagation();}
  },true);
}
function addLabels(host,c){
  const name=el('span'),time=el('span','','liveClock');
  const labels=div('liveLabels',name),clock=div('liveLabels',time);
  for(const badge of [labels,clock])badge.setAttribute('aria-hidden','true');
  labels.refresh=()=>{
    const prefs=displayPrefs();
    // Retain the previous shared corner until each label has its own setting.
    const a=prefs.nameCorner||prefs.overlayCorner,b=prefs.timeCorner||prefs.overlayCorner;
    const together=prefs.showName&&a===b;
    const parent=together?labels:clock;
    if(time.parentNode!==parent)parent.append(time);
    labels.dataset.corner=a;clock.dataset.corner=b;
    labels.hidden=!prefs.showName;time.hidden=!prefs.showTime;
    clock.hidden=time.hidden||together;
    labels.classList.toggle('opposite',!clock.hidden&&a.split('-')[0]===b.split('-')[0]);
    name.textContent=c.name;
    time.textContent=$('#clock').textContent;
  };
  labels.refresh();host.append(labels,clock);
}
function displayOptions(panel){
  const prefs=displayPrefs(),groups=rotatable();
  panel.append(qualityOptions(),iconLabel('pulse','Playback details',()=>leaveSettings(showStats)));
  gridOptions(panel);panel.append(overlayOptions());
  if(groups.length>=2){
    const form=el('form'),list=div('rotationList');
    for(const m of groups){
      const row=el('label'),box=el('input');box.type='checkbox';box.value=m.id;
      box.checked=!prefs.ids||prefs.ids.includes(m.id);
      row.append(box,el('span',m.name));list.append(row);
    }
    const interval=el('input');interval.type='number';interval.min=10;interval.max=3600;
    interval.required=true;interval.value=prefs.seconds;
    const label=el('label','Switch every (seconds)');label.append(interval);
    const start=el('button',rotation?'Update rotation':'Start rotation','primary');start.type='submit';
    const selected=()=>[...list.querySelectorAll('input:checked')].map(b=>b.value);
    list.onchange=()=>{start.disabled=selected().length<2;};list.onchange();
    form.append(div('',el('strong','Monitor rotation'),el('small','Select at least two monitors.')),list,label,start);
    form.onsubmit=e=>{
      e.preventDefault();if(start.disabled)return;
      leaveSettings(()=>{
        prefs.ids=selected();prefs.seconds=interval.valueAsNumber;saveDisplay();
        startRotation(prefs.ids,prefs.seconds);
      });
    };
    panel.append(form);
  }else panel.append(div('rotationHint',el('strong','Monitor rotation'),
    el('small','Rotation needs two monitors with cameras.')));
  if(rotation)panel.append(button('Stop rotation',()=>leaveSettings(()=>{
    stopRotation();monitorNavigation();
  }),'ghost'));
}
$('#signal').onclose=wakeControls;
function tabs(){
  renderProfile();
  const nav=$('#rooms');nav.replaceChildren();
  const all=navButton('room','Home',()=>navTo('live',''));
  if(view==='live'&&!room)all.setAttribute('aria-current','page');
  const browse=navButton('monitor','Monitors',()=>navTo('monitors',''));
  if(view==='monitors')browse.setAttribute('aria-current','page');
  $('#overview').replaceChildren(all,browse);
  for(const m of homeMonitors()){
    const b=navButton('monitor',m.name,()=>navTo('live',m.id));
    b.title=m.name;
    b.append(el('small',String(m.cameras.length)));
    if(view==='live'&&room===m.id)b.setAttribute('aria-current','page');
    nav.append(b);
  }
  $('#monitorStrip').hidden=view!=='live'||!!room;
  const add=$('#createMonitor');
  add.hidden=!can('monitor_create');add.className='newMonitor';setDockIcon(add,'plus','New monitor');add.append(el('span','New monitor'));
  $('#createMonitor').onclick=()=>monitorEditor();
  const recordings=navButton('archive','Recordings',()=>navTo('recordings',''));
  recordings.hidden=!can('archive');
  if(view==='recordings')recordings.setAttribute('aria-current','page');
  $('#manage').replaceChildren(recordings);
}
function decodeHash(){
  try{
    const h=decodeURIComponent(location.hash.slice(1));
    if(h==='monitors')return ['monitors',''];
    if(/^manual(\/[\w-]+)?$/.test(h))return ['manual',''];
    if(h==='admin/schedules')return ['admin/recording',''];
    if(/^settings(\/(viewing|live|quality|monitors))?$/.test(h)||h==='recordings'||/^admin\/(users|cameras|monitors|storage|alerts|activity|backups|updates|recording|diagnostics)$/.test(h))return [h,''];
    if(h.startsWith('monitor='))return ['live',h.slice(8)];
    if(h.startsWith('room='))return ['live',monitors().find(m=>m.name===h.slice(5))?.id||''];
  }catch{}
  return ['live',''];
}
function leaveMonitor(){
  if(history.state?.monitorParent)history.back();
  else{
    history.replaceState(null,'','#all');
    changePage();
  }
}
function navTo(v,r){
  const hash=v==='live'?(r?'monitor='+encodeURIComponent(r):'all'):v;
  if(location.hash.slice(1)===hash)return;
  if(v==='live'&&r&&!room){
    history.pushState({monitorParent:view},'','#'+hash);
    changePage();
  }else location.hash=hash;
}
function changePage(){
  if(view==='manual'&&decodeHash()[0]==='manual'&&$('#userGuide'))return;
  stopRotation();
  if($('#focus').open)$('#focus').close();
  [view,room]=decodeHash();recordPage=0;note('');render();
}
window.addEventListener('hashchange',changePage);
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
async function refresh(){
  const version=preferenceVersion;
  const updated=await api('/api/status');
  if(state.account&&updated.account?.name!==state.account.name){location.reload();throw Error('Account changed.');}
  for(const id of stills.keys()){
    const c=updated.cameras.find(c=>c.id===id);
    if(!c||c.preview_tag!==cam(id)?.preview_tag||c.host!==cam(id)?.host||c.sub_set!==cam(id)?.sub_set)stills.delete(id);
  }
  const fresh=version===preferenceVersion&&!pendingPreferences;
  if(!fresh)updated.preferences=state.preferences;
  const first=!state.account;
  state=updated;
  if(fresh)syncPreferences(first);
  if(!document.hidden)document.getElementById("browserDiagnostics")?.redraw?.();
  if(!document.hidden&&state.direct&&!$('#focus').open){
    for(const frame of document.querySelectorAll('.pausedCard .standby,.monitorMosaic .standby')){
      const id=frame.dataset.id||frame.closest('.card').dataset.id;
      if(cam(id))requestStill(id,frame);
    }
  }
  if(!generation){startView();[view,room]=decodeHash();}
  document.querySelectorAll('.snapshotButton').forEach(updateSnapshot);
  document.querySelectorAll('.recordButton').forEach(updateRecording);
  const disk=$('#recordingDisk');if(disk)disk.textContent=diskText();
  $('#archiveUsage')?.refresh();
  $('#activeEstimate')?.refresh();
  updateAlerts();
  const panel=$('#healthReport');
  if(panel){
    panel.replaceWith(healthReport());
    for(const row of document.querySelectorAll('.scheduleRow'))row.update();
  }
  const summary=$('#health');
  summary.textContent=state.demo?'SYNTHETIC DEMO':state.problem||'';
  summary.hidden=!summary.textContent;
  summary.classList.toggle('fault',!!state.problem);


  for(const n of document.querySelectorAll('[data-home-status]'))homeStatus(n,cam(n.dataset.homeStatus));
  for(const n of document.querySelectorAll('[data-camera-status]')){
    const c=cam(n.dataset.cameraStatus);if(c){n.textContent=c.status;n.hidden=c.status==='Live only';n.dataset.state=c.status.toLowerCase().replaceAll(' ','-');}
  }
}
function updateAlerts(offline=false){
  updateAlertBadge(offline);
  const alert=$('#recordAlert');
  const issues=state.archive?state.cameras.filter(c=>c.record&&!['Recording','Connecting','Scheduled'].includes(c.status)):[];
  const issue=issues[0];
  const warning=offline?'Recorder connection lost. Retrying…':
    state.alerts?.failed?'Cannot save alert history · Check the system disk':
    state.problem?'Recording paused · '+state.problem:
    state.alerts?.active.length?state.alerts.active[0].message+(state.alerts.active.length>1?' · '+(state.alerts.active.length-1)+' more':''):
    issue?issue.name+' · '+issue.status+(issues.length>1?' · '+(issues.length-1)+' more':''):
    state.interrupted?state.interrupted+' interrupted clip'+(state.interrupted===1?'':'s')+' · Check storage':'';
  if(warning!==alert.textContent)alert.textContent=warning;
  alert.hidden=!warning;
}
function healthReport(){
  const h=state.health,report=div('healthReport');
  report.id='healthReport';
  const selected=state.cameras.filter(c=>c.record);
  const recording=selected.filter(c=>c.status==='Recording').length;
  const waiting=selected.filter(c=>c.status==='Scheduled').length;
  const metric=(name,value)=>div('',el('strong',String(value)),el('small',name));
  report.append(div('recordMetrics',metric('Recording now',recording),metric('Scheduled',waiting),
    metric('Reconnects',h?.reconnects??'–'),metric('Clips recycled',h?.recycled??'–')));
  if(!state.archive)report.append(el('small','Set up storage to start recording.'));
  if(state.problem)report.append(el('small',state.problem,'pending'));
  if(state.interrupted)report.append(el('small',state.interrupted+' interrupted clips','pending'));
  if(h){
    const date=t=>new Date(t*1000).toLocaleString();
    const summary=['Since '+date(h.started)];
    if(h.rss!=null)summary.push(h.rss+' MiB RAM',h.peak+' MiB peak');
    report.append(el('small',summary.join(' · ')));
    if(h.last_retry)report.append(el('small','Last reconnect attempt · '+date(h.last_retry)));
    if(h.last_storage)report.append(el('small',h.last_problem+' · '+date(h.last_storage)));
  }
  return report;
}
function diskText(){
  if(!state.archive)return state.manage_storage?'Live only · Storage not set up':'Live only · No recording disk configured';
  return [state.problem,state.loop?'Loop on':'',gb(state.bytes)+' of '+state.limit+' GiB used',gb(state.free)+' free on disk',state.interrupted?state.interrupted+' interrupted clips':''].filter(Boolean).join(' · ');
}
function clearPlayers(list){for(const p of list.splice(0))p();}
function div(className,...children){const n=el('div',undefined,className);n.append(...children);return n;}
function legacyBuffered(){
  try{return localStorage.getItem('nvr.transport')==='hls';}catch{return false;}
}
function playbackMode(){return displayPrefs().transport;}
// All buffered tiles share a single local library load. Home, playback
// and direct live video can start without downloading or parsing HLS.
let hlsReady;
function loadBufferedPlayer(){
  if(window.Hls)return Promise.resolve();
  if(!hlsReady)hlsReady=new Promise(resolve=>{
    const script=document.createElement('script');
    script.src='/hls.min.js';
    script.onload=()=>resolve();
    script.onerror=()=>{script.remove();hlsReady=null;resolve();};
    document.head.append(script);
  });
  return hlsReady;
}
function aspect(frame,c,quality){
  const value=c[quality+'_aspect']||'auto';
  if(value==='auto')return;
  const [w,h]=value.split(':').map(Number);
  frame.classList.add('correctAspect');
  frame.style.setProperty('--displayRatio',String(w/h));
}
function player(c,quality,owner){
  const v=el('video');v.muted=true;v.autoplay=true;v.playsInline=true;v.preload='auto';
  const status=el('span','Connecting…','feedText'); const box=div('cameraFrame',v,status);
  box.dataset.stream=quality;aspect(box,c,quality);
  const path='/live/'+c.id+'/'+quality+'/index.m3u8';
  let direct=null,hls=null,dead=false,waiting=0,timer=null;
  const pauseNotice=(message)=>{status.textContent=message;status.hidden=false;};
  v.addEventListener('playing',()=>{status.hidden=true;waiting=0;stalled=0;bufferedSince=0;});
  let last=performance.now(),intentional=false;
  v.addEventListener('timeupdate',()=>{last=performance.now();if(!v.paused&&v.readyState>=3)status.hidden=true;});
  // Brief decoder waits and catch-up seeks are normal. Keep the last
  // picture visible until the player actually needs to reconnect.
  v.addEventListener('play',()=>{v.dataset.paused='no';intentional=false;last=performance.now();});
  v.addEventListener('pause',()=>{intentional=v.dataset.paused==='yes';if(intentional)pauseNotice('Paused');});
  let stalled=0,hidden=false,frames=null,bufferedSince=0;
  const resume=()=>{
    hidden=document.hidden;
    if(bufferedSince)bufferedSince=performance.now();
    last=performance.now();
    if(!hidden&&!dead&&!direct&&!intentional&&v.dataset.paused!=='yes'&&v.paused&&(v.currentSrc||frames))
      v.play().catch(()=>{});
  };
  document.addEventListener('visibilitychange',resume);
  const watchdog=setInterval(()=>{
    if(dead||document.hidden||hidden||frames||direct||intentional||v.dataset.paused==='yes')return;
    const r=box.getBoundingClientRect();
    if(r.bottom<0||r.top>innerHeight){last=performance.now();if(bufferedSince)bufferedSince=last;return;}
    if(bufferedSince&&performance.now()-bufferedSince>17000){
      browserLog.capture('Buffered playback stalled',{detail:'startupTimeout'});
      compatibility();return;
    }
    if(v.currentSrc&&performance.now()-last>18000){
      if(!document.hidden)browserLog.capture('Buffered playback stalled',{detail:'progressTimeout'});
      last=performance.now();
      if(++stalled>=2){compatibility();return;}
      pauseNotice('Video interrupted · Reconnecting…');retry();
    }
  },3000);
  const teardown=()=>{if(direct){direct();direct=null;}if(hls){hls.destroy();hls=null;}v.pause();v.removeAttribute('src');v.load();};
  async function compatibility(){
    if(dead||frames)return;
    frames=new AbortController();clearTimeout(timer);finishReport?.();teardown();
    v.dataset.transport='jpeg';v.muted=true;v.controls=false;
    box.classList.remove('correctAspect');aspect(box,c,c.sub_set?'sub':'main');
    box.classList.add('compatFeed');
    v.dispatchEvent(new Event('compatibility'));
    pauseNotice('Connecting in compatibility mode…');
    const canvas=document.createElement('canvas'),ctx=canvas.getContext('2d');
    let stream,lastImage=performance.now();
    async function draw(){
      if(dead)return;
      let delay=500;
      if(!document.hidden&&v.dataset.paused!=='yes'){
        try{
          const r=await fetch('/live/'+c.id+'/compat.jpg',{signal:frames.signal,cache:'no-store'});
          if(r.status!==200)throw Error();
          const bitmap=await createImageBitmap(await r.blob());
          if(dead){bitmap.close();return;}
          if(!stream){canvas.width=bitmap.width;canvas.height=bitmap.height;}
          ctx.drawImage(bitmap,0,0,canvas.width,canvas.height);bitmap.close();
          if(!stream){
            stream=canvas.captureStream(4);v.srcObject=stream;
            if(v.dataset.paused!=='yes')v.play().catch(()=>pauseNotice('Tap Play to start'));
          }
          if(!v.paused)status.hidden=true;
          lastImage=performance.now();delay=245;
        }catch{if(performance.now()-lastImage>4000)pauseNotice('No new images · Reconnecting…');}
      }
      if(!dead)timer=setTimeout(draw,delay);
    }
    draw();
  }
  const retry=()=>{if(!dead&&!frames){teardown();clearTimeout(timer);timer=setTimeout(start,2500);}};
  v.addEventListener('error',()=>{if(direct||dead||frames)return;pauseNotice('Reconnecting…');retry();});
  async function start(){
    if(dead||frames)return;
    try{
      const library=loadBufferedPlayer();
      const r=await fetch(path,{cache:'no-store'});
      if(dead||frames)return;
      if(!r.ok){waiting++;if(waiting===5)browserLog.capture('Playlist unavailable',{code:r.status});pauseNotice(waiting>4?'No video yet. Check the stream URL and camera.':'Connecting…');timer=setTimeout(start,waiting<3?260:2200);return;}
      // With just one segment, a reload on the exact keyframe boundary
      // can arrive before FFmpeg publishes the next one. Give it a head start.
      const playlist=await r.text();
      if(playlist.split('#EXTINF:').length===2)await new Promise(resolve=>setTimeout(resolve,300));
      await library;
      if(dead||frames)return;
      if(window.Hls&&Hls.isSupported()){
        hls=new Hls({enableWorker:true,liveSyncDurationCount:2,liveMaxLatencyDurationCount:4,maxBufferLength:8});
        hls.on(Hls.Events.ERROR,(_e,d)=>{if(d.fatal&&!dead){browserLog.capture('Buffered playback failed',{detail:browserLog.playerDetail(d)});pauseNotice('Reconnecting…');retry();}});
        hls.on(Hls.Events.MANIFEST_PARSED,()=>{if(v.dataset.paused!=='yes')v.play().catch(()=>{if(!dead)pauseNotice('Tap Play to start');});});
        hls.loadSource(path.replace('index.m3u8','master.m3u8'));hls.attachMedia(v);
      }else if(v.canPlayType('application/vnd.apple.mpegurl')){
        v.src=path;if(v.dataset.paused!=='yes')v.play().catch(()=>{if(!dead)pauseNotice('Tap Play to start');});
      }else if(!window.Hls){
        pauseNotice('Retrying buffered playback…');timer=setTimeout(start,2500);
      }else compatibility();
    }catch{if(!dead&&!frames){pauseNotice('Reconnecting…');timer=setTimeout(start,2500);}}
  }
  v.controls=(owner===focusPlayers);
  status.addEventListener('click',()=>v.play().catch(()=>{}));
  let finishReport;
  box.dispose=()=>{if(dead)return;dead=true;finishReport?.();document.removeEventListener('visibilitychange',resume);
    frames?.abort();v.srcObject?.getTracks().forEach(t=>t.stop());v.srcObject=null;clearTimeout(timer);clearInterval(watchdog);teardown();};
  owner.push(box.dispose);
  const buffered=(reason=0)=>{
    direct=null;
    if(dead)return;
    if(v.dataset.transport==='direct'){
      if(!document.hidden)finishReport=browserLog.fallback(v,reason);
      pauseNotice('Trying buffered playback…');
    }
    last=bufferedSince=performance.now();v.dataset.transport='hls';v.autoplay=v.dataset.paused!=='yes';
    start();
  };
  if(playbackMode()==='jpeg')compatibility();
  else if(state.direct&&window.MediaSource&&typeof DirectLive!=='undefined'&&playbackMode()==='direct'){
    const capped=!!c[quality+'_fps'];
    const smooth=quality==='main'&&c.smooth&&!capped&&!c.transcode;
    direct=DirectLive.attach(v,c.id+'.'+quality,buffered,capped,smooth);
  }else buffered();
  return box;
}
function page(eyebrow,title,subtitle,actions=[]){
  $('.pageHead .archiveTypes')?.remove();
  $('#pageSubtitle').removeAttribute('aria-label');
  $('#eyebrow').textContent=eyebrow;$('#eyebrow').hidden=!eyebrow;$('#pageTitle').textContent=title;$('#pageSubtitle').textContent=subtitle;
  $('#pageActions').replaceChildren(...actions); $('#content').replaceChildren();
}
function monitorNavigation(monitor=true){
  const back=$('#monitorBack');back.hidden=!monitor;
  back.replaceChildren();
  if(monitor){
    const exit=iconLabel('back','Back',leaveMonitor,'backNav');
    exit.title=history.state?.monitorParent==='monitors'?'Back to Monitors':history.state?.monitorParent&&history.state.monitorParent!=='live'?'Back to Settings':'Back to all cameras';
    back.append(exit);
    if(rotation){
      const stop=iconLabel('stop','Stop rotation',()=>{stopRotation();monitorNavigation();},'backNav');
      const next=iconLabel('next','Next monitor',advanceMonitor,'backNav');
      stop.title='Stop rotation';next.title='Next monitor';
      back.append(stop,next);
    }
    const settings=iconLabel('settings','Monitor settings',()=>monitorEditor(selectedMonitor(),true),'backNav');
    settings.title='Monitor settings';
    const layout=layoutButton(room,stack=>{
      const grid=$('.cameraGrid');
      if(grid){grid.classList.toggle('stacked',stack&&grid.childElementCount>1);if(!stack)grid.scrollTop=0;arrangeMonitor(grid);}
    });
    layout.hidden=selectedMonitor().cameras.length<2;
    const full=dockButton('expand','Full screen',async()=>{
      try{
        if(document.fullscreenElement)await document.exitFullscreen();
        else await document.documentElement.requestFullscreen();
      }catch{note('Full screen is unavailable in this browser.');}
    });
    full.id='monitorFull';full.hidden=!document.documentElement.requestFullscreen||document.fullscreenEnabled===false;
    back.append(layout,full,settings);
    refreshFull();

  }
}
function refreshFull(){
  const b=$('#monitorFull');if(!b)return;
  b.title=document.fullscreenElement?'Exit full screen':'Full screen';
  setDockIcon(b,document.fullscreenElement?'shrink':'expand',b.title);
}
document.addEventListener('fullscreenchange',refreshFull);
let renderedConfig='';
function configSignature(){
  return JSON.stringify([view==='admin/recording'?state.cameras.map(c=>c.schedule):null,state.account,view==='live'&&!room?state.preferences?.homeOrder:null,state.monitor_custom,state.target,state.archive,state.loop,state.clip_seconds,state.destinations,homeMonitors(),view==='monitors'?[state.preferences?.galleryOrder,state.preferences?.grids,state.preferences?.featured]:null,state.cameras.map(c=>[c.id,c.name,c.preview_tag,c.sub_set,c.audio,c.transcode,c.sub_fps,c.main_fps,c.sub_aspect,c.main_aspect,c.smooth,c.ptz_axes])]);
}
async function showManual(){
  page('','User manual','',[]);
  const host=div('manualPage');
  host.id='userGuide';
  $('#content').append(host);
  const root=host.attachShadow({mode:'open'});
  const style=el('link');style.rel='stylesheet';style.href='/manual.css';
  const ready=new Promise((ok,fail)=>{style.onload=ok;style.onerror=fail;});
  root.append(style);
  try{
    const [response]=await Promise.all([fetch('/manual'),import('/manual.js'),ready]);
    if(!response.ok)throw Error();
    const source=new DOMParser().parseFromString(await response.text(),'text/html');
    if(!host.isConnected)return;
    if(response.redirected&&new URL(response.url).pathname==='/login'){location.replace('/login');return;}
    if(!source.querySelector('#chapters'))throw Error();
    const book=div('book');
    book.append(...source.body.children);
    root.append(book);
    const cancel=new AbortController();
    disposePlayback=()=>{cancel.abort();document.title='Couch Pups NVR';};
    window.setupManual(root,book,cancel.signal);
  }catch{
    if(host.isConnected)host.replaceWith(button('Retry loading manual',showManual,'ghost'));
  }
}
function render(){
  for(const item of stills.values())item.frames.clear();
  renderedConfig=configSignature();
  disposePlayback?.();disposePlayback=null;generation++;clearPlayers(gridPlayers);
  if(managing()&&!admin()){view='settings';history.replaceState(null,'','#settings');}
  if(!can('archive')&&view==='recordings'){view='live';history.replaceState(null,'','#all');}
  document.body.dataset.view=view;
  const group=selectedMonitor();
  if(room&&!group){room='';history.replaceState(null,'','#all');}
  tabs();
  const monitor=view==='live'&&!!group?.cameras.length;
  document.body.classList.toggle('monitor-mode',monitor);
  wakeControls();
  if(!monitor&&rotation)stopRotation();
  monitorNavigation(monitor);
  if(document.fullscreenElement&&!monitor)document.exitFullscreen?.().catch(()=>{});
  if(view==='manual')return showManual();
  if(view==='monitors')return monitorGallery();
  if(personalView()||managing())return settings();
  if(view==='recordings')return recordings(generation);
  const cs=group?group.cameras.map(cam).filter(Boolean):homeCameras();
  const action=group&&room!=='wall'?iconLabel('edit','Edit monitor',()=>monitorEditor(group)):
    iconLabel('plus','Add camera',()=>editor(),'primary');
  action.hidden=group&&room!=='wall'?!manageExisting():!admin();
  const homeActions=[];
  if(!group&&cs.length){
    const layout=layoutButton('home',stack=>$('.cameraGrid')?.classList.toggle('homeStack',stack));
    layout.hidden=cs.length<2;
    homeActions.push(layout,orderButton('home',cs.length));
  }
  page('',group?.name||'All cameras',String(cs.length),[...homeActions,action]);
  $('#pageSubtitle').setAttribute('aria-label',cameraCount(cs.length));
  if(!cs.length){
    $('#content').append(div('empty',el('strong',group?'No cameras selected':'No cameras yet'),
      el('p',group?'Choose cameras to show on this monitor.':admin()?'Add a camera to start live viewing.':'Ask an administrator for camera access.')));
    return;
  }
  const grid=div('cameraGrid '+(cs.length===1?'one':cs.length<=4?'two':cs.length===8?'four':cs.length<=9?'three':'four'));
  if(monitor)grid.classList.toggle('stacked',cs.length>1&&useStack(room));
  else grid.classList.toggle('homeStack',useStack('home'));
  for(const c of cs)grid.append(tile(c,monitor));
  $('#content').append(grid);
  if(monitor)arrangeMonitor(grid);
  else tileZoom(grid,'tileSize');
  if(monitor&&monitorMode(room)==='auto'&&grid.querySelector('video'))adaptiveGrid(grid);
  updateLive();
}
function monitorGallery(){
  const groups=galleryMonitors(),actions=[];
  if(state.account&&groups.length)actions.push(orderButton('gallery',groups.length));
  if(can('monitor_create'))actions.push(iconLabel('plus','New monitor',()=>monitorEditor(),'primary'));
  page('','Monitors',String(groups.length),actions);
  if(!groups.length){
    $('#content').append(div('empty',el('strong','No monitors yet'),
      el('p',can('monitor_create')?'Choose New monitor to group cameras.':'No monitors are available for your cameras.')));
    return;
  }
  const gallery=div('monitorGallery');
  gallery.dataset.compact=displayPrefs().layouts.gallery||'stack';
  $('#content').append(gallery);
  tileZoom(gallery,'gallerySize');
  for(const m of groups){
    const cameras=m.cameras.map(cam).filter(Boolean);
    const open=button('',()=>navTo('live',m.id),'monitorCard');
    open.setAttribute('aria-label','Open '+m.name);
    const grid=div('monitorMosaic');
    grid.setAttribute('aria-hidden','true');
    const cols=cameras.length<=2?Math.max(1,cameras.length):cameras.length<=4?2:cameras.length<=9&&cameras.length!==8?3:4;
    grid.style.gridTemplateColumns='repeat('+cols+',minmax(0,1fr))';
    grid.style.gridTemplateRows='repeat('+Math.max(1,Math.ceil(cameras.length/cols))+',minmax(0,1fr))';
    for(const c of cameras){
      const tile=div('cameraFrame standby',el('small','No preview'));
      tile.dataset.id=c.id;tile.title=c.name;
      aspect(tile,c,c.sub_set?'sub':'main');
      grid.append(tile);
      if(state.direct)requestStill(c.id,tile);
    }
    if(cameras.length>=2&&gridMode(m.id)!=='equal')
      placeGrid(grid,[...grid.children],gridMode(m.id),displayPrefs().featured[m.id]);
    if(!cameras.length)grid.append(el('small','No cameras'));
    const caption=div('monitorCaption',div('',el('strong',m.name),el('small',cameraCount(cameras.length))),
      dockButton('right','Open',null).firstChild);
    open.append(grid,caption);
    if(cameras.length)open.append(el('span','Stills','mosaicTime'));
    gallery.append(open);
  }
}
function activeTiles(){
  return [...document.querySelectorAll('.cameraGrid .card')].map(card=>{
    const v=card.querySelector('video');
    return {v,name:card.querySelector('.cardMeta strong').textContent,
      playing:!!v&&!v.paused&&v.readyState>=3&&!v.error};
  });
}
let samples=new WeakMap();
function frameRate(v){
  if(!v.getVideoPlaybackQuality)return '';
  const q=v.getVideoPlaybackQuality(),frames=q.totalVideoFrames-q.droppedVideoFrames;
  const last=samples.get(v),now=performance.now();
  if(!last||frames<last.frames||q.droppedVideoFrames<last.initialDropped){
    samples.set(v,{time:now,frames,initialTotal:q.totalVideoFrames,initialDropped:q.droppedVideoFrames});
    return '';
  }
  if(now-last.time>=1200){
    last.fps=Math.round((frames-last.frames)*1000/(now-last.time));
    last.time=now;last.frames=frames;
  }
  const total=q.totalVideoFrames-last.initialTotal;
  const dropped=q.droppedVideoFrames-last.initialDropped;
  const rate=last.fps==null?'':' · '+last.fps+' fps shown';
  return rate+(total>0?' · '+(100*dropped/total).toFixed(1)+'% dropped':'');
}
function updateLive(){
  if($('#focus').open)return;
  if($('#signal').open){
    const rows=activeTiles().map(({v,name,playing})=>{
      if(!v)return div('row',el('strong',name),el('small','Paused'));
      const seconds=v.buffered.length?Math.max(0,v.buffered.end(v.buffered.length-1)-v.currentTime):0;
      const status=!playing?'Waiting':v.dataset.transport==='direct'?'Low delay':'Buffered HLS';
      const delay=Number(v.dataset.lag);
      const measured=playing&&!v.seeking&&Number.isFinite(delay)&&delay>=0;
      const value=measured?'~'+(delay/1000).toFixed(2)+' s delay':seconds.toFixed(2)+' s';
      const detail=measured?seconds.toFixed(2)+' s buffer':'Buffer';
      return div('row',div('',el('strong',name),el('small',status+frameRate(v))),
        div('reading',el('strong',value),el('small',detail)));
    });
    $('#stats').replaceChildren(...rows);
  }
}
function showStats(){samples=new WeakMap();$('#signal').showModal();updateLive();}
$('#signalClose').onclick=()=>$('#signal').close();
$('#catchUp').onclick=()=>{
  $('#signal').close();render();
};
setInterval(updateLive,1000);
// Keep room for live requests, even when Home contains 16 cameras.
const stills=new Map(),stillQueue=[];
let fetchingStills=0;
function paintStill(item){
  for(const frame of item.frames)paintFrame(item,frame);
}
function paintFrame(item,frame){
  if(!frame||!item.blob||frame.dataset.stamp===String(item.time))return;
  const image=el('img');image.alt='';
  const blob=item.blob,url=URL.createObjectURL(blob);
  image.src=url;
  image.decode().then(()=>{
    if(!frame.isConnected||!item.frames.has(frame)||item.blob!==blob)return;
    const time=new Date(item.time);
    const old=time.toDateString()!==new Date().toDateString();
    const date=old?time.toLocaleDateString([],{month:'short',day:'numeric'})+' · ':'Still · ';
    const stamp=el('time',date+time.toLocaleTimeString([],{hour:'numeric',minute:'2-digit'}),'stillStamp');
    stamp.title=time.toLocaleString();stamp.dateTime=time.toISOString();
    const mosaic=frame.closest('.monitorMosaic');
    frame.dataset.stamp=String(item.time);
    if(mosaic){
      frame.replaceChildren(image);
      frame.title=cam(item.id).name+' · '+stamp.title;
      const times=[...mosaic.children].map(n=>Number(n.dataset.stamp)).filter(Boolean);
      const oldest=new Date(Math.min(...times)),label=mosaic.parentNode.querySelector('.mosaicTime');
      const when=oldest.toDateString()===new Date().toDateString()?'':oldest.toLocaleDateString([],{month:'short',day:'numeric'})+' · ';
      label.textContent='Stills · '+when+oldest.toLocaleTimeString([],{hour:'numeric',minute:'2-digit'});
      label.title='Oldest preview · '+oldest.toLocaleString();
    }else frame.replaceChildren(image,stamp);
  }).catch(()=>{}).finally(()=>URL.revokeObjectURL(url));
}
function requestStill(id,frame){
  let item=stills.get(id);
  if(!item){item={id,due:0,frames:new Set()};stills.set(id,item);}
  item.frames.add(frame);paintFrame(item,frame);
  if(item.pending||performance.now()<item.due)return;
  item.pending=true;
  if(!item.blob&&!item.checked){
    item.checked=true;
    readStill(item,true).finally(()=>{
      item.pending=false;
      const active=[...item.frames].find(n=>n.isConnected);
      if(active&&stills.get(id)===item&&performance.now()>=item.due)
        requestStill(id,active);
    });
    return;
  }
  stillQueue.push(item);queueMicrotask(nextStill);
}
async function readStill(item,cached){
  try{
    const response=await fetch('/preview/'+item.id+'.jpg'+(cached?'?cached=1':''),{cache:'no-store'});
    if(response.status!==200)return;
    const blob=await response.blob();
    if(stills.get(item.id)!==item)return;
    item.blob=blob;
    item.time=Number(response.headers.get('X-Preview-Time'))*1000||Date.now();
    const age=(Date.parse(response.headers.get('Date'))||Date.now())-item.time;
    const remaining=3600000-Math.max(0,age);
    item.due=cached&&remaining<=0?0:performance.now()+Math.max(60000,remaining);
    paintStill(item);
  }catch{/* Keep the timestamped frame when the camera is offline. */}
}
async function nextStill(){
  if(fetchingStills>=2)return;
  while(stillQueue.length){
    const item=stillQueue.shift();
    if(![...item.frames].some(n=>n.isConnected)||stills.get(item.id)!==item){item.pending=false;continue;}
    fetchingStills++;
    item.due=performance.now()+60000;
    try{await readStill(item,false);}
    finally{fetchingStills--;item.pending=false;}
  }
}
function homeStatus(label,c){
  const status=c?.status||'Unknown', idle=['Off','Live only','Scheduled'].includes(status);
  const link=c?.connection||'Checking';
  const value=idle?(status==='Scheduled'&&link==='Connected'?'Scheduled':link):status;
  label.textContent=value==='Recording'&&c?.event_only?'Event recording':value;
  label.closest('.card').dataset.health=({Recording:'record',Connected:'live',Disconnected:'disconnected',Scheduled:'scheduled',
    Checking:'checking',Connecting:'checking',Unknown:'checking'})[value]||'issue';
  const hint=idle?'Camera connection · '+link+' · '+(status==='Scheduled'?'Outside recording window':'Recording off'):value;
  label.title=c?.host?c.host+' · '+hint:hint;
}
function tile(c,monitor){
  let q=monitor?monitorQuality(c,selectedMonitor().cameras.length):null;
  const detail=el('small');
  let f=monitor?player(c,q,gridPlayers):div('cameraFrame standby');
  let v=f.querySelector('video');
  const dimensions=()=>{
    const limit=c[q+'_fps'];
    if(v.videoWidth&&v.videoHeight)f.style.setProperty('--videoRatio',v.videoWidth+'/'+v.videoHeight);
    detail.textContent=v.videoWidth?v.videoWidth+' × '+v.videoHeight+(limit?' · '+limit+' fps max':''):'';};

  const open=button('',()=>openFocus(cam(c.id)||c),'cardOpen');
  open.setAttribute('aria-label','Open '+c.name);
  const name=el('strong',c.name);
  name.title=c.name;
  const footer=div('cardFoot',div('cardMeta',name,detail));
  const card=div('card',f,open,footer);
  const tools=div('tileTools');
  const dot=el('span',undefined,'streamDot');dot.setAttribute('aria-hidden','true');
  if(monitor)footer.prepend(dot);
  function observeVideo(){
    const video=v;
    for(const event of ['loadedmetadata','resize','playing'])video.addEventListener(event,dimensions);
    for(const e of ['playing','error','pause','emptied']){
      video.addEventListener(e,()=>{
        if(video===v)card.classList.toggle('playing',e==='playing'||(!v.paused&&v.readyState>=3));
      });
    }
  }
  if(v)observeVideo();
  if(!monitor){
    card.classList.add('pausedCard');
    if(state.direct)requestStill(c.id,f);
    aspect(f,c,c.sub_set?'sub':'main');
    detail.dataset.homeStatus=c.id;
    homeStatus(detail,c);
    open.classList.add('openStill');open.title='Open single camera';
  }
  card.dataset.id=c.id;
  const editButton=dockButton('settings','Edit '+c.name,()=>editor(cam(c.id)));
  editButton.hidden=!admin();editButton.title='Camera settings';
  if(!monitor){
    footer.append(editButton);
    return card;
  }
  addLabels(card,c);digitalZoom(card);
  card.dataset.stream=q;
  {
    const controls=div('tileControls');
    const toggle=dockButton('more','Controls for '+c.name,()=>card.showTools(!card.classList.contains('toolsOpen')));
    toggle.classList.add('toolsToggle');
    toggle.setAttribute('aria-expanded','false');
    card.showTools=on=>{
      card.classList.toggle('toolsOpen',on);
      toggle.setAttribute('aria-expanded',String(on));
      if(on)discover();
    };
    const play=dockButton('pause','Pause '+c.name,()=>{
      card.cancelSwitch?.();
      if(v.dataset.paused==='yes'){
        v.dataset.paused='no';v.play().catch(()=>{v.dataset.paused='yes';});
      }else{v.dataset.paused='yes';v.autoplay=false;v.pause();}
      const paused=v.dataset.paused==='yes';
      setDockIcon(play,paused?'play':'pause',(paused?'Play ':'Pause ')+c.name);
      play.title=paused?'Play':'Pause';
    });
    play.title='Pause';
    const mute=dockButton('mute','Unmute '+c.name,()=>{
      v.muted=!v.muted;saveLiveSound(c.id,!v.muted);
      setDockIcon(mute,v.muted?'mute':'sound',(v.muted?'Unmute ':'Mute ')+c.name);
      mute.title=v.muted?'Unmute':'Mute';
    });
    mute.title='Unmute';restoreLiveSound(v,c,mute);
    const checkAudio=()=>{mute.hidden=v.dataset.transport==='jpeg';};
    v.addEventListener('compatibility',checkAudio);checkAudio();
    if(c.sub_set){
      let cancel=null;
      card.cancelSwitch=()=>cancel?.();
      card.switchStream=(target,done)=>{
        // Keep the current player visible and audible until the new one plays.
        const next=player(c,target,gridPlayers),video=next.querySelector('video');
        next.classList.add('warming');
        card.append(next);
        function retire(box){
          const index=gridPlayers.indexOf(box.dispose);
          if(index>=0)gridPlayers.splice(index,1);
          box.dispose();box.remove();
        }
        const timeout=setTimeout(()=>cancel?.(),12000);
        function finish(ok){
          if(!cancel)return;
          cancel=null;
          clearTimeout(timeout);
          if(!ok||!card.isConnected||v.dataset.paused==='yes'||monitorMode(room)!=='auto'||$('#focus').open){
            retire(next);done(false);return;
          }
          const prior=f,muted=v.muted;
          v.muted=true;
          q=target;f=next;v=video;
          card.dataset.stream=q;
          prior.before(next);next.classList.remove('warming');
          observeVideo();dimensions();
          card.classList.add('playing');
          retire(prior);
          if(!muted){
            v.muted=false;
            video.play().catch(()=>{
              if(v!==video||v.dataset.paused==='yes')return;
              v.muted=true;v.play().catch(()=>{});
              setDockIcon(mute,'mute','Unmute '+c.name);mute.title='Unmute';
            });
          }
          done(true);
        }
        cancel=()=>finish(false);
        video.addEventListener('playing',()=>finish(true),{once:true});
      };
    }

    const message=el('span',undefined,'tileNotice');message.hidden=true;
    message.setAttribute('role','status');
    const shot=snapshotButton(()=>v,c,'Snapshot of '+c.name,msg=>{
      message.textContent=msg;message.hidden=!msg;
    });
    const ptz=button('PTZ',null,'ptzToggle dockButton');
    ptzState(ptz,false,'PTZ for '+c.name);
    let pending=false;
    function discover(){
      if(!c.onvif||pending||!ptz.disabled||!card.isConnected)return;
      pending=true;
      inspectPtz(c).then(info=>{
        if(!card.isConnected||!info.profiles.some(p=>p.ptz))return;
        ptzState(ptz,true,'PTZ for '+c.name);
        ptz.onclick=()=>showTilePad(c,ptz,info);
      }).catch(()=>{}).finally(()=>{pending=false;});
    }
    card.addEventListener('pointerenter',discover);
    card.addEventListener('focusin',discover);
    card.addEventListener('pointerleave',e=>{
      if(e.pointerType==='mouse')card.showTools(false);
    });
    card.addEventListener('focusout',e=>{
      if(!card.contains(e.relatedTarget))card.showTools(false);
    });
    controls.append(play,...(c.audio?[mute]:[]),shot);
    controls.append(recordButton(c,msg=>{message.textContent=msg;message.hidden=!msg;}),ptz,editButton);
    tools.append(controls);
    tools.setAttribute('role','group');tools.setAttribute('aria-label',c.name+' controls');
    footer.append(toggle);
    card.append(tools,message);
  }
  return card;
}
document.addEventListener('keydown',e=>{if(e.key==='Escape'&&document.body.classList.contains('monitor-mode')&&!document.querySelector('dialog[open]')&&!document.fullscreenElement)leaveMonitor();});
function closeFocus(){document.body.classList.remove('watch-mode');clearPlayers(focusPlayers);$('#focusBody').replaceChildren();wakeControls();}
$('#focus').addEventListener('close',()=>{
  closeFocus();
  if(view==='live'&&!gridPlayers.length){
    render();
    document.querySelector('.card[data-id="'+$('#focus').dataset.camera+'"] .cardOpen')?.focus({preventScroll:true});
  }
});
$('#focusClose').onclick=()=>$('#focus').close();
function togglePtz(button,panel){
  panel.hidden=!panel.hidden;
  button.setAttribute('aria-expanded',String(!panel.hidden));
}
const dockIcons={
  bell:'M5 10a7 7 0 0 1 14 0v4l2 4H3l2-4zM10 21h4',
  stack:'M3 3h18v7H3zM3 14h18v7H3z',
  shrink:'M8 3v5H3m13-5v5h5M8 21v-5H3m13 5v-5h5',
  trim:'M6 4a3 3 0 1 0 0 6 3 3 0 1 0 0-6Zm0 10a3 3 0 1 0 0 6 3 3 0 1 0 0-6ZM8 9l12 10M8 15 20 5',
  record:'M12 4a8 8 0 1 0 0 16 8 8 0 1 0 0-16Z',
  download:'M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5',
  previous:'M5 5v14m14-14L9 12l10 7z',next:'M19 5v14M5 5l10 7-10 7z',
  latest:'M12 4a8 8 0 1 0 0 16 8 8 0 1 0 0-16ZM12 7v5l4 2',
  single:'M3 4h18v16H3z',
  people:'M15 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2M12 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0M16 4a3.5 3.5 0 0 1 0 7m2 4q4 0 4 6',
  shield:'M12 3l8 3v6q0 6-8 10-8-4-8-10V6zM8 12l3 3 5-6',
  logout:'M9 4H5a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h4M10 12h11m-5-5 5 5-5 5',
  sort:'M3 6h10M3 12h8M3 18h5M18 4v16m-4-4 4 4 4-4',
  close:'m6 6 12 12M18 6 6 18',
  more:'M5 12h.1m6.9 0h.1m6.9 0h.1',
  unlock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 7.8-1.25M12 14v3',
  lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3M12 14v3',
  filter:'M3 4h18l-7 8v6l-4 2v-8z',
  person:'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0ZM4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2z',
  vehicle:'M3 11l2-6h14l2 6v7H3zm0 0h18M6 14h2m8 0h2M5 18v2m14-2v2',
  parcel:'M2 7l10-5 10 5v11l-10 5-10-5zM2 7l10 5 10-5M12 12v11M7 5l10 5',
  crossing:'M12 2v4m0 4v4m0 4v4M2 12h20m-6-6 6 6-6 6',
  pulse:'M2 12h5l4-9 4 18 3-9h4',
  monitor:'M3 4h18v13H3zM8 21h8M12 17v4',
  edit:'M14 5l5 5M4 20l5-1L21 7l-5-5L4 14z',
  stop:'M6 6h12v12H6z',
  book:'M12 6Q8 3 2 5v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
  star:'m12 2 3 6.5 7 1-5 5 1.2 7L12 18l-6.2 3.5L7 14.5l-5-5 7-1Z',
  heart:'M12 21 3 12C-2 5 7 0 12 7c5-7 14-2 9 5Z',
  paw:'M8 14q4-7 8 0l2 3q2 5-4 3h-4q-6 2-4-3ZM4 8a1.6 2 0 1 0 .1 0M9 3a1.6 2 0 1 0 .1 0M15 3a1.6 2 0 1 0 .1 0M20 8a1.6 2 0 1 0 .1 0',
  preset:'M6 3h12v18l-6-4-6 4z',
  check:'M4 12l5 5L20 6',
  camera:'M3 6h13v12H3zM16 10l5-3v10l-5-3',
  trash:'M4 6h16m-14 0 1 15h10l1-15M9 6V3h6v3M10 10v7M14 10v7',

  back:'M19 12H5m6 6-6-6 6-6',
  grid:'M3 3h7v7H3zm11 0h7v7h-7zM3 14h7v7H3zm11 0h7v7h-7z',
  room:'M3 10 12 3l9 7v11H3zm6 11v-7h6v7',
  archive:'M4 3h16v5H4zm1 5v13h14V8m-9 4h4',
  settings:'M4 7h16M4 12h16M4 17h16M9 5v4m6 1v4m-5 1v4',
  enter:'M8 16l8-8M9 8h7v7',
  play:'M8 5.5 18 12 8 18.5z',
  pause:'M9 5v14m6-14v14',
  mute:'M11 5 6 9H3v6h3l5 4zm5 4 5 6m0-6-5 6',
  sound:'M11 5 6 9H3v6h3l5 4zm5 4a5 5 0 0 1 0 6m3-9a9 9 0 0 1 0 12',
  snapshot:'M4 7h4l2-3h4l2 3h4a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V9a2 2 0 0 1 2-2zm11.5 6.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0z',
  expand:'M8 3H3v5m13-5h5v5M3 16v5h5m13-5v5h-5',
  focus:'M9 3H3v6m12-6h6v6M3 15v6h6m12-6v6h-6m-6-9h6m-3-3v6',
  left:'m14 6-6 6 6 6',right:'m10 6 6 6-6 6',up:'m6 14 6-6 6 6',down:'m6 10 6 6 6-6',
  plus:'M5 12h14m-7-7v14',minus:'M5 12h14',reset:'M4 11a8 8 0 1 1 2 6M4 5v6h6'
};
function setDockIcon(b,key,label){
  if(key==='mute'||key==='sound'){
    b.classList.toggle('muted',key==='mute');
    b.setAttribute('aria-pressed',String(key==='mute'));
  }
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  svg.setAttribute('viewBox','0 0 24 24');svg.setAttribute('aria-hidden','true');
  const path=document.createElementNS('http://www.w3.org/2000/svg','path');
  path.setAttribute('d',dockIcons[key]);svg.append(path);b.replaceChildren(svg);
  b.setAttribute('aria-label',label);b.dataset.tip=label;
}
function dockButton(icon,label,action){
  const b=button('',action,'dockButton');setDockIcon(b,icon,label);return b;
}
// Require a press and release on the same backdrop. A drag that starts
// inside a form (or ends there) must never dismiss it or its parent.
let backdrop=null;
function outsideDialog(e){
  const modal=e.target;
  if(!(modal instanceof HTMLDialogElement)||!modal.open||modal===updateDialog)return null;
  const rect=modal.getBoundingClientRect();
  return e.clientX<rect.left||e.clientX>rect.right||e.clientY<rect.top||e.clientY>rect.bottom?modal:null;
}
document.addEventListener('pointerdown',e=>{
  backdrop=e.button===0?outsideDialog(e):null;
  if(!e.target.closest('#dockPtz,[aria-controls="dockPtz"]')&&$('#dockPtz')&&!$('#dockPtz').hidden){
    $('#dockPtz').hidden=true;$('[aria-controls="dockPtz"]').setAttribute('aria-expanded','false');
  }
  for(const tile of document.querySelectorAll('.toolsOpen'))if(!tile.contains(e.target))tile.showTools(false);
},true);
document.addEventListener('pointercancel',()=>{backdrop=null;},true);
document.addEventListener('click',e=>{
  const target=backdrop;backdrop=null;
  if(target&&target===outsideDialog(e)){e.preventDefault();e.stopImmediatePropagation();target.close();}
},true);
function confirmAction(message,title='Confirm change',accept='Confirm'){
  return new Promise(resolve=>{
    const modal=el('dialog',undefined,'confirmDialog');
    modal.setAttribute('aria-label',title);
    const cancel=()=>modal.close();
    const ok=button(accept,()=>modal.close('accept'),'primary');
    modal.append(div('dialogHead',el('h2',title),dockButton('close','Close',cancel)),
      el('p',message,'panelBody'),div('formActions',button('Cancel',cancel,'ghost'),ok));
    modal.onclose=()=>{modal.remove();resolve(modal.returnValue==='accept');wakeControls();};
    document.body.append(modal);modal.showModal();
  });
}
const changingRecord=new Set();
function updateRecording(b){
  const c=cam(b.dataset.id);
  b.hidden=!admin()||!c;
  if(b.hidden)return;
  const stop=c.record;
  const blocked=!stop&&(!state.archive||!state.configured);
  const label=(stop?'Stop':'Start')+' recording';
  setDockIcon(b,stop?'stop':'record',label+' for '+c.name);
  b.title=b.dataset.tip=blocked?'Set up storage first':stop?label+' · '+c.status:label;
  b.classList.toggle('recordOn',stop);
  b.classList.toggle('pendingRecord',stop&&!['Recording','Scheduled'].includes(c.status));
  b.setAttribute('aria-disabled',String(blocked));
  b.disabled=changingRecord.has(c.id);
}
function recordButton(camera,notify){
  const id=camera.id;
  let timer;
  const show=(msg,ok=false)=>{
    clearTimeout(timer);notify(msg,ok);timer=setTimeout(()=>notify(''),4000);
  };
  const b=dockButton('record','Record',async()=>{
    const current=cam(id);
    if(!current||changingRecord.has(id))return;
    const enabled=!current.record;
    if(enabled&&(!state.archive||!state.configured)){show('Set up storage in Admin settings first.');return;}
    const text=enabled?(current.detection?.triggers.length?'Start event-only recording during recording hours':current.schedule?'Enable recording during the saved weekly windows':'Record continuously at full quality')+(current.audio?' with sound':' without sound')+
      (state.loop?' using your loop recording policy.':'.'):current.schedule?'Stop recording and pause future schedule windows until you start recording again?':'Finish the current clip and stop recording this camera. Live viewing will continue.';
    const action=(enabled?'Start':'Stop')+' recording';
    if(!await confirmAction(text,action+' · '+current.name,action))return;
    changingRecord.add(id);updateRecording(b);
    try{
      await api('/api/storage',{action:'record',id,enabled});
      await refresh();
      show(enabled?'Recording enabled':'Recording stopped',true);
    }catch(e){show(e.message);}
    finally{
      changingRecord.delete(id);
      document.querySelectorAll('.recordButton').forEach(updateRecording);
    }
  });
  b.classList.add('recordButton');b.dataset.id=id;updateRecording(b);
  return b;
}
function snapshotButton(video,c,label,notify){
  let timer;
  const show=msg=>{
    clearTimeout(timer);notify(msg);
    timer=setTimeout(()=>notify(''),3500);
  };
  const shot=dockButton('snapshot',label,async()=>{
    const reason=snapshotReason();
    if(reason){show(reason);return;}
    const v=video();
    if(!v.videoWidth||v.readyState<2){show('Wait for the live image first.');return;}
    shot.disabled=true;
    try{
      // Match the corrected live display, including a deliberately paused frame.
      const canvas=el('canvas');canvas.width=v.videoWidth;canvas.height=v.videoHeight;
      const ratio=Number(v.parentElement.style.getPropertyValue('--displayRatio'));
      if(ratio){
        canvas.width=Math.min(v.videoWidth,Math.round(v.videoHeight*ratio));
        canvas.height=Math.round(canvas.width/ratio);
      }
      canvas.getContext('2d').drawImage(v,0,0,canvas.width,canvas.height);
      const blob=await new Promise(resolve=>canvas.toBlob(resolve,'image/jpeg',.92));
      if(!blob||blob.size>8*1024*1024)throw Error('Cannot save this frame. Try low bandwidth.');
      const r=await fetch('/api/snapshots/'+c.id,{method:'POST',headers:{
        'Content-Type':'image/jpeg','X-NVR-Request':'1'},body:blob});
      if(r.status===401){location.replace('/login');return;}
      const result=await r.json();
      if(!r.ok)throw Error(result.error||'Could not save snapshot.');
      show(can('archive')?'Saved to Recordings → Snapshots':'Snapshot saved');
    }catch(e){show(e.message||'Snapshot unavailable.');}
    finally{shot.disabled=false;}
  });
  shot.classList.add('snapshotButton');shot.hidden=!can('snapshot');
  updateSnapshot(shot);
  return shot;
}
function snapshotReason(){
  if(!state.archive||!state.configured)return admin()?'Set up recording storage in Admin settings first.':'Ask an administrator to set up storage.';
  return state.problem||'';
}
function updateSnapshot(shot){
  const reason=snapshotReason();
  shot.setAttribute('aria-disabled',String(!!reason));
  shot.dataset.tip=shot.title=reason||'Save snapshot';
}
const capabilityCache=new Map();
function ptzState(b,enabled,label){
  b.disabled=!enabled;
  b.title=enabled?'Camera movement':'PTZ unavailable';
  b.setAttribute('aria-label',enabled?label:'PTZ unavailable');
}
function inspectPtz(c){
  const cached=capabilityCache.get(c.id);
  if(cached&&performance.now()<cached.expires)return cached.info;
  const info=api('/api/cameras/'+c.id+'/inspect',{}).catch(error=>{capabilityCache.delete(c.id);throw error;});
  capabilityCache.set(c.id,{expires:performance.now()+60000,info});
  return info;
}
function showTilePad(c,trigger,info){
  if(trigger.getAttribute('aria-expanded')==='true')return;
  const native=typeof HTMLElement.prototype.showPopover==='function';
  const pad=el(native?'div':'dialog',undefined,'tilePad');
  if(native)pad.setAttribute('popover','auto');
  pad.dismiss=()=>native?pad.hidePopover():pad.close();
  pad.setAttribute('role','group');pad.setAttribute('aria-label',c.name+' movement');
  const close=dockButton('close','Close PTZ',pad.dismiss);
  pad.append(div('padHeader',el('strong',c.name),close));
  ptzControls(c,pad,info);
  trigger.closest('.card').append(pad);
  const fit=()=>{
    const a=trigger.getBoundingClientRect();
    pad.style.left=Math.max(8,Math.min(innerWidth-pad.offsetWidth-8,a.right-pad.offsetWidth))+'px';
    pad.style.top=Math.max(8,Math.min(innerHeight-pad.offsetHeight-8,a.top-pad.offsetHeight-8))+'px';
  };
  const observer=new ResizeObserver(fit);
  trigger.setAttribute('aria-expanded','true');
  pad.addEventListener(native?'toggle':'close',e=>{
    if(!native||e.newState==='closed'){
      observer.disconnect();trigger.setAttribute('aria-expanded','false');pad.remove();wakeControls();
    }
  });
  if(native)pad.showPopover();else pad.showModal();
  observer.observe(pad);fit();close.focus({preventScroll:true});
}
function focusNeighbors(){
  const cameras=selectedMonitor()?.cameras.map(cam).filter(Boolean)||[];
  const index=cameras.findIndex(c=>c.id===$('#focus').dataset.camera);
  if(index<0||cameras.length<2)return null;
  return {left:cameras[(index+cameras.length-1)%cameras.length],right:cameras[(index+1)%cameras.length]};
}
function stepCamera(direction){
  const target=focusNeighbors()?.[direction];
  if(target)openFocus(target,direction);
}
$('#focus').addEventListener('keydown',e=>{
  if(!document.body.classList.contains('watch-mode')||e.defaultPrevented||
     e.ctrlKey||e.altKey||e.metaKey||e.shiftKey||e.target.closest('input,select,textarea,[contenteditable],#dockPtz')||
     !$('#dockPtz')?.hidden||!focusNeighbors())return;
  if(e.key!=='ArrowLeft'&&e.key!=='ArrowRight')return;
  e.preventDefault();
  if(!e.repeat)stepCamera(e.key==='ArrowLeft'?'left':'right');
});
function openFocus(c,direction){
  const dialog=$('#focus'),body=$('#focusBody');
  if(dialog.open&&!direction)return;
  // The grid players were released on entry. Never reuse a disposed tile
  // or rebuild the whole monitor when stepping between individual cameras.
  if(direction){
    clearPlayers(focusPlayers);
    body.replaceChildren();
  }else closeFocus();
  dialog.dataset.camera=c.id;
  const card=direction?null:document.querySelector('.card[data-id="'+c.id+'"]');
  card?.cancelSwitch?.();
  const current=card?.querySelector('.previous')||card?.querySelector('.cameraFrame:not(.standby)');
  current?.classList.remove('previous','switching');
  if(current){
    const prior=current.querySelector('video');
    prior.muted=true;
    if(prior.dataset.paused==='yes'){
      prior.dataset.paused='no';prior.play().catch(()=>{});
    }
    gridPlayers=gridPlayers.filter(fn=>fn!==current.dispose);
    focusPlayers.push(current.dispose);
  }
  clearPlayers(gridPlayers);
  $('#focusTitle').textContent=c.name;
  dialog.setAttribute('aria-label',c.name+' camera');
  let quality=focusQuality(c);
  const stage=div('focusStage');
  let active=current,loading=null;
  function release(box){
    if(!box)return;
    box.dispose();box.remove();
    focusPlayers=focusPlayers.filter(fn=>fn!==box.dispose);
  }
  function selectStream(){
    release(loading);loading=null;
    if(active&&active.parentNode!==stage)stage.append(active);
    if(active?.dataset.stream===quality)return;
    const next=player(c,quality,focusPlayers);
    loading=next;
    if(active){
      const old=active.querySelector('video');old.muted=true;
      next.classList.add('switching');
      next.querySelector('.feedText').textContent='Switching to '+streamLabel(quality).toLowerCase()+'…';
    }
    stage.prepend(next);

    next.querySelector('video').addEventListener('playing',()=>{
      if(loading!==next||!next.isConnected)return;
      release(active);active=next;loading=null;
      next.classList.remove('switching');
    },{once:true});
  }
  const meter=el('span',undefined,'dockQualityText');
  const feedback=el('p',undefined,'dockFeedback');feedback.setAttribute('role','status');
  const video=()=>stage.querySelector('video');
  const visibleVideo=()=>active?.querySelector('video')||video();
  const backName=room?'Back to monitor':'Back to cameras';
  const back=iconLabel('back','Back',()=>dialog.close(),'focusBack');
  back.setAttribute('aria-label',backName);back.title=backName;
  const settings=dockButton('settings','Camera settings',()=>editor(cam(c.id)));
  settings.hidden=!admin();settings.title='Camera settings';
  const connection=el('span','Connecting','focusState');
  const qualityGroup=div('focusQuality');
  const streamBadge=el('span',undefined,'selectedQuality');
  const updateHeader=()=>{
    const v=visibleVideo();
    connection.textContent=v.dataset.paused==='yes'?'Paused':!v.paused&&v.readyState>=3?'Live':'Connecting';
    connection.classList.toggle('online',connection.textContent==='Live');
  };
  const play=dockButton('pause','Pause',()=>{
    const paused=visibleVideo().dataset.paused!=='yes'&&!visibleVideo().paused;
    for(const v of stage.querySelectorAll('video')){
      v.dataset.paused=paused?'yes':'no';
      v.autoplay=!paused;
      if(paused)v.pause();
      else if(v.currentSrc||v.srcObject)v.play().catch(()=>{feedback.textContent='Video is still connecting.';});
    }
    updateHeader();setDockIcon(play,paused?'play':'pause',paused?'Play':'Pause');
  });
  const mute=dockButton('mute','Unmute',()=>{
    const v=video();v.muted=!v.muted;saveLiveSound(c.id,!v.muted);
    setDockIcon(mute,v.muted?'mute':'sound',v.muted?'Unmute':'Mute');
  });
  selectStream();
  restoreLiveSound(video(),c,mute,true);
  const qualityAction=button('',null,'dockQuality');
  const labelMode=()=>{
    const main=quality==='main';
    qualityAction.textContent=main?'Low':'Full';
    qualityAction.setAttribute('aria-label',main?'Switch to low bandwidth':'Switch to full quality');
    streamBadge.textContent=main?'Full':'Low';
    qualityGroup.replaceChildren(...(main?[qualityAction,streamBadge]:[streamBadge,qualityAction]));
    qualityGroup.hidden=!c.sub_set||video().dataset.transport==='jpeg';
  };
  let listeners;
  const hook=()=>{
    listeners?.abort();listeners=new AbortController();
    const v=video();
    const checkTransport=()=>{mute.hidden=!c.audio||v.dataset.transport==='jpeg';labelMode();};
    v.addEventListener('compatibility',checkTransport,{signal:listeners.signal});checkTransport();
    v.controls=false;showResolution(v,quality,meter,listeners.signal);
    if(v.dataset.paused==='yes')setDockIcon(play,'play','Play');
    else setDockIcon(play,'pause','Pause');
    for(const event of ['playing','pause','emptied'])v.addEventListener(event,updateHeader,{signal:listeners.signal});
    updateHeader();
    v.addEventListener('play',()=>setDockIcon(play,'pause','Pause'),{signal:listeners.signal});
    v.addEventListener('pause',()=>setDockIcon(play,'play','Play'),{signal:listeners.signal});
  };
  qualityAction.disabled=!c.sub_set;
  qualityAction.onclick=()=>{
    if(!c.sub_set)return;
    feedback.textContent='';
    quality=quality==='main'?'sub':'main';rememberQuality(c,quality);
    const paused=visibleVideo().dataset.paused==='yes';
    selectStream();
    if(paused){video().dataset.paused='yes';video().autoplay=false;video().pause();}
    hook();labelMode();
    setDockIcon(mute,'mute','Unmute');
    restoreLiveSound(video(),c,mute,true);
  };
  hook();labelMode();
  const shot=snapshotButton(visibleVideo,c,'Snapshot',msg=>{feedback.textContent=msg;});
  const fullscreen=dockButton('expand','Fullscreen',async ()=>{
    const v=video();try{
      if(document.fullscreenElement)await document.exitFullscreen();
      else if(document.documentElement.requestFullscreen)await document.documentElement.requestFullscreen();
      else if(v?.webkitEnterFullscreen)v.webkitEnterFullscreen();
      else feedback.textContent='Fullscreen unavailable in this browser.';
    }catch{feedback.textContent='Fullscreen unavailable in this browser.';}
  });
  const actions=div('dockActions',play,...(c.audio?[mute]:[]),qualityGroup,shot,recordButton(c,msg=>feedback.textContent=msg));
  for(const b of [play,mute,fullscreen])b.title=b.dataset.tip;
  const syncLabel=new MutationObserver(records=>{
    for(const {target} of records)target.title=target.dataset.tip;
  });
  for(const b of [play,mute])syncLabel.observe(b,{attributes:true,attributeFilter:['data-tip']});
  focusPlayers.push(()=>{listeners?.abort();syncLabel.disconnect();});
  const ptzPanel=div('dockPopover');ptzPanel.hidden=true;ptzPanel.id='dockPtz';
  const ptzContent=div('dockPtzContent');ptzPanel.setAttribute('aria-label','Camera movement');ptzPanel.append(ptzContent);
  {
    let loaded=false;
    const panelButton=dockButton('focus','PTZ controls',null);
    panelButton.textContent='PTZ';panelButton.classList.add('ptzToggle');
    panelButton.setAttribute('aria-controls',ptzPanel.id);panelButton.setAttribute('aria-expanded','false');
    ptzState(panelButton,false,'PTZ controls');actions.append(panelButton);
    if(c.onvif)inspectPtz(c).then(info=>{
      if(!panelButton.isConnected||!info.profiles.some(p=>p.ptz))return;
      ptzState(panelButton,true,'PTZ controls');
      panelButton.onclick=()=>{
        togglePtz(panelButton,ptzPanel);
        if(!ptzPanel.hidden&&!loaded){loaded=true;ptzControls(c,ptzContent,info);}
      };
    }).catch(()=>{if(c.profile)feedback.textContent='PTZ unavailable';});
  }
  const identity=div('dockIdentity',el('strong',c.name),meter);
  const top=div('watchTop',back,identity,connection,settings,fullscreen);
  const dock=div('watchDock',div('dockControls',actions),ptzPanel,feedback);
  dock.setAttribute('role','toolbar');dock.setAttribute('aria-label','Camera controls');
  addLabels(body,c);digitalZoom(stage);
  body.append(stage,top);
  const neighbors=focusNeighbors();
  if(neighbors){
    for(const side of ['left','right']){
      const label=side==='left'?'Previous camera':'Next camera';
      const arrow=dockButton(side,label,()=>stepCamera(side));
      arrow.classList.add('cameraStep',side);
      arrow.title=label+' · '+neighbors[side].name;
      arrow.setAttribute('aria-description',neighbors[side].name);
      arrow.setAttribute('aria-keyshortcuts',side==='left'?'ArrowLeft':'ArrowRight');
      body.append(arrow);
    }
  }
  body.append(dock);
  document.body.classList.add('watch-mode');
  if(!dialog.open)dialog.showModal();
  else (body.querySelector('.cameraStep.'+direction)||back).focus({preventScroll:true});
  wakeControls();
}
// Reuse the bounded PTZ commands, including the camera's axis and step settings.
let lastArrowMove=0;
document.addEventListener('keydown',e=>{
  if(!/^Arrow(Up|Down|Left|Right)$/.test(e.key)||e.defaultPrevented||e.ctrlKey||e.metaKey||e.altKey||e.shiftKey||
     e.target.closest('input,textarea,select,[contenteditable]')||document.querySelector('dialog[open]:not(#focus,.tilePad)'))return;
  const pad=document.querySelector('#dockPtz:not([hidden]) .dockPad,.tilePad .dockPad');
  if(!pad?.getClientRects().length)return;
  const key=pad.querySelector('.'+e.key.slice(5).toLowerCase());
  if(!key)return;
  e.preventDefault();
  const now=performance.now();
  if(e.repeat&&now-lastArrowMove<160)return;
  lastArrowMove=now;key.click();
},true);
function ptzControls(c,box,info){
  const profiles=info.profiles.filter(p=>p.ptz);
  const profile=profiles.find(p=>p.token===c.profile)||profiles[0];
  if(!profile)return;
  const pad=div('dockPad'),zoom=div('zoomKeys'),presets=div('presetList');
  const message=el('span','','ptzMessage');message.setAttribute('role','status');
  let busy=false;
  function feedback(text,ok=false){
    message.textContent=text;
    message.classList.toggle('success',ok);
  }
  async function action(op,extra={}){
    if(busy&&op!=='stop')return;
    const stop=op==='stop';
    if(!stop){busy=true;presets.inert=true;}
    feedback(({save_preset:'Saving position…',rename_preset:'Saving name…',delete_preset:'Deleting preset…'})[op]||'');
    try{
      const r=await api('/api/cameras/'+c.id+'/ptz',{op,profile:profile.token,...extra});
      if(['presets','save_preset','rename_preset','delete_preset'].includes(op)){
        renderPresets(r,r.saved?.token||extra.preset);
        if(op==='delete_preset')feedback('Preset deleted',true);
        if(op==='rename_preset')feedback('Name saved',true);
        if(r.saved)feedback('Saved · '+(r.saved.label||r.saved.name),true);
      }
      if(op==='goto')feedback('Position requested',true);
      return true;
    }catch(e){
      if(op==='presets')presets.replaceChildren(button('Retry',()=>action('presets'),'ghost'));
      feedback(e.message);
    }finally{
      if(!stop){busy=false;presets.inert=false;}
      wakeControls();
    }
  }
  function renderPresets(data,highlight){
    const list=div('presetItems');
    const editable=admin()&&data.limit>0;
    for(const p of data.presets){
      const display=p.label||p.name;
      const recall=button(display,()=>action('goto',{preset:p.token}),'recall');
      recall.title='Go to '+display;
      const row=div('presetRow',recall);
      if(admin()){
        const edit=dockButton('edit','Edit preset '+display,()=>editName(p));
        edit.title=editable?'Rename, update or delete preset':'Rename preset';
        delete edit.dataset.tip;
        row.append(edit);
      }
      if(p.token===highlight){
        row.classList.add('recent');
        requestAnimationFrame(()=>{if(row.isConnected)list.scrollTop=Math.max(0,row.offsetTop-list.offsetTop-38);});
      }
      list.append(row);
    }
    presets.replaceChildren(list);
    if(!data.presets.length)list.append(el('small','No saved positions'));
    if(editable&&data.presets.length<data.limit){
      presets.append(iconLabel('plus','Save current position',()=>editPosition(null),'primary'));
    }else if(admin()){
      presets.append(el('small',editable?'All preset slots are full.':'Saving unavailable on this profile.'));
    }
    function editName(p){
      feedback('');
      const display=p.label||p.name;
      const form=el('form',undefined,'presetForm');
      const input=el('input');input.maxLength=32;input.required=true;
      input.value=display;input.autocomplete='off';
      input.setAttribute('aria-label','Display name');
      const label=el('label','Display name');label.append(input);
      const submit=button('Save name',null,'primary');submit.type='submit';
      const cancel=button('Cancel',()=>{feedback('');renderPresets(data,p.token);},'ghost');
      const reset=button('Reset name',()=>{input.value=p.name;changed();input.focus();},'ghost');
      const position=iconLabel('preset','Update position…',()=>editPosition(p),'ghost');
      const remove=iconLabel('trash','Delete preset…',()=>confirmDelete(p),'danger');
      const changed=()=>{
        const value=input.value.trim();
        submit.disabled=!value||value===display||value.length>32;
        reset.hidden=value===p.name;
        position.disabled=remove.disabled=value!==display;
      };
      input.oninput=changed;changed();
      form.append(label,div('presetOriginal',el('small','Camera name · '+p.name),reset),
        div('buttons',cancel,submit));
      if(editable)form.append(position,remove);
      form.onsubmit=e=>{
        e.preventDefault();
        if(!submit.disabled)action('rename_preset',{preset:p.token,name:p.name,previous:display,label:input.value.trim()});
      };
      presets.replaceChildren(form);
      input.focus();input.select();
    }
    function confirmDelete(p){
      const display=p.label||p.name;
      const cancel=button('Cancel',()=>{feedback('');editName(p);},'ghost');
      const remove=button('Delete preset',()=>action('delete_preset',{
        preset:p.token,name:p.name,previous:display,confirm:true
      }),'danger');
      const original=display===p.name?'':' ('+p.name+')';
      presets.replaceChildren(div('presetForm',
        el('p','Delete “'+display+'”'+original+' from '+c.name+'?'),
        el('small','Removes this preset for everyone.'),
        div('buttons',cancel,remove)));
      cancel.focus();
    }
    function editPosition(existing){
      feedback('');
      const form=el('form',undefined,'presetForm');
      const input=el('input');input.maxLength=32;input.required=true;
      input.placeholder='Preset name';input.setAttribute('aria-label','Preset name');
      input.autocomplete='off';
      const cancel=button('Cancel',()=>{feedback('');renderPresets(data);},'ghost');
      const submit=button(existing?'Replace':'Save',null,'primary');submit.type='submit';
      if(existing)form.append(el('p','Replace “'+(existing.label||existing.name)+'” with the current camera position?'));
      else form.append(el('p','Save current position'),input);
      form.append(div('buttons',cancel,submit));
      form.onsubmit=e=>{
        e.preventDefault();
        if(!existing&&!input.value.trim()){input.focus();return;}
        action('save_preset',existing?{preset:existing.token,name:existing.name,previous:existing.label||existing.name,confirm:true}:{name:input.value.trim()});
      };
      presets.replaceChildren(form);
      (existing?cancel:input).focus();
    }
  }
  const steps=div('ptzSteps');
  steps.setAttribute('role','group');steps.setAttribute('aria-label','Movement size');
  const key='nvr.step.'+c.id;
  let step='fine';
  const select=value=>{
    step=value;
    for(const b of steps.children)b.setAttribute('aria-pressed',String(b.dataset.step===value));
  };
  for(const [id,label] of [['fine','Fine'],['normal','Medium'],['large','Large']]){
    const b=button(label,()=>{select(id);try{localStorage.setItem(key,id);}catch{}});
    b.dataset.step=id;steps.append(b);
  }
  try{const saved=localStorage.getItem(key);if(['normal','large'].includes(saved))step=saved;}catch{}
  select(step);
  const reversed=/^amcrest/i.test(info.Manufacturer||'')&&/^ip4m-1041/i.test(info.Model||'');
  const axes=!c.ptz_axes||c.ptz_axes==='auto'?(reversed?'both':'normal'):c.ptz_axes;
  // Reuse bounded camera nudges. Never queue motion while the camera
  // is busy and never depend on a final network request to end a move.
  let release=null;
  function movement(icon,label,move){
    let held=false;
    const b=dockButton(icon,label,e=>{
      if(!release&&(!held||e.detail===0))move();
      held=false;
    });
    b.oncontextmenu=e=>e.preventDefault();
    b.onpointerdown=e=>{
      if(e.button!==0||!e.isPrimary||busy||release)return;
      held=false;
      b.setPointerCapture(e.pointerId);
      const cancel=new AbortController(),opts={signal:cancel.signal};
      let timer=setTimeout(repeat,350);
      const finish=()=>{
        if(cancel.signal.aborted)return;
        clearTimeout(timer);cancel.abort();release=null;
        if(held)action('stop');
      };
      release=finish;
      async function repeat(){
        if(!b.isConnected||!b.getClientRects().length||document.hidden)return finish();
        held=true;wakeControls();
        if(!await move())return finish();
        if(!cancel.signal.aborted)timer=setTimeout(repeat,160);
      }
      for(const key of ['pointerup','pointercancel','lostpointercapture'])
        b.addEventListener(key,ev=>{if(ev.pointerId===e.pointerId)finish();},opts);
      window.addEventListener('blur',finish,opts);
      window.addEventListener('pagehide',finish,opts);
      document.addEventListener('visibilitychange',finish,opts);
      b.addEventListener('pointermove',ev=>{
        const r=b.getBoundingClientRect();
        if(ev.clientX<r.left||ev.clientX>r.right||ev.clientY<r.top||ev.clientY>r.bottom){
          held=true;finish();
        }
      },opts);
    };
    return b;
  }
  const nudge=(x,y)=>{
    if(!x&&!y)return action('stop');
    if(axes==='both'||axes==='pan')x=-x;
    if(axes==='both'||axes==='tilt')y=-y;
    if(profile.relative)return action('step',{x,y,step});
    return action('move',{x:x*.42,y:y*.42,step});
  };
  for(const [label,icon,x,y] of [['Up','up',0,1],['Left','left',-1,0],['Stop','stop',0,0],['Right','right',1,0],['Down','down',0,-1]]){
    const b=x||y?movement(icon,label,()=>nudge(x,y)):dockButton(icon,label,()=>release?release():nudge(0,0));
    if(x||y)b.setAttribute('aria-keyshortcuts','Arrow'+label);
    b.classList.add(icon);b.title=label;pad.append(b);
  }
  if(profile.zoom){
    zoom.append(movement('plus','Zoom in',()=>action('move',{z:.4,step})),movement('minus','Zoom out',()=>action('move',{z:-.4,step})));
  }
  presets.hidden=true;
  const star=iconLabel('preset','Presets',()=>{
    if(busy&&presets.hidden)return;
    presets.hidden=!presets.hidden;star.setAttribute('aria-expanded',String(!presets.hidden));
    if(!presets.hidden){
      presets.replaceChildren(el('small','Loading positions…'));
      action('presets');
    }else feedback('');
    wakeControls();
  },'presetToggle');
  star.setAttribute('aria-expanded','false');
  star.append(dockButton('down','Expand',null).firstChild);
  const keys=div('ptzKeys',pad);
  if(profile.zoom)keys.append(zoom);
  box.append(keys,steps,star,presets,message);
  box.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&!presets.hidden){
      e.preventDefault();e.stopPropagation();star.click();star.focus();
    }
  });
}
function moveArrows(row,ids,id,redraw,name=cam(id).name){
  const index=ids.indexOf(id);
  for(const [by,icon] of [[-1,'up'],[1,'down']]){
    const move=dockButton(icon,'Move '+name+' '+icon,()=>{
      ids.splice(index,1);ids.splice(index+by,0,id);redraw();
      const current=document.querySelector('dialog[open] [data-id="'+id+'"]');
      (current.querySelector('.'+icon+':enabled')||current.querySelector('button:enabled'))?.focus();
    });
    move.classList.add(icon);move.disabled=index+by<0||index+by>=ids.length;row.append(move);
  }
}
function tileZoom(grid,key){
  const sizes=['small','medium','large'];
  const slider=el('input');
  slider.type='range';slider.min=0;slider.max=sizes.length-1;
  slider.setAttribute('aria-label','Tile size');
  const smaller=dockButton('minus','Smaller tiles',()=>apply(slider.valueAsNumber-1));
  const larger=dockButton('plus','Larger tiles',()=>apply(slider.valueAsNumber+1));
  const control=div('tileZoom',smaller,slider,larger);
  function apply(index){
    const size=sizes[index];
    slider.value=index;
    slider.setAttribute('aria-valuetext',size[0].toUpperCase()+size.slice(1));
    smaller.disabled=index===0;
    larger.disabled=index===sizes.length-1;
    grid.dataset.size=control.dataset.size=size;
    if(displayPrefs()[key]!==size){
      displayPrefs()[key]=size;
      saveDisplay();
    }
  }
  slider.oninput=()=>apply(slider.valueAsNumber);
  apply(sizes.indexOf(displayPrefs()[key]));
  const actions=$('#pageActions');
  actions.insertBefore(control,actions.querySelector('.orderButton')||actions.firstChild);
}
function orderButton(scope,count){
  const label=count===1?'Tile size':scope==='home'?'Camera order':'Monitor order';
  const control=dockButton('sort',label,()=>orderDialog(scope));
  control.title=label;
  control.classList.toggle('sizeOnly',count===1);
  control.classList.add('orderButton');
  return control;
}
function orderDialog(scope){
  const home=scope==='home',shared=scope==='buttons';
  const initial=home?homeCameras():shared?homeMonitors():galleryMonitors();
  const sizeOnly=!shared&&initial.length===1;
  const title=sizeOnly?'Tile size':home?'Camera order':shared?'Home monitor order':'Monitor order';
  const key=home?'homeOrder':'galleryOrder';
  const dialog=el('dialog',undefined,'orderDialog'),body=div('orderBody');
  dialog.setAttribute('aria-label',title);
  let layout;
  if(!shared){
    body.append(div('tileSize',selectSetting('Tile size',[
      ['grid','Small · 2 columns'],['stack','Large · 1 column']
    ],displayPrefs().layouts[scope]||'stack',value=>layout=value)));
  }
  const mode=el('select');mode.setAttribute('aria-label',home?'Order by':'Order monitors by');
  mode.append(new Option('Name (A–Z)','name'),new Option('Custom order','custom'));
  mode.value=(shared?state.monitor_custom:state.preferences?.[key]?.length)?'custom':'name';
  const items=new Map(initial.map(item=>[item.id,item])),ids=[...items.keys()];
  const list=div('orderList'),error=el('div','','error');
  error.hidden=true;error.setAttribute('role','alert');
  function draw(){
    list.replaceChildren();
    ids.forEach((id,i)=>{
      const item=items.get(id);
      const detail=home?item.host:cameraCount(item.cameras.length);
      const label=div('',el('strong',item.name));
      if(detail)label.append(el('small',detail));
      const row=div('memberRow',el('small',String(i+1)),div('member',label));
      row.dataset.id=id;
      moveArrows(row,ids,id,()=>{mode.value='custom';draw();},item.name);
      list.append(row);
    });
  }
  mode.onchange=()=>{
    if(mode.value==='name')ids.sort((a,b)=>byName.compare(items.get(a).name,items.get(b).name));
    draw();
  };
  const original=mode.value==='custom'?ids.join():'';
  const save=button(sizeOnly?'Save size':'Save order',async()=>{
    save.disabled=true;error.hidden=true;
    try{
      const custom=mode.value==='custom';
      if(shared){
        await api('/api/monitors',{action:'order',ids,custom});
        await refresh();
      }else{
        const order=custom?[...ids]:[];
        // A size-only change must not overwrite an order saved in another browser.
        if(order.join()!==original){
          await writePreferences({[key]:order});
          await refresh();
        }
        if(layout){displayPrefs().layouts[scope]=layout;saveDisplay();}
      }
      dialog.close();render();
    }catch(e){error.textContent=e.message;error.hidden=false;save.disabled=false;}
  },'primary');
  if(!sizeOnly){
    const sort=el('label','Order by');
    sort.append(mode);body.append(sort);
    if(shared)body.append(el('p','Changes the monitor shortcuts on Home for everyone.'));
    body.append(list);
  }
  body.append(error,div('formActions',button('Cancel',()=>dialog.close(),'ghost'),save));
  dialog.append(div('dialogHead',el('h2',title),dockButton('close','Close',()=>dialog.close())),body);
  draw();dialog.onclose=()=>dialog.remove();document.body.append(dialog);dialog.showModal();
}
let editingMonitor=null,ordered=[];
async function leaveSettings(action){
  // Starting rotation or opening diagnostics closes the drawer. Protect a
  // pending camera edit even when the user has switched back to Display.
  if(editingMonitor&&($('#monitorForm').elements.namedItem('title').value!==editingMonitor.name||
      JSON.stringify(ordered)!==JSON.stringify(editingMonitor.cameras))){
    if(!await confirmAction('The monitor name or camera list has unsaved changes.','Discard monitor changes?','Discard'))return;
  }
  $('#monitorEditor').close();
  action();
}
const manageExisting=()=>can('monitor_edit')||can('monitor_remove');
function monitorEditor(m,live=false){
  const dialog=$('#monitorEditor'),form=$('#monitorForm'),panel=$('#displayOptions'),sections=$('#monitorSections');
  const editable=(m?manageExisting():can('monitor_create'))&&(!live||room!=='wall');
  editingMonitor=editable&&m?m:null;
  $('#monitorTitle').textContent=live?'Monitor settings':m?(can('monitor_edit')?'Edit monitor':'Delete monitor'):'New monitor';
  $('#monitorContext').textContent=live?m.name:'';
  $('#monitorContext').hidden=!live;
  $('#monitorClose').setAttribute('aria-label',live?'Close monitor settings':'Close monitor editor');
  sections.hidden=!live||!editable;
  panel.replaceChildren();
  if(live)displayOptions(panel);
  function selectSection(id){
    panel.hidden=id!=='displayOptions';
    form.hidden=!editable||id!=='monitorForm';
    for(const b of sections.children)b.setAttribute('aria-pressed',String(b.getAttribute('aria-controls')===id));
    dialog.scrollTop=0;
  }
  for(const b of sections.children)b.onclick=()=>selectSection(b.getAttribute('aria-controls'));
  selectSection(live?'displayOptions':'monitorForm');
  if(editable)prepareMonitorForm(m);
  dialog.showModal();wakeControls();
  if(live||m)$('#monitorClose').focus({preventScroll:true});
  else form.elements.namedItem('title').focus();
}
function prepareMonitorForm(m){
  const form=$('#monitorForm');
  form.elements.namedItem('title').value=m?.name||'';
  $('#monitorError').hidden=true;
  $('#removeMonitor').hidden=!m||!can('monitor_remove');
  const writable=can(m?'monitor_edit':'monitor_create');
  form.querySelector('[type=submit]').hidden=!writable;
  form.elements.namedItem('title').readOnly=!writable;
  $('#members').inert=!writable;
  $('#members').hidden=!writable;
  form.querySelector('.sectionLabel').hidden=!writable;
  ordered=[...(m?.cameras||[])];
  drawMembers();
  $('#addToMonitor').hidden=!admin()||!m||state.demo||state.cameras.length>=16;
}
function drawMembers(){
  const list=$('#members');list.replaceChildren();
  $('#selectedCount').textContent=ordered.length+' selected';
  const ids=[...ordered,...alphabetical().map(c=>c.id).filter(id=>!ordered.includes(id))];
  if(!ids.length)list.append(el('p','No cameras added yet.'));
  for(const id of ids){
    const c=cam(id);if(!c)continue;
    const index=ordered.indexOf(id);
    const label=el('label',undefined,'member');
    const input=el('input');input.type='checkbox';input.checked=index!==-1;
    input.setAttribute('aria-label',c.name);
    input.onchange=()=>{
      ordered=input.checked?[...ordered,id]:ordered.filter(x=>x!==id);
      drawMembers();list.querySelector('[data-id="'+id+'"] input')?.focus({preventScroll:true});
    };
    label.append(input,div('',el('strong',c.name),el('small',c.host||(c.demo?'Synthetic feed':''))));
    const row=div('memberRow',label);row.dataset.id=id;
    if(index>=0)moveArrows(row,ordered,id,drawMembers);
    list.append(row);
  }
}
$('#monitorEditor').addEventListener('close',wakeControls);
$('#addToMonitor').onclick=()=>editor();
$('#monitorClose').onclick=()=>$('#monitorEditor').close();
async function saveMonitor(remove){
  const form=$('#monitorForm'),err=$('#monitorError'),id=editingMonitor?.id;
  if(remove&&!await confirmAction('Delete this monitor? All cameras and their settings will be kept.'))return;
  if(form.dataset.busy||!can(remove?'monitor_remove':id?'monitor_edit':'monitor_create')||form.hidden)return;
  form.dataset.busy='true';
  try{
    const result=await api('/api/monitors',{id,action:remove?'remove':'save',name:form.elements.namedItem('title').value,cameras:ordered});
    await refresh();
    $('#monitorEditor').close();
    if(remove&&room===id)navTo('live','');
    else if(view==='live'&&!remove)navTo('live',result.id);
    if(view==='monitors'||(!remove&&id===room)||personalView()||managing())render();
  }catch(e){err.textContent=e.message;err.hidden=false;}
  finally{delete form.dataset.busy;}
}
$('#monitorForm').onsubmit=e=>{e.preventDefault();saveMonitor(false);};
$('#removeMonitor').onclick=()=>saveMonitor(true);
const grantLabels=[
  ['ptz','Camera movement','Pan, tilt, zoom and use presets on supported cameras.'],
  ['snapshot','Save snapshots','Save stills to configured storage.'],
  ['archive','Playback and downloads','View and download recordings and snapshots.'],
  ['monitor_create','Create monitors','Build new shared monitors.'],
  ['monitor_edit','Edit monitors','Rename, reorder and change camera assignments.'],
  ['monitor_remove','Remove monitors','Delete shared monitors. Cameras and footage stay in place.']
];
function accessFields(form,user={}){
  const role=el('select');role.name='role';
  role.append(new Option('Viewer','viewer'),new Option('Administrator','admin'));
  role.value=user.role||'viewer';
  const roleLabel=el('label','Role');roleLabel.append(role);
  const description=el('small');roleLabel.append(description);
  const fields=div('accessFields');
  const scope=el('select');scope.setAttribute('aria-label','Camera access');
  scope.append(new Option('All current and future cameras','all'),new Option('Selected cameras only','selected'));
  scope.value=user.cameras?'selected':'all';
  const cameras=div('accessCameras');
  const label=el('label','Camera access');label.append(scope);
  function choice(name,detail,value,checked){
    const option=el('label',undefined,'check');
    const input=el('input');input.type='checkbox';input.value=value;input.checked=checked;
    const text=div('',el('strong',name));if(detail)text.append(el('small',detail));
    option.append(input,text);return option;
  }
  for(const c of [...alphabetical(),...(state.removed||[])]){
    cameras.append(choice(c.name,c.host,c.id,user.cameras?.includes(c.id)||false));
  }
  if(!cameras.children.length)cameras.append(el('small','No cameras available.'));
  const extras=div('grantList');
  for(const [key,title,help] of grantLabels)extras.append(choice(title,help,key,
    user.role!=='admin'&&!!user.permissions?.includes(key)));
  fields.append(label,cameras,el('strong','Additional permissions'),extras);
  form.append(roleLabel,fields);
  function update(){
    fields.hidden=role.value==='admin';
    description.textContent=fields.hidden?'Full access to cameras, recordings, storage, users and permissions.':
      'View live video and enabled audio from allowed cameras.';
    cameras.hidden=scope.value==='all';
    for(const box of extras.querySelectorAll('[value^=monitor_]')){
      box.disabled=!cameras.hidden;
      if(box.disabled)box.checked=false;
      box.parentElement.title=box.disabled?'Shared monitor controls require access to all cameras.':'';
    }
  }
  scope.onchange=role.onchange=update;update();
  return ()=>{
    if(role.value==='admin')return {role:'admin'};
    const selected=box=>Array.from(box.querySelectorAll('input:checked'),el=>el.value);
    return {role:'viewer',permissions:selected(extras),cameras:cameras.hidden?null:selected(cameras)};
  };
}
function editAccess(user){
  const modal=el('dialog',undefined,'accountDialog');
  modal.setAttribute('aria-label','Edit permissions');
  const form=el('form',undefined,'accountForm');form.method='post';
  const save=el('button','Save permissions','primary');save.type='submit';
  const error=el('p','','error');error.hidden=true;error.setAttribute('role','alert');
  modal.append(div('dialogHead',el('h2','Edit permissions'),dockButton('close','Close',()=>modal.close())),form);
  form.append(el('strong',user.name));
  const values=accessFields(form,user);
  form.append(el('small','Saving signs this user out on all devices.'),error,
    div('formActions',button('Cancel',()=>modal.close(),'ghost'),save));
  form.onsubmit=async e=>{
    e.preventDefault();
    const data=values();
    if(data.role==='admin'&&user.role!=='admin'&&!await confirmAction('Give '+user.name+' full administrator access?'))return;
    save.disabled=true;
    try{
      await api('/api/users',{action:'access',name:user.name,...data});
      modal.close();render();note('Permissions saved.',true);
    }catch(e){error.textContent=e.message;error.hidden=false;save.disabled=false;}
  };
  modal.onclose=()=>modal.remove();document.body.append(modal);modal.showModal();
}
function userDialog(action,name=''){
  const create=action==='add',own=action==='password';
  const title=create?'Add user':own?'Change password':'Reset password';
  const modal=own?null:el('dialog',undefined,'accountDialog');
  modal?.setAttribute('aria-label',title);
  const form=el('form',undefined,'accountForm');
  form.method='post';
  form.setAttribute('aria-label',title);
  const cancel=button(own?'Clear':'Cancel',()=>{
    if(!own)return modal.close();
    form.reset();error.hidden=true;validate();
  },'ghost');
  const save=el('button',title,'primary');save.type='submit';
  const error=el('div','','error');error.hidden=true;error.setAttribute('role','alert');
  const close=dockButton('close','Close',()=>modal.close());
  modal?.append(div('dialogHead',el('h2',title),close),form);
  const field=(text,key,autocomplete)=>{
    const label=el('label',text),input=el('input');
    input.name=key;input.autocomplete=autocomplete;input.required=true;
    input.type=key==='name'?'text':'password';
    if(key==='name')input.maxLength=32;
    if(autocomplete==='new-password')input.setAttribute('aria-describedby','passwordRules');
    label.append(input);form.append(label);return label;
  };
  let accessValues;
  if(create){
    field('Username','name','username').append(el('small','Start with a lowercase letter. Use letters, digits, dots, hyphens or underscores.'));
    accessValues=accessFields(form);
  }else if(!own)form.append(el('strong',name));
  if(own)field('Current password','current','current-password');
  field('New password','password','new-password');
  field('Confirm password','confirm','new-password');
  const rules=el('ul',undefined,'passwordRules');
  rules.id='passwordRules';rules.setAttribute('aria-live','polite');
  const checks=[
    ['12–128 characters',value=>[...value].length>=12&&[...value].length<=128],
    ['Printable text with no spaces at either end',value=>value&&value.trim()===value&&!/[\p{C}\p{Z}]/u.test(value.replaceAll(' ',''))],
    ...(own?[['Different from the current password',(value,current)=>value&&current&&value!==current]]:[]),
    ['Passwords match',(value,current,confirm)=>value&&value===confirm]
  ];
  for(const [label] of checks)rules.append(el('li',label));
  let busy=false;
  function validate(){
    const {password,current,confirm}=form.elements;
    let valid=true;
    checks.forEach(([,check],i)=>{
      const met=!!check(password.value,current?.value,confirm.value);
      const row=rules.children[i];
      if(row.classList.contains('met')!==met){
        row.classList.toggle('met',met);
        row.textContent=(met?'✓ ':'')+checks[i][0];
      }
      if(!met)valid=false;
    });
    save.disabled=busy||!valid;
    return valid;
  }
  form.append(rules,error,div('formActions',cancel,save));
  form.oninput=()=>{error.hidden=true;validate();};
  validate();
  form.onsubmit=async e=>{
    e.preventDefault();
    if(busy||!validate())return;
    busy=true;
    const data={action,name,...Object.fromEntries(new FormData(form)),...accessValues?.()};
    error.hidden=true;save.disabled=true;
    try{
      await api(own?'/api/password':'/api/users',data);
      form.reset();modal?.close();
      if(own){
        note('Password changed. Sign in again with your new password.',true);
        setTimeout(()=>location.replace('/login'),1300);
      }else{render();note(create?'User added.':'Password reset.',true);}
    }catch(e){error.textContent=e.message;error.hidden=false;busy=false;validate();}
  };
  if(own)return div('panel passwordPanel',el('h2','Change password','panelTitle'),form);
  modal.addEventListener('close',()=>{form.reset();modal.remove();},{once:true});
  document.body.append(modal);modal.showModal();
}
function accountPanel(manage=false){
  const me=state.account;
  const title=div('panelTitle',el('h2',manage?'Users & permissions':'My account'));
  const panel=div('panel accounts',title);
  const row=user=>{
    const {name,role}=user;
    const own=me.name===name;
    const id=div('userInfo',el('strong',name+(own?' · You':'')),el('small',role==='admin'?'Administrator':'Viewer'));
    const actions=div('buttons');
    if(role==='viewer'){
      const summary=[user.cameras?cameraCount(user.cameras.length):'All cameras',
        ...grantLabels.filter(([key])=>user.permissions?.includes(key)).map(([,title])=>title)];
      id.append(el('small',summary.join(' · ')));
    }
    if(manage&&!own&&name!=='admin'){
      actions.append(button('Permissions',()=>editAccess(user),'ghost'));
      actions.append(button('Reset password',()=>userDialog('reset',name),'ghost'),
        button('Remove',async()=>{
          if(!await confirmAction('Remove '+name+' and revoke their access?'))return;
          try{await api('/api/users',{action:'remove',name});render();note('User removed.',true);}
          catch(e){note(e.message);}
        },'danger'));
    }
    if(!manage)return div('row userRow',id,actions);
    const avatar=el('span',undefined,'profilePreview directoryIcon');
    avatar.setAttribute('aria-hidden','true');
    drawAvatar(avatar,user.avatar,user.name);
    return div('row userRow',div('userInfo memberIdentity',avatar,id),actions);
  };
  panel.append(row(me));
  if(!manage)return div('accountSettings',panel,profileOptions(),userDialog('password',me.name));
  if(manage){
    title.append(iconLabel('plus','Add user',()=>userDialog('add'),'ghost'));
    api('/api/users').then(({users})=>{
      for(const user of users)if(user.name!==me.name)panel.append(row(user));
    }).catch(e=>panel.append(el('p',e.message,'panelBody')));
  }
  return panel;
}
function storageMode(loop=false){
  const label=div('storageMode');
  const length=el('label','Clip length');
  const duration=el('select');
  const seconds=state.clip_seconds||60;
  for(const n of new Set([60,120,300,seconds])){
    const o=el('option',n%60?n+' seconds':n===60?'1 minute':n/60+' minutes');
    o.value=n;duration.append(o);
  }
  duration.value=seconds;length.append(duration);
  const action=el('label','When storage fills');
  const select=el('select');
  for(const [value,title] of [['stop','Stop recording'],['loop','Loop recording']]){
    const option=el('option',title);option.value=value;select.append(option);
  }
  const help=el('small');action.append(select);
  label.append(div('fields',length,action),help);
  select.value=loop?'loop':'stop';
  select.onchange=()=>{
    help.textContent=select.value==='loop'?
      'Delete the oldest unlocked completed clips across all cameras as needed to keep recording.':
      'Keep existing clips and pause recording at the cap or free-space reserve.';
  };
  select.onchange();
  return {label,values:()=>({loop:select.value==='loop',clip_seconds:+duration.value})};
}
async function confirmLoop(data){
  if(!data.loop)return true;
  data.confirm_loop=await confirmAction('Enable loop recording with these limits? While cameras are selected, the oldest unlocked completed clips on this storage can be permanently deleted, including clips from removed cameras.');
  return data.confirm_loop;
}
function estimateTime(cameras,cap){
  if(!cap||!cameras.length)return '';
  if(!cameras.every(c=>c.bytes_per_second>0)){
    if(cameras.every(c=>c.record))return 'Estimated recording time will appear after the first clips finish.';
    return 'For a time estimate, play these cameras at Full in Low delay for 20 seconds, then reopen setup.';
  }
  const rate=cameras.reduce((sum,c)=>sum+c.bytes_per_second,0);
  const minutes=Math.floor(cap*1024**3/rate/60);
  const duration=minutes>=1440?(minutes/1440).toFixed(1)+' days':minutes>=60?
    Math.floor(minutes/60)+' hr '+minutes%60+' min':minutes?minutes+' min':'under a minute';
  return 'Estimated recording time at this cap · '+duration+' for '+cameraCount(cameras.length)+
    ' ('+gb(rate*3600)+'/hour). Recent video rates vary. The free-space reserve, locked clips and snapshots can reduce usable time.';
}
function storageDialog(chooseCameras=false,add=false){
  const modal=el('dialog',undefined,'storageDialog');
  const title=chooseCameras?'Recording cameras':add?'Add recording destination':'Set up recording storage';
  modal.setAttribute('aria-label',title);
  const form=el('form',undefined,'storageForm');
  const content=div('storageBody');
  const problem=el('div','','error');problem.setAttribute('role','alert');problem.hidden=true;
  const submit=el('button',chooseCameras?'Save cameras':add?'Save destination':'Save storage','primary');
  submit.type='submit';
  const cancel=button('Cancel',()=>modal.close(),'ghost');
  const close=dockButton('close','Close',()=>modal.close());
  modal?.append(div('dialogHead',el('h2',title),close),form);
  form.append(content,problem,div('formActions',cancel,submit));
  const showError=text=>{problem.textContent=text;problem.hidden=!text;};
  let request;
  if(chooseCameras){
    const list=div('recordChecks');
    content.append(el('p','Selected cameras record at full quality, following any weekly schedules.'),list);
    for(const c of state.cameras){
      const item=el('label',undefined,'check');
      const input=el('input');input.type='checkbox';input.checked=c.record;input.value=c.id;
      item.append(input,div('',el('strong',c.name),el('small',[c.host,c.schedule?'Weekly schedule':'Continuous',c.audio?'Video and audio':'Video only'].filter(Boolean).join(' · '))));
      list.append(item);
    }
    if(!state.cameras.length){list.append(el('p','Add a camera in Admin settings first.'));submit.disabled=true;}
    const estimate=el('small','','timeEstimate');
    const describe=()=>{estimate.textContent=estimateTime(Array.from(list.querySelectorAll('input:checked'),i=>cam(i.value)),state.limit);};
    list.onchange=describe;describe();
    content.append(estimate,el('small',state.loop?'Loop recording is on. The oldest unlocked completed clips can be deleted, including clips from unchecked cameras.':'Recording stops at the storage limits. Uncheck a camera to stop recording it.'));
    request=()=>({action:'cameras',cameras:Array.from(list.querySelectorAll('input:checked'),i=>i.value)});
  }else{
    const choices=div('storageChoices');
    const local=button('',()=>choose('local')),drive=button('',()=>choose('drive'));
    local.append(el('strong','Internal storage'),el('small','Recorder system disk'));
    drive.append(el('strong','External storage'),el('small','Drive or network share'));
    choices.append(local,drive);
    const pick=el('select');pick.setAttribute('aria-label','Mounted storage');
    const rescan=button('Rescan',()=>scan(),'ghost');
    const picker=div('drivePicker',pick,rescan);
    const space=div('diskSpace');space.setAttribute('role','status');
    const mounting=el('details',undefined,'mountHelp');
    mounting.append(el('summary','Connect a drive or network share'),
      el('p','Mount a disk or an SMB or NFS share on the recorder under /mnt, /media, /srv, /storage or /recordings. Rescan to find it.'),
      el('p','For network storage, configure credentials on the system and map the NVR account to a private, writable folder. A network outage can stall recording.'));
    const limits=div('fields');
    function field(label){
      const l=el('label',label),i=el('input');
      i.type='number';i.inputMode='numeric';i.min=1;i.step=1;i.required=true;
      l.append(i);limits.append(l);return i;
    }
    const cap=field('Recording cap (GiB)'),reserve=field('Keep free (GiB)');
    const summary=el('small','','storageSummary');
    const mode=storageMode();
    const estimate=el('small','','timeEstimate');
    const explanation=el('small',add?'Choose Switch after saving to record here.':'Select cameras under Recording after setup.');
    content.append(choices,picker,space,mounting,limits,summary,estimate,mode.label,explanation);
    let options=[],kind='local',loading=false;
    const selected=()=>options.find(o=>o.target===(kind==='local'?'local':pick.value));
    function preview(){
      const o=selected();
      const remaining=o?o.free-(+cap.value)*1024**3:0;
      const ready=!!(o?.usable&&cap.value&&reserve.value);
      const available=o?.existing?o.total:o?.free;
      const valid=ready&&cap.checkValidity()&&reserve.checkValidity()&&(+cap.value + +reserve.value)*1024**3<=available;
      mode.label.hidden=limits.hidden;
      const selectedCams=state.cameras.filter(c=>c.record);
      estimate.textContent=valid?estimateTime(selectedCams.length?selectedCams:state.cameras,+cap.value):'';
      submit.disabled=loading||!valid;
      summary.hidden=!o?.usable;
      summary.classList.toggle('warn',!valid);
      summary.textContent=!ready?'Enter both limits.':!valid?'Choose a cap and reserve that fit in the available space.':o.existing?
        'Existing clips count toward the cap. You can reconnect for playback even if the drive is full.':
        gb(remaining)+' would remain free at the cap, based on current usage.';
    }
    function describe(){
      const o=selected();
      space.replaceChildren();
      if(loading)space.append(el('p','Checking available space…'));
      else if(o){
        space.append(el('strong',o.free===null?'Storage unavailable':gb(o.free)+' free of '+gb(o.total)));
        if(!o.usable){
          // Older running recorders can still return environment-specific mount advice.
          const reason=o.reason?.startsWith('This mount is read-only.')?
            'This mount is read-only. Make it writable on the recorder, then rescan.':o.reason;
          space.append(el('p',reason||'Check the folder permissions, then rescan.','storageIssue'));
          if(o.command){
            const command=el('code',o.command);command.tabIndex=0;
            const copy=button('Copy command',async()=>{
              const range=document.createRange();range.selectNodeContents(command);
              const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
              try{
                if(navigator.clipboard)await navigator.clipboard.writeText(o.command);
                else if(!document.execCommand('copy'))throw Error();
                copy.textContent='Copied';
              }catch{copy.textContent='Select and copy the command';}
            },'ghost');
            space.append(el('small','Run once as root on the recorder. This creates a new private folder only. Then choose Rescan.'),command,copy);
          }
        }else{
          space.append(el('small',o.existing?'An existing Couch Pups archive was found. Reconnecting keeps its clips.':
            kind==='local'?'Leave enough free space for the operating system.':
            'Files will go in '+o.target+'/couch-pups-nvr. No formatting is needed.'));
          if(o.network)space.append(el('small','A share outage can interrupt recording. The NVR will not switch to internal storage.'));
        }
      }else if(kind==='drive'){
        space.append(el('strong','No available external storage'),el('p','Mount a drive or network share on the recorder, then rescan.'));
      }else space.append(el('strong','Internal storage unavailable'));
      mounting.hidden=kind==='local';
      limits.hidden=loading||!o?.usable;
      preview();
    }
    function choose(value){
      kind=value;showError('');
      local.setAttribute('aria-pressed',String(kind==='local'));
      drive.setAttribute('aria-pressed',String(kind==='drive'));
      picker.hidden=kind==='local';pick.hidden=!pick.options.length;
      cap.value='';reserve.value='';describe();
    }
    async function scan(initial=false){
      const previous=pick.value;loading=true;rescan.disabled=true;describe();showError('');
      try{
        options=(await api('/api/storage')).options;
        if(add){
          const saved=new Set(state.destinations.map(d=>d.target));
          options=options.filter(o=>!saved.has(o.target));
          local.disabled=saved.has('local');
        }
        const rows=options.filter(o=>o.target!=='local');
        pick.replaceChildren(...rows.map(o=>{
          const n=el('option',o.target+' · '+(o.network?'Network':'Drive')+' · '+o.filesystem);
          n.value=o.target;return n;
        }));
        if(initial&&add&&!rows.length&&!local.disabled&&kind==='drive')choose('local');
        if(previous&&rows.some(o=>o.target===previous))pick.value=previous;
        else if(previous){cap.value='';reserve.value='';}
        pick.hidden=!rows.length;
      }catch(e){options=[];showError(e.message);}
      finally{loading=false;rescan.disabled=false;describe();}
    }
    pick.onchange=()=>choose('drive');cap.oninput=preview;reserve.oninput=preview;
    choose(add?'drive':'local');scan(true);
    request=()=>({action:add?'add':'setup',target:selected().target,limit:+cap.value,reserve:+reserve.value,...mode.values()});
  }
  form.onsubmit=async e=>{
    e.preventDefault();if(submit.disabled)return;
    const data=request();
    if(!add&&!await confirmLoop(data))return;
    if(add&&data.loop){
      if(!await confirmAction('Save loop mode for this destination? When active, it can delete the oldest unlocked clips at its limits.'))return;
      data.confirm_loop=true;
    }
    if(chooseCameras&&data.cameras.some(id=>!cam(id)?.record)&&
       !await confirmAction('Enable recording on the newly selected cameras using their schedules? Cameras with audio enabled will also record sound.'))return;
    submit.disabled=true;showError('');
    try{
      await api('/api/storage',data);modal.close();
      await refresh();render();
      note(chooseCameras?'Recording selection saved.':add?'Destination saved.':'Storage saved. Choose cameras under Recording.',true);
    }catch(e){showError(e.message);submit.disabled=false;}
  };
  modal.addEventListener('close',()=>modal.remove(),{once:true});
  document.body.append(modal);modal.showModal();
}
async function disconnectDisk(){
  if(!await confirmAction('Stop all recordings and disconnect storage? Clips will stay on this disk and will be available when you reconnect it.'))return;
  try{
    await api('/api/storage',{action:'disconnect'});await refresh();render();note('Storage disconnected. All cameras are live only.',true);
  }catch(e){note(e.message);}
}
function cameraSettings(){
  const list=div('panel camerasPanel',div('panelTitle',el('h2','Cameras')));
  if(!state.cameras.length)list.append(div('settingsEmpty',el('strong','No cameras added'),
    el('p','Find an ONVIF camera or enter its RTSP stream.'),
    button('Add a camera',()=>editor(),'primary')));
  else for(const c of alphabetical()){
    const status=el('span',c.status,'cameraHealth');status.dataset.cameraStatus=c.id;
    status.dataset.state=c.status.toLowerCase().replaceAll(' ','-');
    status.hidden=c.status==='Live only';
    const editCamera=dockButton('edit','Edit '+c.name,()=>editor(cam(c.id)));
    const address=c.demo?'Synthetic feed':c.host;
    const text=[address,...monitorNames(c.id)].filter(Boolean).join(' · ');
    const badge=dockButton('camera','Camera',null).firstChild;
    list.append(div('row cameraRow',div('camIcon',badge),div('settingsCamera',el('strong',c.name),el('small',text),status),div('cameraActions',editCamera)));
  }
  if(state.cameras.length>4){
    const search=el('input');search.type='search';search.placeholder='Find a camera by name, monitor or address';
    search.setAttribute('aria-label','Find a camera');
    const empty=el('p','No matching cameras.','panelBody');empty.hidden=true;list.append(empty);
    search.oninput=()=>{
      const term=search.value.trim().toLocaleLowerCase();
      for(const row of list.querySelectorAll('.cameraRow')){
        row.hidden=!row.querySelector('.settingsCamera').textContent.toLocaleLowerCase().includes(term);
      }
      empty.hidden=!!list.querySelector('.cameraRow:not([hidden])');
    };
    list.firstChild.after(div('cameraSearch',search));
  }
  return list;
}
function monitorSettings(){
  const monitorsPanel=div('panel',div('panelTitle',el('h2','Monitors'),iconLabel('plus','New monitor',()=>monitorEditor(),'ghost')));
  monitorsPanel.querySelector('button').hidden=!can('monitor_create');
  if(admin()&&monitors().length)monitorsPanel.firstChild.append(iconLabel('sort','Home monitor order',()=>orderDialog('buttons'),'ghost'));
  for(const m of monitors()){
    const open=iconLabel('monitor',m.name,()=>navTo('live',m.id),'openMonitor');
    const row=div('row',open,el('small',cameraCount(m.cameras.length)));
    if(manageExisting()){
      const edit=can('monitor_edit');
      row.append(dockButton(edit?'edit':'trash',(edit?'Edit':'Delete')+' monitor '+m.name,()=>monitorEditor(m)));
    }
    monitorsPanel.append(row);
  }
  if(!monitors().length)monitorsPanel.append(el('p','No saved monitors','panelBody'));
  return monitorsPanel;
}
const driveName=target=>target==='local'?'Internal storage':target;
function savedDriveActions(d,available){
  const active=state.target;
  const change=button(active?'Switch':'Connect',async()=>{
    const msg='Use '+driveName(d.target)+' for recording and playback? '+
      (active?'Current clips will close. Selected cameras will restart on this destination. Previous files stay on their drive. ':'Select cameras after connecting. ')+
      (d.loop?'Loop recording can permanently delete its oldest unlocked completed clips.':'Recording stops at its limits.');
    if(!await confirmAction(msg,'Change recording destination?',active?'Switch':'Connect'))return;
    await submit({action:'switch',previous:active,confirm_switch:true,confirm_loop:d.loop},'Recording destination changed.');
  },'primary');
  const remove=button('Forget',async()=>{
    if(await confirmAction('Remove '+driveName(d.target)+' from saved destinations? All files will stay on the drive.','Forget destination?','Forget'))
      await submit({action:'forget'},'Destination forgotten.');
  },'ghost');
  const error=el('small','','storageIssue');error.setAttribute('role','alert');
  async function submit(data,message){
    change.disabled=remove.disabled=true;error.textContent='';
    try{
      await api('/api/storage',{...data,target:d.target});
      await refresh();render();note(message,true);
    }catch(e){error.textContent=e.message;}
    finally{change.disabled=!available;remove.disabled=false;}
  }
  change.disabled=!available;
  const policy=d.loop?'Loop recording':'Stop when full';
  return div('destinationRow',el('small',policy+' · '+d.limit+' GiB cap · '+d.reserve+' GiB reserve · '+d.clip_seconds+' s clips'),
    div('buttons',change,remove),error);
}
function driveCard(target,volume,saved){
  const local=target==='local',active=target===state.target;
  const type=local?'Internal storage':volume?.network?'Network share':volume?'External storage':'Saved location';
  const title=el('strong',type);
  const status=el('span',active?'Active':saved?'Saved':volume.usable?'Available':'Needs setup','driveStatus');
  const card=div('driveCard',div('sectionLabel',title,status),
    el('small',local?'Recorder system disk':target+(volume?.filesystem?' · '+volume.filesystem:'')));
  card.classList.toggle('activeDrive',active);
  if(volume?.total>0&&Number.isFinite(volume.free)&&Number.isFinite(volume.used)){
    const {total,used,free}=volume;
    // The remaining track represents space reserved by the filesystem.
    const files=div('driveUsed'),available=div('driveFree');
    files.style.width=100*used/total+'%';
    available.style.width=100*free/total+'%';
    const usage=div('driveBar',files,available);
    usage.setAttribute('aria-hidden','true');
    const size=(label,value)=>div('',el('small',label),el('strong',gb(value)));
    card.append(usage,div('driveStats',size('Used',used),size('Available',free),size('Total',total)));
    const reserved=total-free-used;
    if(reserved>=.05*1024**3)card.append(el('small',gb(reserved)+' reserved by the filesystem.'));
  }else card.append(el('small','Capacity unavailable'));
  if(!volume?.usable){
    card.append(el('small',volume?.reason||'Drive unavailable. Check the mount and rescan.','storageIssue'));
  }else if(!active&&!saved&&volume.existing)card.append(el('small','Existing archive found'));
  if(saved&&!active)card.append(savedDriveActions(saved,!!volume?.usable));
  return card;
}
function driveOverview(){
  const drives=div('driveList');
  const message=el('small');
  message.setAttribute('role','status');
  const rescan=button('Rescan',scan,'ghost');
  const add=iconLabel('plus',state.archive?'Add destination':'Set up storage',()=>storageDialog(false,!!state.archive),'primary');
  const header=div('panelTitle',el('h2','Storage locations'),div('buttons',rescan,add));
  const panel=div('panel driveOverview',header,div('panelBody',drives,message));
  async function scan(){
    rescan.disabled=true;
    message.textContent='Checking storage on the recorder…';
    try{
      // Only scan inactive mounts on entry and on request, never in the status loop.
      const {options}=await api('/api/storage');
      if(!panel.isConnected)return;
      const volumes=new Map(options.map(o=>[o.target,o]));
      const saved=new Map(state.destinations.map(d=>[d.target,d]));
      const targets=new Set([...volumes.keys(),...saved.keys()]);
      drives.replaceChildren(...Array.from(targets,t=>driveCard(t,volumes.get(t),saved.get(t))));
      const time=new Date().toLocaleTimeString([], {hour:'numeric',minute:'2-digit'});
      message.textContent='All files · Checked at '+time+'. '+
        (!options.some(o=>o.target!=='local')?'Mount a drive or network share on the recorder, then rescan. ':'')+
        (!state.archive?'Recording is off. Select cameras under Recording after setup.':'');
    }catch(e){
      message.textContent='Storage scan failed. '+e.message+' Choose Rescan to retry.';
    }finally{rescan.disabled=false;}
  }
  scan();
  return panel;
}
function storageSettings(){
  const form=el('form',undefined,'filters');
  const limits=[];
  for(const [label,value,max] of [['Recording cap (GiB)',state.limit,1048576],['Keep free (GiB)',state.reserve,1048576]]){
    const l=el('label',label);const i=el('input');i.type='number';i.min=1;i.max=max;i.required=true;i.value=value;l.append(i);form.append(l);limits.push(i);
  }
  const mode=storageMode(state.loop);
  const estimate=el('small','','timeEstimate');
  if(state.manage_storage&&state.archive){
    const describe=()=>{
      const selected=state.cameras.filter(c=>c.record);
      estimate.textContent=estimateTime(selected.length?selected:state.cameras,+limits[0].value);
    };
    estimate.id='activeEstimate';estimate.refresh=describe;
    limits[0].oninput=describe;describe();
    form.append(estimate,mode.label);
  }
  const save=el('button',state.manage_storage?'Save settings':'Save limits','primary');save.type='submit';form.append(save);
  form.onsubmit=async e=>{e.preventDefault();note('');
    if(state.retention&&!await confirmAction('Apply storage limits? The recorder automatically removes the oldest unlocked completed segments as needed.'))return;
    save.disabled=true;
    try{
      const data={limit:+limits[0].value,reserve:+limits[1].value};
      if(state.manage_storage){
        Object.assign(data,mode.values());
        if(data.clip_seconds!==state.clip_seconds&&state.cameras.some(c=>c.record)&&
          !await confirmAction('Changing clip length closes current clips and briefly restarts recording. Continue?'))return;
      }
      if(!await confirmLoop(data))return;
      await api('/api/storage',data);await refresh();render();note(state.manage_storage?'Recording settings saved.':'Storage limits saved.',true);
    }
    catch(e){note(e.message);}finally{save.disabled=false;}
  };
  form.hidden=!state.archive;
  if(!state.manage_storage){
    const meter=el('small',diskText());meter.id='recordingDisk';
    const info=el('p',!state.archive?'Recording and automatic deletion are off.':!state.retention?'Automatic deletion is off. Recording pauses at the storage limits.':'The recorder deletes the oldest unlocked completed clips to honor the cap and free-space reserve. It pauses new recording if those limits still can’t be met.');
    return settingsPanel('Storage and retention',form,meter,info);
  }
  const panels=div('storagePanel',driveOverview());
  if(!state.archive)return panels;

  const usage=el('progress');usage.id='archiveUsage';usage.setAttribute('aria-label','Recording cap used');
  const summary=el('span'),issue=el('small','','storageIssue');
  usage.refresh=()=>{
    usage.max=state.limit*1024**3;usage.value=state.bytes||0;
    summary.textContent=gb(state.bytes)+' of '+state.limit+' GiB cap';
    issue.textContent=[state.problem,state.interrupted?state.interrupted+' interrupted clips':''].filter(Boolean).join(' · ');
  };
  usage.refresh();
  const disk=el('strong',driveName(state.target),'diskName');
  const header=div('panelTitle',el('h2','Recording archive'),button('Disconnect',disconnectDisk,'ghost'));
  const details=div('archiveDetail',div('sectionLabel',disk,summary),usage,issue);
  form.className='limitForm';
  form.insertBefore(mode.label,estimate);
  panels.append(div('panel',header,div('panelBody',details,form)));
  return panels;
}
function playbackSettings(){
  const playback=div('panel',el('h2','Live playback','panelTitle'));
  const options=div('modes');
  function describe(){
    for(const b of options.children)b.setAttribute('aria-pressed',String(b.dataset.mode===playbackMode()));
  }
  for(const [mode,label] of [['direct','Low delay'],['hls','Buffered'],['jpeg','Compatibility']]){
    const b=button(label,()=>{
      displayPrefs().transport=mode;saveDisplay();describe();
    });
    b.dataset.mode=mode;options.append(b);
  }
  describe();
  const idle=el('label','Hide monitor controls after'),delay=el('select');
  for(const seconds of [3,5,10,20])delay.append(new Option(seconds+' seconds',seconds));
  delay.value=displayPrefs().idle;
  delay.onchange=()=>{displayPrefs().idle=+delay.value;saveDisplay();};
  idle.append(delay);
  const body=div('panelBody',options,modeGuide([
    ['Low delay','Fastest response for live viewing and PTZ.'],
    ['Buffered','Adds a few seconds of delay to reduce freezes on Wi-Fi.'],
    ['Compatibility','If video won’t play, try silent images at up to 4 fps. Uses more recorder CPU.']
  ]),idle);
  playback.classList.add('optionPanel');
  body.append(overlayOptions());
  playback.append(body);
  return playback;
}
function modeGuide(entries){
  const guide=el('dl',undefined,'modeGuide');
  for(const [name,help] of entries)guide.append(el('dt',name),el('dd',help));
  return guide;
}
function monitorQualityPanel(){
  return settingsPanel('Monitor quality',
    modeGuide([
      ['Auto','Adapts to tile size and playback performance.'],
      ['Low','Saves bandwidth. Uses High if no low stream is available.'],
      ['High','More detail, higher bandwidth and device load.']
    ]),
    ...monitors().map(m=>qualityOptions(m.id,m.name)));
}
function settings(){
  const adminPage=managing();
  const panels=adminPage?[
    ['users','Users','people',()=>accountPanel(true)],
    ['cameras','Cameras','camera',cameraSettings],
    ['monitors','Monitors','monitor',monitorSettings],
    ['storage','Storage','archive',storageSettings],
    ['recording','Recording','record',recordingSettings],
    ['alerts','Notifications','bell',()=>eventPanel(true)],
    ['activity','Activity','pulse',()=>eventPanel(false)],
    ['diagnostics','Report Logs','settings',diagnosticsPanel],
    ['backups','Backups','preset',backupsPanel],
    ['updates','App updates','download',updatesPanel]
  ]:[
    ...(state.account?[['','My account','people',()=>accountPanel()]]:[]),
    ['viewing','Viewing preferences','settings',personalOptions],
    ['live','Live playback','play',playbackSettings],
    ...(monitors().length?[['quality','Monitor quality','grid',monitorQualityPanel]]:[]),
    ...(!admin()&&(manageExisting()||can('monitor_create'))?[['monitors','Shared monitors','monitor',monitorSettings]]:[])
  ];
  const selected=panels.find(([id])=>id===(view.split('/')[1]||''))||panels[0];
  const actions=adminPage&&selected[0]==='cameras'?[iconLabel('plus','Add camera',()=>editor(),'primary')]:[];
  page('',adminPage?'Admin settings':'Settings','',actions);
  const nav=el('nav',undefined,'adminNav');
  nav.setAttribute('aria-label',adminPage?'Administration':'Personal settings');
  const body=div('settingsSide');
  for(const [id,title,icon,panel] of panels){
    const path=adminPage?'admin/'+id:id?'settings/'+id:'settings';
    const item=iconLabel(icon,title,()=>navTo(path,''));
    if(id===selected[0]){item.setAttribute('aria-current','page');body.append(panel());}
    nav.append(item);
  }
  $('#content').append(div(adminPage?'adminLayout':'adminLayout personalSettings',nav,body));
}
function editor(c){
  edit=c||null;draft=null;revision++;
  $('#editTitle').textContent=c?'Edit '+c.name:'Add a camera';
  const f=$('#editorForm'),i=f.elements;f.reset();
  for(const k of ['name','onvif','onvif_user','profile'])i.namedItem(k).value=c?.[k]??'';
  $('#aspectOptions').open=false;
  for(const key of ['sub_aspect','main_aspect']){
    const sel=i.namedItem(key);
    sel.replaceChildren(...['auto','16:9','4:3','3:2','1:1','9:16','3:4'].map(r=>new Option(r==='auto'?'Original':r,r)));
    sel.value=c?.[key]||'auto';
  }
  for(const key of ['sub_fps','main_fps']){
    const sel=i.namedItem(key);
    sel.replaceChildren(...[0,10,15,20,25].map(fps=>{
      const o=el('option',fps?fps+' fps':'Full (source)');o.value=fps;return o;
    }));
    sel.value=c?.[key]||0;
  }
  $('#monitorChoices').replaceChildren(...monitors().map(m=>{
    const label=el('label',undefined,'check');const choice=el('input');
    choice.type='checkbox';choice.name='monitors';choice.value=m.id;
    choice.checked=c?m.cameras.includes(c.id):$('#monitorEditor').open&&editingMonitor?.id===m.id;
    label.append(choice,el('span',m.name));return label;
  }));
  $('#membership').hidden=!monitors().length;
  if($('#monitorEditor').open){
    $('#monitorChoices').append(el('small','Use Save monitor after setup to apply changes to this monitor.'));
  }
  $('#connection').open=!c;$('#connection').hidden=!!c?.demo;
  for(const k of ['record','audio','transcode','record_h264'])i.namedItem(k).checked=c?.[k]??(k==='record'&&!state.manage_storage);
  i.smooth.checked=!!c?.smooth;i.smooth.onchange=()=>{i.smooth.dataset.touched='yes';};delete i.smooth.dataset.touched;
  i.ptz_axes.value=c?.ptz_axes||'auto';
  i.days.value=c?.days??7;
  i.record.disabled=!state.archive||!state.configured;
  if(i.record.disabled)i.record.checked=false;
  $('#cameraRecording').open=false;
  $('#cameraRecording').hidden=i.record.disabled;
  const summary=()=>$('#planSummary').textContent=i.record.checked?(f.plan.weekly()?'Weekly':'Continuous'):'Off';
  f.plan=planFields(c||{},()=>{i.record.checked=true;summary();});
  $('#inlinePlan').replaceChildren(f.plan.mode,f.plan.group,el('small','Turning off recording also pauses scheduled recording.'));
  if(c?.onvif&&c.detection){
    const hint=el('small',detectionSummary(c));hint.id='inlineEvents';
    const events=button('Camera events',()=>detectionEditor(cam(c.id)),'ghost');
    events.type='button';
    $('#inlinePlan').append(div('detectGroup',events,hint,el('small','Event settings save separately.')));
  }
  i.record.onchange=summary;summary();
  for(const field of [i.days,i.record_h264])field.closest('label').hidden=!state.archive;
  i.days.disabled=!state.retention;
  if(state.manage_storage)i.days.closest('label').hidden=true;
  i.onvif_user.placeholder=c?.onvif_user_set?'Saved (hidden)':'';
  $('#editMode').textContent=!state.archive?'Live only':!state.configured?'Save storage limits first':'';
  i.main.required=!c;i.main.disabled=!!c?.demo;i.sub.disabled=!!c?.demo;
  i.main.placeholder=c?.main_set?'Saved (hidden)':'rtsp://192.168.1.40:554/stream';
  i.sub.placeholder=c?.sub_set?'Saved (hidden)':'rtsp://192.168.1.40:554/sub';
  i.onvif_password.placeholder=c?.onvif_password_set?'Saved (hidden)':'';
  $('#clearSubLabel').hidden=!c?.sub_set||!!c?.demo;
  $('#clearPwLabel').hidden=!c?.onvif_password_set;
  $('#removeCamera').hidden=!c;$('#editError').hidden=true;
  $('#discoveryPanel').hidden=!!c;
  $('#manualFields').open=false;
  $('#discovered').replaceChildren();$('#streamStatus').textContent='';
  $('#discoveryStatus').textContent='Find ONVIF cameras on this local network.';
  $('#streamActions').hidden=!i.onvif.value;
  i.main.required=!!(!c&&$('#manualFields').open);
  $('#probeStatus').textContent='';updateProbe();
  $('#editor').showModal();wakeControls();
}
$('#editor').addEventListener('close',()=>{
  revision++;draft=null;$('#editorForm').reset();wakeControls();
});
function cameraLogin(){
  const i=$('#editorForm').elements;
  const data={id:edit?.id,onvif:i.onvif.value};
  if(i.onvif_user.value)data.onvif_user=i.onvif_user.value;
  if(i.clearPw.checked||i.onvif_password.value)data.onvif_password=i.clearPw.checked?'':i.onvif_password.value;
  return data;
}
function resetDraft(){
  revision++;draft=null;$('#streamStatus').textContent='';$('#probeStatus').textContent='';updateProbe();
}
for(const field of ['onvif','onvif_user','onvif_password','clearPw'])$('#editorForm').elements.namedItem(field).addEventListener('input',resetDraft);
$('#editClose').onclick=()=>$('#editor').close();
function updateProbe(){
  const i=$('#editorForm').elements;
  const hasMain=!!(draft||i.main.value||(edit&&!edit.demo&&edit.main_set));
  const hasSub=!!(!i.clearSub.checked&&(i.sub.value||(draft?draft.sub_set:edit&&!edit.demo&&edit.sub_set)));
  i.sub_fps.disabled=!hasSub&&!edit?.demo;
  $('#probeActions').hidden=(!hasMain&&!hasSub)||state.demo;
  $('#testMainStream').hidden=!hasMain;
  $('#testSubStream').hidden=!hasSub;
}
for(const k of ['main','sub','clearSub'])$('#editorForm').elements.namedItem(k).addEventListener('input',()=>{
  revision++;$('#probeStatus').textContent='';updateProbe();
});
function applyCompatibility(i,mainCodec='',subCodec=''){
  const convert=(name)=>['hevc','h265','h.265','mjpeg','jpeg','mpeg4','av1','vp8','vp9'].includes(String(name).toLowerCase());
  if(convert(mainCodec)||convert(subCodec))i.transcode.checked=true;
  if(convert(mainCodec))i.record_h264.checked=true;
  return convert(mainCodec)||convert(subCodec);
}
async function probeStream(quality){
  const i=$('#editorForm').elements;
  const rev=revision;
  const n=$('#probeStatus');n.textContent='Checking for video…';
  const buttons=[$('#testMainStream'),$('#testSubStream')];buttons.forEach(b=>b.disabled=true);
  try{
    const r=await api('/api/test-stream',{id:edit?.id,draft:draft?.draft,quality,url:i.namedItem(quality).value.trim()});
    if(rev!==revision)return;
    const compat=quality==='main'?applyCompatibility(i,r.codec):applyCompatibility(i,'',r.codec);
    n.textContent=(quality==='main'?'Main':'Low-bandwidth')+' stream works · '+r.width+' × '+r.height+' · '+r.codec.toUpperCase()+(compat?' · Browser-compatible H.264 conversion selected.':'');
  }catch(e){if(rev===revision)n.textContent=e.message;}
  finally{buttons.forEach(b=>b.disabled=false);}
}
$('#testMainStream').onclick=()=>probeStream('main');
$('#testSubStream').onclick=()=>probeStream('sub');

$('#manualCamera').onclick=()=>{
  $('#manualFields').open=true;
  $('#editorForm').elements.main.focus();
};
$('#editorForm').elements.onvif.addEventListener('input',e=>{$('#streamActions').hidden=!e.target.value;});
$('#findCameras').onclick=async ()=>{
  const b=$('#findCameras'),results=$('#discovered'),status=$('#discoveryStatus');
  b.disabled=true;results.replaceChildren();status.textContent='Looking for ONVIF cameras on this network…';
  try{
    const r=await api('/api/discover',{});
    if(r.demo){status.textContent='Demo mode does not search the network.';return;}
    const entered=new Set(state.cameras.map(x=>x.host));
    // Keep discovery's numeric IP order within each group.
    r.cameras.sort((a,b)=>Number(entered.has(a.ip))-Number(entered.has(b.ip)));
    for(const c of r.cameras){
      const already=entered.has(c.ip);
      const label=div('',el('strong',c.name),el('small',c.ip+(already?' · Already added':'')));
      const pick=button('Use camera',()=>{
        const i=$('#editorForm').elements;
        resetDraft();i.onvif.value=c.endpoint;if(!i.name.value)i.name.value=c.name==='ONVIF camera'?'Camera '+c.ip.split('.').at(-1):c.name;
        $('#streamActions').hidden=false;
        status.textContent='Enter the ONVIF credentials to load streams.';
        i.onvif_user.focus();
      },'ghost');
      pick.disabled=already;
      results.append(div('row',label,pick));
    }
    status.textContent=r.cameras.length?r.cameras.length+' found · '+r.cameras.filter(c=>!entered.has(c.ip)).length+' new':'No replies. Check that ONVIF is enabled and the NVR is on the same camera network, or enter the stream manually.';
  }catch(e){status.textContent=e.message;}
  finally{b.disabled=false;}
};
$('#loadStreams').onclick=async ()=>{
  const i=$('#editorForm').elements,b=$('#loadStreams'),n=$('#streamStatus');
  resetDraft();const rev=revision;
  b.disabled=true;n.textContent='Reading profiles from this camera…';
  try{
    const r=await api('/api/camera-streams',cameraLogin());
    if(rev!==revision)return;
    draft=r;i.main.value='';i.sub.value='';i.clearSub.checked=false;
    i.profile.value=r.profile;updateProbe();
    const compat=applyCompatibility(i,r.main_codec,r.sub_codec);
    n.textContent=(r.sub_set?'Main and low-bandwidth streams loaded.':'Main stream loaded.')+(compat?' Browser-compatible H.264 conversion selected.':'');
  }catch(e){if(rev===revision){n.textContent=e.message;$('#manualFields').open=true;}}
  finally{b.disabled=false;}
};

function editError(msg){const n=$('#editError');n.textContent=msg;n.hidden=false;n.scrollIntoView({block:'nearest'});}
$('#editorForm').onsubmit=async e=>{
  e.preventDefault();const form=e.currentTarget,i=form.elements;const data={...cameraLogin(),draft:draft?.draft,days:+i.days.value,main_fps:+i.main_fps.value,sub_fps:+i.sub_fps.value};
  if(edit)data.id=edit.id;
  if(edit||i.smooth.dataset.touched)data.smooth=i.smooth.checked;
  if(!edit&&!draft&&!i.main.value){editError('Find the camera and load its stream, or enter its main RTSP URL manually.');return;}
  data.monitor_ids=Array.from($('#monitorChoices').querySelectorAll('input:checked'),n=>n.value);
  for(const k of ['name','profile','ptz_axes'])data[k]=i.namedItem(k).value;
  for(const k of ['record','audio','transcode','record_h264'])data[k]=i.namedItem(k).checked;
  for(const k of ['main','sub'])if(i.namedItem(k).value)data[k]=i.namedItem(k).value;
  if(i.record.disabled)delete data.record;
  else{
    try{data.schedule=form.plan.read();}catch(e){editError(e.message);return;}
    if(data.record&&!edit?.record&&!await confirmAction('Enable '+(data.schedule?'scheduled':'continuous')+' recording for this camera?'+(state.loop?' Loop recording can recycle older unlocked clips.':''),'Enable recording?','Enable recording'))return;
    if(edit&&edit.record===data.record&&JSON.stringify(edit.schedule)===JSON.stringify(data.schedule)){
      delete data.schedule;delete data.record;
    }
  }
  for(const key of ['sub_aspect','main_aspect'])data[key]=i.namedItem(key).value;
  if(i.clearSub.checked)data.sub='';
  if(i.clearPw.checked)data.onvif_password='';
  const submit=form.querySelector('[type=submit]');submit.disabled=true;
  try{
    // The new device is saved immediately. Membership in the open monitor
    // stays a draft until Save monitor, just like all the other checkboxes.
    const target=$('#monitorEditor').open?editingMonitor?.id:null;
    const include=target&&data.monitor_ids.includes(target);
    if(include)data.monitor_ids=data.monitor_ids.filter(id=>id!==target);
    const result=await api('/api/cameras',data);
    if(data.id)stills.delete(data.id);
    if(edit)capabilityCache.delete(edit.id);
    $('#editor').close();await refresh();
    if($('#monitorEditor').open){
      if(include&&target===editingMonitor.id)ordered.push(result.id);
      drawMembers();$('#addToMonitor').hidden=state.cameras.length>=16;
      const member=$('#members [data-id="'+result.id+'"] input');
      member?.focus();member?.scrollIntoView({block:'center'});
      return;
    }
    if($('#focus').open){
      const c=cam(data.id);
      closeFocus();$('#focus').close();
      // Refresh the focused player with the saved profile after the close handler.
      if(c)$('#focus').addEventListener('close',()=>openFocus(c),{once:true});
    }else render();
    note('Camera saved.',true);
  }
  catch(e){editError(e.message);}finally{submit.disabled=false;}
};
$('#removeCamera').onclick=async ()=>{
  if(!edit||!await confirmAction(state.loop?'Remove this camera? Its existing clips remain eligible for loop recording.':state.retention?'Remove this camera? Existing clips remain subject to retention.':'Remove this camera? Existing clips will be kept.'))return;
  try{await api('/api/cameras',{id:edit.id,action:'remove'});$('#editor').close();if($('#focus').open)$('#focus').close();await refresh();render();note('Camera removed.',true);}
  catch(e){editError(e.message);}
};
let archiveTab='video',photoOrder='new';
function photoCard(item,path,t,dl){
  const frame=button('',()=>{
    closeFocus();
    const dialog=$('#focus'),large=el('img',undefined,'playback');
    large.alt=item.name;large.src=path;
    dialog.setAttribute('aria-label',item.name+' snapshot');
    $('#focusTitle').textContent=item.name+' · '+t.toLocaleString();
    setDockIcon($('#focusClose'),'close','Close snapshot');$('#focusClose').title='Close';
    $('#focusBody').append(large);
    dialog.showModal();
  },'photoOpen');
  frame.setAttribute('aria-label','View snapshot of '+item.name);
  const img=el('img');img.alt='';img.loading='lazy';img.src=path;
  img.onerror=()=>frame.replaceChildren(el('span','Image unavailable'));
  frame.append(img);
  const remove=dockButton('trash','Delete snapshot',async()=>{
    if(!await confirmAction('Permanently delete this snapshot of '+item.name+' from '+t.toLocaleString()+'?'))return;
    remove.disabled=true;
    try{
      await api('/api'+path,{confirm:true});
      if(recordPage&&document.querySelectorAll('.photoOpen').length===1)recordPage--;
      render();
    }catch(e){remove.disabled=false;note(e.message);}
  });
  remove.hidden=!admin();remove.title='Delete snapshot';
  dl.replaceChildren(dockButton('download','Download',null).firstChild,el('span','Download'));
  dl.setAttribute('aria-label','Download '+item.name+' at '+t.toLocaleTimeString());
  return div('lockedRow photoCard',frame,div('lockedLabel',el('strong',item.name),el('small',t.toLocaleTimeString())),dl,remove);
}
async function recordings(g){
  page('','Recordings','',[]);
  if(!state.archive){
    const glyph=dockButton('archive','Archive',null).firstChild;
    $('#content').append(div('archiveEmpty',div('archiveIcon',glyph),el('h2','Live only · No recordings'),
      el('p',state.manage_storage?'Set up storage to save snapshots or record video.':'Recording is off. No recording disk is configured.'),
      state.manage_storage?button('Set up storage',()=>storageDialog(),'primary'):admin()?iconLabel('settings','Storage settings',()=>navTo('admin/storage',''),'ghost'):el('small','Contact an administrator to set up storage.')));
    return;
  }
  const types=div('modes archiveTypes');
  const sections=[['video','Video'],['events','Events'],['snapshots','Snapshots']];
  if(admin())sections.push(['locked','Locked']);
  else if(archiveTab==='locked')archiveTab='video';
  for(const [value,title] of sections){
    const option=button(title,()=>{archiveTab=value;recordPage=0;render();});
    if(value==='locked')option.title='Locked clips';
    option.setAttribute('aria-pressed',String(value===archiveTab));types.append(option);
  }
  if(archiveTab==='video'){
    disposePlayback=mountPlayback($('#content'),types);
    return;
  }
  $('.pageHead .title').append(types);
  if(archiveTab==='events'){disposePlayback=mountDetections($('#content'));return;}
  if(archiveTab==='locked'){
    disposePlayback=mountLockedClips($('#content'));
    return;
  }
  const {camera,date,sort,filters}=archiveFilters(()=>render());
  camera.append(new Option('All cameras',''));
  for(const c of [...state.cameras,...state.removed].sort((a,b)=>byName.compare(a.name,b.name)))camera.append(new Option(c.name,c.id));
  camera.value=recordCamera;date.value=recordDate;sort.value=photoOrder;
  camera.onchange=date.onchange=sort.onchange=()=>{
    recordCamera=camera.value;recordDate=date.value;photoOrder=sort.value;recordPage=0;render();
  };
  const list=div('savedClips'),summary=el('small','Loading snapshots…');
  summary.setAttribute('role','status');
  $('#content').append(filters,summary,list);
  const query=new URLSearchParams({camera:recordCamera,page:recordPage,order:photoOrder});
  if(recordDate){
    const start=new Date(recordDate+'T00:00:00'),end=new Date(start);
    end.setDate(end.getDate()+1);
    query.set('from',String(Math.floor(start.getTime()/1000)));
    query.set('to',String(Math.floor(end.getTime()/1000)));
  }
  try{
    const r=await api('/api/snapshots?'+query);
    if(g!==generation)return;
    list.replaceChildren();
    summary.textContent=r.total+' snapshot'+(r.total===1?'':'s')+' · Saved until deleted by an administrator';
    if(!r.items.length)list.append(div('empty',el('strong','No snapshots for this view.'),el('p','Try another camera or date, or save a snapshot from live video.')));
    let group;
    for(const item of r.items){
      const t=new Date(item.ended_at*1000);
      if(archiveDay(t)!==group){group=archiveDay(t);list.append(el('h2',group));}
      const path='/snapshots/'+item.camera+'/'+item.id;
      const dl=el('a','Download','action');dl.href=path+'?download=1';dl.download=item.id;
      list.append(photoCard(item,path,t,dl));
    }
    if(!recordPage&&!r.more)return;
    const prev=button('Previous',()=>{recordPage--;render();},'ghost');prev.disabled=recordPage===0;
    const next=button('Next',()=>{recordPage++;render();},'ghost');next.disabled=!r.more;
    $('#content').append(div('pagination',prev,el('span','Page '+(recordPage+1)),next));
  }catch(e){if(g===generation)summary.textContent=e.message;}
}
(async ()=>{
  initAlertLink();
  [view,room]=decodeHash();
  let connected=false;
  async function poll(){
    try{
      if(updateDialog)return;
      await refresh();
      if(updateDialog)return;
      if(!connected)note('');
      if((!connected||(view!=='recordings'&&renderedConfig!==configSignature()))&&!document.querySelector('dialog[open]'))render();
      connected=true;
    }catch{
      if(updateDialog)return;
      connected=false;updateAlerts(true);
      for(const n of document.querySelectorAll('[data-home-status]'))homeStatus(n,null);
      $('#health').hidden=false;$('#health').textContent='Disconnected';$('#health').classList.add('fault');
      for(const n of document.querySelectorAll('[data-camera-status]')){n.textContent='Unknown';n.dataset.state='unknown';}
    }finally{setTimeout(poll,connected?10000:3000);}
  }
  poll();
})();
