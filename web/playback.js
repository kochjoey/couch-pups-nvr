'use strict';

// One wall clock drives every visible tile. Keep only navigation preferences
// when returning from Snapshots. Media elements and timers belong to this view.
const playbackPosition={day:'',at:null,selected:null,monitor:'',focus:'',solo:false,span:900,speed:1};
function mountPlayback(host,types){
  const saved=playbackPosition;
  saved.solo=false;
  const shortView=matchMedia('(max-height:500px) and (orientation:landscape)');
  let density=24;
  try{density=clampDensity(Number(localStorage.getItem('nvr.timelineHeight')??24));}catch{}
  function clampDensity(n){return Number.isFinite(n)?Math.min(40,Math.max(8,n)):24;}
  const dayKey=d=>[d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-');
  const today=()=>dayKey(new Date());
  const clockAt=t=>new Date(t*1000).toTimeString().slice(0,8);
  const clamp=(n,min,max)=>Math.max(min,Math.min(max,n));
  const pct=f=>(100*f)+'%';
  let order=displayPrefs().playbackOrder;
  function cameras(){
    const rows=[...state.cameras,...(state.removed||[])].sort((a,b)=>byName.compare(a.name,b.name));
    if(!order.length)return rows;
    const rank=new Map(order.map((id,i)=>[id,i]));
    return rows.sort((a,b)=>(rank.get(a.id)??Infinity)-(rank.get(b.id)??Infinity));
  }
  // A timeline link supplies a clip name or null for a timestamp. Both
  // temporarily open one camera without replacing the user's usual grid.
  let jumpClip=saved.jump;
  delete saved.jump;
  const gridKey='nvr.playbackGrid.'+(state.account?.name||'local');
  if(jumpClip===undefined){
    let grid;
    try{grid=JSON.parse(localStorage.getItem(gridKey));}catch{}
    if(grid){
      const valid=new Set(cameras().map(c=>c.id));
      const selected=Array.isArray(grid.ids)?grid.ids.filter(id=>valid.has(id)).slice(0,16):[];
      saved.selected=selected.length?selected:null;
      saved.monitor=typeof grid.monitor==='string'?grid.monitor:'';
    }
  }
  function selectGrid(chosen,monitor=''){
    saved.selected=chosen;saved.monitor=monitor;
    try{localStorage.setItem(gridKey,JSON.stringify({ids:chosen,monitor}));}
    catch{note('Playback camera choices will last until you reload this page.');}
  }
  const name=id=>cam(id)?.name||state.removed?.find(c=>c.id===id)?.name||'Removed camera';
  const path=(cid,clip)=>'/media/'+cid+'/'+clip[0];
  const endOf=c=>c[1]+c[2];
  let dayStart,dayEnd,left,span,at=saved.at,tracks={},versions={},ids=[],tiles=new Map();
  // The default download target isn't an explicit tile selection.
  let picked='',markers=[],markerRows=[],markerVersion='';
  let playing=false,lastTick=0,frame,refreshTimer,request=0,disposed=false;
  let drag=null,lastPreview=0,initial=true,available=[],first,last,longest=0;
  const cleanup=new AbortController();
  const listen=(target,event,callback)=>target.addEventListener(event,callback,{signal:cleanup.signal});
  function tool(icon,label,fn){
    const b=dockButton(icon,label,fn);b.title=label;return b;
  }
  function select(label,choices){
    const n=el('select');n.setAttribute('aria-label',label);n.title=label;
    for(const [value,title] of choices)n.append(new Option(title,value));
    return n;
  }
  const shell=div('review');
  const date=el('input');date.type='date';date.setAttribute('aria-label','Recording day');
  date.value=saved.day||today();date.max=today();
  date.onchange=()=>{if(date.value&&date.validity.valid)loadDay(true);else date.value=saved.day;};
  const prevDay=tool('left','Previous day',()=>changeDay(-1));
  const nextDay=tool('right','Next day',()=>changeDay(1));
  const latest=iconLabel('latest','Latest',()=>{
    date.value=today();saved.at=at=null;loadDay(true);
  });
  latest.title='Latest completed footage';
  const refresh=tool('reset','Refresh',()=>{loadDay(false);loadLocks();});
  const backGrid=iconLabel('back','Back to grid',leaveSolo);
  backGrid.classList.add('backGrid');backGrid.hidden=true;
  const picker=div('reviewPicker');
  const menu=div('cameraMenu');menu.hidden=true;menu.id='playbackMenu';
  const choose=iconLabel('grid','Cameras',()=>toggleMenu(menu.hidden));
  choose.classList.add('cameraDropdown');choose.setAttribute('aria-controls',menu.id);
  choose.setAttribute('aria-expanded','false');
  choose.append(tool('down','Choose',null).firstChild);
  picker.append(choose,menu);
  const full=tool('expand','Full screen',async()=>{
    try{
      if(document.fullscreenElement)await document.exitFullscreen();
      else await shell.requestFullscreen();
    }catch{status.textContent='Full screen unavailable in this browser.';}
  });
  full.hidden=!shell.requestFullscreen;
  listen(document,'fullscreenchange',()=>{
    full.title=document.fullscreenElement?'Exit full screen':'Full screen';
    full.setAttribute('aria-label',full.title);
  });
  const dayTools=div('reviewGroup dayTools',prevDay,date,nextDay,latest,refresh);
  const viewTools=div('reviewGroup viewTools',picker,full);
  const bar=div('reviewBar',backGrid,types,dayTools,viewTools);
  const stage=div('reviewStage');
  const layout=layoutButton('playback',stack=>{
    stage.classList.toggle('stacked',stack);
    if(!stack)stage.scrollTop=0;
  });
  viewTools.insertBefore(layout,full);
  const status=el('p','','reviewStatus');status.setAttribute('role','status');

  const time=el('input');time.type='time';time.step=1;
  time.title='Go to local time';time.setAttribute('aria-label',time.title);
  time.onchange=()=>{
    if(!time.value)return;
    const target=new Date(saved.day+'T'+time.value).getTime()/1000;
    if(Number.isFinite(target))seek(target,true);
  };
  const play=tool('play','Play',toggle);
  play.classList.add('reviewPlay');
  const jump=displayPrefs().skip;
  const skip=(seconds)=>{
    const title=(seconds>0?'Forward':'Back')+' '+jump+' seconds';
    const b=tool('reset',title,()=>seek(at+seconds,true));
    b.setAttribute('aria-keyshortcuts',seconds>0?'ArrowRight':'ArrowLeft');
    b.title=b.dataset.tip=title+(seconds>0?' (→)':' (←)');
    b.classList.add('tenSeconds');if(seconds>0)b.classList.add('forward');
    b.append(el('span',String(jump)));return b;
  };
  const previous=tool('previous','Previous clip',()=>moveClip(-1));
  const next=tool('next','Next clip',()=>moveClip(1));
  const transport=div('transport',previous,skip(-jump),play,skip(jump),next);
  const speed=select('Playback speed',[.25,.5,1,1.5,2,4].map(x=>[x,x+'×']));
  speed.value=saved.speed;
  speed.onchange=()=>{saved.speed=+speed.value;sync();};
  const prefs=displayPrefs();
  const listening=new Set(prefs.rememberAudio?prefs.reviewAudio:[]);
  function saveSound(){
    if(prefs.rememberAudio){prefs.reviewAudio=[...listening];saveDisplay();}
    sync();
  }
  const soundMenu=div('cameraMenu soundMenu');
  soundMenu.id='playbackAudio';soundMenu.hidden=true;
  const sound=iconLabel('mute','Audio',()=>toggleSound(soundMenu.hidden));
  sound.classList.add('soundChoice');
  sound.setAttribute('aria-controls',soundMenu.id);
  sound.setAttribute('aria-expanded','false');
  const soundPicker=div('soundPicker',sound,soundMenu);
  const muteAll=button('Mute all',()=>{listening.clear();saveSound();},'ghost');
  const soundRows=new Map();
  let soundState='';
  function toggleSound(open){
    soundMenu.hidden=!open;
    sound.setAttribute('aria-expanded',String(open));
    soundRows.clear();
    if(!open)return;
    toggleMenu(false);
    soundMenu.replaceChildren(div('soundHead',el('strong','Playback audio'),muteAll));
    for(const id of shown()){
      const check=el('input');check.type='checkbox';
      check.setAttribute('aria-label','Listen to '+name(id));
      check.onchange=()=>{
        if(check.checked)listening.add(id);else listening.delete(id);
        saveSound();
      };
      const note=el('small');
      const only=button('Only',()=>{listening.clear();listening.add(id);saveSound();},'ghost');
      only.setAttribute('aria-label','Listen only to '+name(id));
      only.hidden=saved.solo||ids.length===1;
      const label=el('label',undefined,'playbackOption');
      label.append(check,el('span',name(id)),note);
      soundMenu.append(div('soundRow',label,only));
      soundRows.set(id,{check,note,only});
    }
    soundState='';updateSound();
  }
  function updateSound(){
    const sources=shown().filter(id=>listening.has(id));
    const audible=sources.filter(id=>clipAt(id,at)?.[3]);
    const key=sources.join()+':'+audible.join();
    if(key!==soundState){
      soundState=key;
      const label=audible.length?'Audio · '+audible.length:'Audio';
      setDockIcon(sound,audible.length?'sound':'mute','Playback audio');
      delete sound.dataset.tip;
      sound.append(el('span',label),tool('down','Choose',null).firstChild);
      sound.title=audible.length?'Listening to '+audible.map(name).join(', '):'Choose playback audio';
      sound.classList.toggle('listening',!!audible.length);
      muteAll.disabled=!listening.size;
    }
    for(const [id,{check,note,only}] of soundRows){
      const clip=clipAt(id,at);
      const checked=listening.has(id),disabled=!checked&&!clip?.[3];
      if(check.checked!==checked)check.checked=checked;
      if(check.disabled!==disabled)check.disabled=disabled;
      if(only.disabled!==!clip?.[3])only.disabled=!clip?.[3];
      const text=!clip?'No footage':!clip[3]?'No audio':'';
      if(note.textContent!==text)note.textContent=text;
    }
  }
  function closeSoundOutside(e){
    if(!soundMenu.hidden&&!soundPicker.contains(e.target))toggleSound(false);
  }
  listen(document,'pointerdown',closeSoundOutside);
  listen(document,'focusin',closeSoundOutside);
  const trim=iconLabel('trim','Export range',()=>toggleRange(rangeBar.hidden));
  trim.classList.add('rangeToggle');trim.setAttribute('aria-pressed','false');trim.title='Export range';
  const download=el('a',undefined,'action reviewDownload');
  download.append(tool('download','Download',null).firstChild,el('span','Clip'));
  download.setAttribute('aria-label','Download');
  const zoom=select('Timeline range',[[0,'Full day'],[21600,'6 hours'],[3600,'1 hour'],[900,'15 min'],[300,'5 min'],[60,'1 min']]);
  function showZoom(){
    const n=saved.span;
    zoom.querySelector('.customZoom')?.remove();
    if(![...zoom.options].some(o=>+o.value===n)){
      const label=n<3600?Math.round(n/60)+' min':(n/3600).toFixed(1)+' hr';
      const custom=new Option(label,n);custom.className='customZoom';zoom.append(custom);
    }
    zoom.value=n;
  }
  showZoom();
  zoom.onchange=()=>{saved.span=+zoom.value;showZoom();center();};
  const back=tool('left','Earlier on timeline',()=>seek(at-span*.8,true));
  const ahead=tool('right','Later on timeline',()=>seek(at+span*.8,true));
  const markerButton=tool('filter','Filter timeline events',chooseMarkers);
  markerButton.classList.add('markerFilter');
  const controls=div('reviewControls',div('reviewGroup',time,back,zoom,ahead),transport,
    div('reviewGroup',markerButton,speed,soundPicker,download,trim));
  markerButton.setAttribute('aria-haspopup','dialog');
  function updateMarkerButton(){
    const types=displayPrefs().markerTypes;
    markerButton.classList.toggle('filtered',!!types);
    const selection=types?types.map(k=>eventTypes[k]).join(', ')||'Hidden':'All types';
    markerButton.title=markerButton.dataset.tip='Filter timeline events · '+selection;
    markerButton.setAttribute('aria-description',markerButton.title);
  }
  updateMarkerButton();
  listen(document,'markerchange',()=>{updateMarkerButton();if(available.length)drawTracks();});
  function chooseMarkers(){
    const dialog=el('dialog',undefined,'markerEditor');
    dialog.setAttribute('aria-label','Timeline events');
    const selected=displayPrefs().markerTypes;
    const boxes=new Map(),items=div('markerOptions');
    for(const [k,title] of Object.entries(eventTypes)){
      const row=checkSetting(title,!selected||selected.includes(k),()=>{});
      row.classList.add('eventKey',k);
      row.lastChild.prepend(eventGlyph(k));items.append(row);
      boxes.set(k,row.firstChild);
    }
    const all=value=>boxes.forEach(box=>box.checked=value);
    const apply=button('Apply',()=>{
      const chosen=[...boxes].filter(([,box])=>box.checked).map(([key])=>key);
      savePreference('markerTypes',chosen.length===boxes.size?null:chosen);
      dialog.close();updateMarkerButton();drawTracks();
    },'primary');
    dialog.append(div('dialogHead',el('h2','Timeline events'),tool('close','Close',()=>dialog.close())),
      div('panelBody',div('buttons',button('Select all',()=>all(true),'ghost'),button('Clear selection',()=>all(false),'ghost')),items),
      div('formActions',button('Cancel',()=>dialog.close(),'ghost'),apply));
    dialog.onclose=()=>dialog.remove();
    shell.append(dialog);dialog.showModal();
  }
  const labels=div('laneLabels'),ruler=div('reviewRuler'),bands=div('laneBands');
  const cursor=div('reviewCursor'),tip=el('span','','reviewTip');tip.hidden=true;
  const strip=div('reviewStrip',ruler,bands,cursor,tip);
  strip.setAttribute('role','slider');strip.tabIndex=0;strip.setAttribute('aria-label','Recording timeline');
  const timeline=div('reviewTimeline',labels,strip);
  const grip=div('timelineGrip');
  grip.setAttribute('role','separator');grip.setAttribute('aria-label','Timeline height');
  grip.setAttribute('aria-orientation','horizontal');grip.tabIndex=0;
  grip.setAttribute('aria-valuemin','8');grip.setAttribute('aria-valuemax','40');
  grip.title='Drag to resize or click to collapse';
  const rangeBar=div('rangeBar');rangeBar.hidden=true;
  const selection=div('timeSelection');selection.hidden=true;
  const startGrip=div('rangeHandle startHandle'),endGrip=div('rangeHandle endHandle');
  selection.append(startGrip,endGrip);strip.append(selection);
  const bottom=div('reviewBottom',grip,controls,rangeBar,timeline);
  const lockError=el('p','','reviewStatus');lockError.setAttribute('role','alert');
  shell.append(bar,status,lockError,stage,bottom);host.append(shell);
  const resize=new ResizeObserver(()=>{if(span)drawTracks();});
  resize.observe(strip);

  function toggleMenu(open){
    if(open)fillMenu();
    menu.hidden=!open;
    choose.setAttribute('aria-expanded',String(open));
  }
  listen(document,'pointerdown',e=>{if(!menu.hidden&&!picker.contains(e.target))toggleMenu(false);});
  listen(document,'focusin',e=>{if(!menu.hidden&&!picker.contains(e.target))toggleMenu(false);});
  function setOrder(next,focusId){
    order=next;
    savePreference('playbackOrder',next);
    const scroll=menu.scrollTop;
    saved.selected=ids.slice();
    rebuild();fillMenu();menu.scrollTop=scroll;
    const target=[...menu.querySelectorAll('input')].find(n=>n.value===focusId);
    (target||menu.querySelector('input'))?.focus({preventScroll:true});
  }
  function moveCamera(id,by){
    const other=ids[ids.indexOf(id)+by];
    if(!other)return;
    const next=cameras().map(c=>c.id);
    const a=next.indexOf(id),b=next.indexOf(other);
    [next[a],next[b]]=[next[b],next[a]];
    setOrder(next,id);
  }
  function fillMenu(){
    menu.replaceChildren();
    const list=div('playbackOptions');
    if(!saved.solo){
      const presets=div('playbackPresets');
      const use=(chosen,monitor='')=>{
        selectGrid(chosen,monitor);picked='';
        toggleMenu(false);rebuild();choose.focus();
      };
      const withClips=cameras().filter(c=>tracks[c.id]?.length).map(c=>c.id);
      const recorded=button('All with footage',()=>use(withClips),'ghost');
      recorded.disabled=!withClips.length||withClips.length>16;presets.append(recorded);
      for(const monitor of monitors()){
        const group=monitor.cameras.filter(id=>cam(id));
        if(group.length)presets.append(button(monitor.name,()=>use(group,monitor.id),'ghost'));
      }
      menu.append(el('small','Quick selections'),presets);
    }
    for(const c of cameras()){
      if(saved.solo&&!ids.includes(c.id))continue;
      const row=el('label',undefined,'playbackOption'),check=el('input');
      check.type=saved.solo?'radio':'checkbox';check.name='playbackCamera';check.value=c.id;
      check.checked=saved.solo?saved.focus===c.id:ids.includes(c.id);
      check.onchange=()=>{
        if(saved.solo){toggleMenu(false);focusCamera(c.id);choose.focus();return;}
        selectGrid(check.checked?[...ids,c.id]:ids.filter(id=>id!==c.id));
        rebuild();updateChecks();
      };
      check.setAttribute('aria-label',c.name);
      row.append(check,el('span',c.name));
      if(!tracks[c.id]?.length)row.append(el('small','No clips'));
      if(saved.solo)list.append(row);
      else{
        const item=div('gridOption',row);
        for(const [direction,by] of [['up',-1],['down',1]]){
          const b=dockButton(direction,'Move '+c.name+' '+direction,()=>moveCamera(c.id,by));
          b.title='Move '+direction;b.dataset.by=by;delete b.dataset.tip;
          item.append(b);
        }
        list.append(item);
      }
    }
    if(saved.solo)menu.append(el('small','Switch camera'));
    else{
      const reset=button('Reset A–Z',()=>setOrder([]),'ghost');
      reset.hidden=!order.length;
      menu.append(div('gridOrder',el('small',order.length?'Your camera order':'Grid cameras · A–Z'),reset));
    }
    menu.append(list);
    updateChecks();
  }
  function updateChecks(){
    if(saved.solo)return;
    for(const box of menu.querySelectorAll('input')){
      const i=ids.indexOf(box.value);
      box.checked=i>=0;
      box.disabled=box.checked?ids.length===1:ids.length>=16;
      for(const b of box.closest('.gridOption').querySelectorAll('button')){
        b.hidden=i<0;b.disabled=!ids[i+Number(b.dataset.by)];
      }
    }
  }
  function leaveSolo(){
    saved.solo=false;toggleMenu(false);rebuild();
    tiles.get(saved.focus)?.node.querySelector('.reviewPick')?.focus({preventScroll:true});
  }
  function enterSolo(id){
    saved.focus=id;saved.solo=true;toggleMenu(false);rebuild();
    backGrid.focus({preventScroll:true});
  }

  let resizing=null;
  function setDensity(value,persist=false){
    const wasCompact=timeline.classList.contains('compact');
    density=clampDensity(value);
    const compact=density<=11;
    timeline.classList.toggle('compact',compact);
    timeline.style.setProperty('--laneHeight',(compact?14:density)+'px');
    grip.setAttribute('aria-valuenow',Math.round(density));
    grip.setAttribute('aria-valuetext',compact?'Combined timeline':Math.round(density)+' pixels per camera');
    if(wasCompact!==compact){timeline.scrollTop=0;drawTracks();}
    if(persist)try{localStorage.setItem('nvr.timelineHeight',String(density));}catch{}
  }
  grip.onpointerdown=e=>{
    if(e.button!==0)return;
    resizing={y:e.clientY,height:density,id:e.pointerId};
    grip.setPointerCapture(e.pointerId);
  };
  grip.onpointermove=e=>{
    if(resizing?.id!==e.pointerId)return;
    const dy=resizing.y-e.clientY;
    if(Math.abs(dy)>3)resizing.moved=true;
    if(resizing.moved)setDensity(resizing.height+dy/Math.max(1,Math.min(5,shown().length)));
  };
  grip.onpointerup=e=>{
    if(resizing?.id!==e.pointerId)return;
    setDensity(resizing.moved?density:density<=11?24:8,true);resizing=null;
  };
  grip.onlostpointercapture=()=>{resizing=null;};
  grip.onkeydown=e=>{
    const values={ArrowUp:density+4,ArrowDown:density-4,Home:8,End:40,Enter:density<=11?24:8,' ':density<=11?24:8};
    if(!Object.hasOwn(values,e.key))return;
    e.preventDefault();e.stopPropagation();setDensity(values[e.key],true);
  };
  let tallDensity=density;
  listen(shortView,'change',()=>{if(shortView.matches)tallDensity=density;setDensity(shortView.matches?8:tallDensity);});
  setDensity(shortView.matches?8:density);

  // The selection is in wall time. Zooming, panning or a timeline refresh
  // only changes its visible portion, never the two export endpoints.
  let rangeCamera='',from=0,to=0,edge='',anchor=0,task='',revision=0,pollTimer;
  function endpoint(title,side){
    const input=el('input');input.type='time';input.step=1;input.setAttribute('aria-label',title);
    input.onchange=()=>{
      if(!input.value){validateRange();return;}
      let t=new Date(saved.day+'T'+input.value).getTime()/1000;
      if(side==='end'&&t===dayStart&&from>dayStart)t=dayEnd;
      if(side==='start')from=t;else to=t;
      previewEdge(side);validateRange();
    };
    const label=el('label',side==='start'?'Start':'End');label.append(input);
    rangeBar.append(label);return input;
  }
  const exportName=select('Export camera',[]);
  exportName.className='exportName';
  exportName.onchange=()=>{
    picked=saved.focus=rangeCamera=exportName.value;
    drawTracks();sync();validateRange();
  };
  rangeBar.append(exportName);
  const startTime=endpoint('Export start','start'),endTime=endpoint('Export end','end');
  const length=el('span','','exportLength');
  const report=el('small','','exportReport');report.setAttribute('role','status');
  const save=button('Download MP4',startExport,'primary');
  const ready=el('a','Save MP4','action');ready.hidden=true;
  const closeRange=tool('close','Cancel export',()=>toggleRange(false));
  rangeBar.append(length,report,save,ready,closeRange);
  function toggleRange(open){
    if(!open){
      revision++;clearTimeout(pollTimer);
      if(task&&task!=='starting')api(task+'/cancel',{}).catch(()=>{});
      task='';rangeCamera='';edge='';
      selection.hidden=rangeBar.hidden=true;ready.hidden=true;save.hidden=false;
      exportName.disabled=startTime.disabled=endTime.disabled=false;
      trim.setAttribute('aria-pressed','false');
      return;
    }
    pause();
    rangeCamera=saved.focus;
    exportName.replaceChildren(...shown().map(id=>new Option(name(id),id)));
    exportName.value=rangeCamera;
    const clip=clipAt(rangeCamera,at);
    from=clip?Math.max(Math.floor(at),Math.ceil(clip[1])):Math.floor(at);
    to=Math.min(dayEnd,from+30);
    if(clip){
      const rows=tracks[rangeCamera];
      let stop=endOf(clip);
      for(let i=rows.indexOf(clip)+1;i<rows.length&&rows[i][1]<=stop+.002;i++)stop=endOf(rows[i]);
      to=Math.min(to,Math.floor(stop));
      if(to<=from)from=Math.max(dayStart,to-1);
    }
    trim.setAttribute('aria-pressed','true');
    rangeBar.hidden=false;setTimes();
    bottom.scrollIntoView({block:'nearest'});
  }
  function setTimes(){
    startTime.value=clockAt(from);endTime.value=clockAt(to);
    validateRange();
  }
  function validateRange(){
    if(!rangeCamera||task)return;
    let issue='';
    if(!startTime.value||!endTime.value||to<=from)issue='Choose an end after the start.';
    else{
      let covered=from;
      for(const [,t,d] of tracks[rangeCamera]||[]){
        if(t>covered+.002)break;
        covered=Math.max(covered,t+d);
        if(covered>=to-.002)break;
      }
      if(covered<to-.002)issue='Missing footage at '+clockAt(covered)+'.';
    }
    const sec=Math.max(0,to-from);
    length.textContent=(sec>=3600?Math.floor(sec/3600)+'h ':'')+(sec>=60?Math.floor(sec%3600/60)+'m ':'')+(sec%60)+'s';
    save.disabled=!!issue;
    report.textContent=issue||'Drag on the timeline or edit the times.';
    report.classList.toggle('invalid',!!issue);
    paintRange();
  }
  function paintRange(){
    selection.hidden=!rangeCamera||from>=to||from>=left+span||to<=left;
    if(selection.hidden)return;
    const a=clamp((from-left)/span,0,1),b=clamp((to-left)/span,0,1);
    selection.style.left=pct(a);selection.style.width=pct(b-a);
    startGrip.hidden=from<left;endGrip.hidden=to>left+span;
    selection.classList.toggle('invalid',save.disabled&&!task);
  }
  function previewEdge(side){
    const t=side==='start'?from:to-.06;
    pause();seek(t,t<left||t>left+span);
  }
  async function startExport(){
    validateRange();if(save.disabled||task)return;
    const token=++revision;
    const path='/api/exports/'+rangeCamera;
    exportName.disabled=startTime.disabled=endTime.disabled=save.disabled=true;
    task='starting';
    report.textContent='Preparing video…';
    const failed=msg=>{
      if(token!==revision)return;
      report.classList.add('invalid');report.textContent=msg;
      exportName.disabled=startTime.disabled=endTime.disabled=save.disabled=false;task='';
    };
    async function check(result){
      if(token!==revision)return;
      if(result.error){api(task+'/cancel',{}).catch(()=>{});failed(result.error);return;}
      if(result.ready){
        report.textContent='Ready · Available for 5 min';
        ready.href=task+'/file';ready.download='';save.hidden=true;ready.hidden=false;
        ready.click();
        pollTimer=setTimeout(()=>{if(token===revision){ready.hidden=true;save.hidden=false;failed('Expired. Export again.');}},300000);
        return;
      }
      report.textContent='Preparing video · '+result.progress+'%';
      pollTimer=setTimeout(async()=>{
        try{await check(await api(task));}catch(e){failed(e.message);}
      },750);
    }
    try{
      const result=await api(path,{day:dayStart,start:from,end:to});
      const url=path+'/'+result.id;
      if(token!==revision){api(url+'/cancel',{}).catch(()=>{});return;}
      task=url;await check(result);
    }catch(e){failed(e.message);}
  }
  let lockIndex=null,lockRevision=0;
  const pendingLocks=new Set();
  const keyFor=(id,file)=>id+'/'+file;
  async function loadLocks(){
    if(!admin()||disposed||document.hidden||pendingLocks.size)return;
    const revision=++lockRevision;
    try{
      const {items}=await api('/api/clip-locks');
      if(disposed||revision!==lockRevision)return;
      const updated=new Set(items.map(item=>keyFor(item.camera,item.clip)));
      if(lockIndex?.size===updated.size&&[...updated].every(key=>lockIndex.has(key)))return;
      lockIndex=updated;
      lockError.textContent='';
      drawTracks();sync();
    }catch(e){
      if(disposed||revision!==lockRevision)return;
      lockIndex=null;lockError.textContent='Unable to check locks. '+e.message;
      drawTracks();sync();
    }
  }
  async function toggleLock(id,clip){
    if(!clip||!lockIndex)return;
    const key=keyFor(id,clip[0]);
    if(pendingLocks.has(key))return;
    const locked=lockIndex.has(key);
    ++lockRevision;
    pendingLocks.add(key);sync();
    try{
      if(locked){
        pause();
        if(!await confirmUnlock(name(id),clip[1])||disposed)return;
      }
      await setClipLock(id,clip[0],!locked);
      if(disposed)return;
      if(locked)lockIndex.delete(key);else lockIndex.add(key);
      lockError.textContent='';
      drawTracks();
    }catch(e){if(!disposed)lockError.textContent=e.message;}
    finally{
      pendingLocks.delete(key);
      if(!disposed)sync();
    }
  }
  function changeDay(delta){
    const d=new Date(date.value+'T00:00:00');d.setDate(d.getDate()+delta);
    date.value=dayKey(d);loadDay(true);
  }
  async function loadDay(reset,quiet=false){
    const seq=++request;
    clearTimeout(refreshTimer);
    date.max=today();
    const key=date.value,begin=new Date(key+'T00:00:00'),end=new Date(begin);
    end.setDate(end.getDate()+1);
    if(reset){
      pause();disposeTiles();tracks={};versions={};picked='';ids=[];available=[];at=null;initial=true;
      saved.day=key;saved.at=null;
      stage.replaceChildren(el('p','Loading recordings…'));
      bottom.hidden=true;choose.disabled=true;toggleMenu(false);toggleRange(false);
      status.textContent='';
    }
    dayStart=begin.getTime()/1000;dayEnd=end.getTime()/1000;nextDay.disabled=key>=today();
    // On a cold disk, reading thousands of older MP4 headers can take
    // seconds. Only race a short window if the first full read is slow.
    let loading=true,partial=false,quickTimer;
    if(reset){markers=[];markerRows=[];markerVersion='';}
    // Keep server order for deltas and a separate time-sorted list for drawing.
    // A manual refresh always requests a complete, independently scoped result.
    const token=quiet&&markerVersion?'&known='+markerVersion:'';
    api('/api/detections?markers=1&grouped=1&delta=1&from='+dayStart+'&to='+dayEnd+token).then(data=>{
      if(disposed||seq!==request)return;
      if(data.unchanged){markerVersion=data.version;return;}
      const rows=[];
      let next=0;
      for(const [dest,source,count] of data.reuse||[]){
        while(rows.length<dest)rows.push(data.items[next++]);
        for(let i=0;i<count;i++)rows.push(markerRows[source+i]);
      }
      for(;next<data.items.length;next++)rows.push(data.items[next]);
      markers=rows.slice().sort((a,b)=>b.at-a.at);
      markerRows=rows;markerVersion=data.version||'';
      if(available.length)drawMarkers();
    }).catch(()=>{});
    const recent=Math.floor(Date.now()/1000)-900;
    if(initial&&at===null&&!jumpClip&&key===today()&&recent>dayStart){
      quickTimer=setTimeout(async()=>{
        if(seq!==request||disposed||document.hidden)return;
        let result;
        try{result=await api('/api/timeline?from='+recent+'&to='+dayEnd);}
        catch{return;} // The authoritative day request handles errors.
        if(!loading||seq!==request||disposed||!Object.keys(result.tracks).length)return;
        if(saved.selected&&!saved.selected.some(id=>result.tracks[id]?.length))return;
        tracks=result.tracks;partial=true;
        rebuild();
      },600);
    }
    try{
      const previous=quiet?Object.fromEntries(Object.entries(versions).slice(0,64)):{};
      const known=Object.values(previous).join(',');
      const result=await api('/api/timeline?from='+dayStart+'&to='+dayEnd+(known?'&known='+known:''));
      if(seq!==request||disposed)return;
      const next=result.versions||{};
      // Only carry forward tracks explicitly revalidated for this viewer.
      // A missing camera or an emptied day must immediately drop old rows.
      let changed=!known||Object.keys(previous).length!==Object.keys(next).length;
      for(const [id,version] of Object.entries(next)){
        if(previous[id]!==version){changed=true;continue;}
        if(tracks[id])result.tracks[id]=tracks[id];
      }
      tracks=result.tracks;versions=next;
      status.textContent=state.problem||'';
      if(!changed&&!initial)return;
      if(jumpClip){
        const row=tracks[saved.focus]?.find(c=>c[0]===jumpClip);
        if(row)at=clamp(at,row[1],Math.max(row[1],endOf(row)-.05));
        else status.textContent='This clip is unavailable on the timeline.';
        jumpClip=null;
      }
      if((!quiet&&!partial)||initial||!available.length||(!saved.selected&&defaultIds().join()!==ids.join()))rebuild();
      else{
        updateBounds();
        if(!available.length)rebuild();
        else{drawTracks();sync();}
      }
    }catch(e){
      if(seq!==request||disposed)return;
      status.textContent=(partial?'Recent clips only · ':'')+e.message;
      if(initial)stage.replaceChildren(el('p','Use Refresh to try again.'));
    }finally{
      loading=false;clearTimeout(quickTimer);
      if(seq===request&&!disposed&&!document.hidden&&key===today())
        refreshTimer=setTimeout(()=>loadDay(false,true),available.length?15000:5000);
    }
  }
  function defaultIds(){
    const rows=cameras(),recorded=rows.filter(c=>tracks[c.id]?.length);
    return (recorded.length?recorded:rows.filter(c=>c.record)).slice(0,4).map(c=>c.id);
  }
  const shown=()=>saved.solo?[saved.focus]:ids;
  function updateBounds(){
    available=shown().flatMap(id=>tracks[id]||[]).sort((a,b)=>a[1]-b[1]);
    first=Math.max(dayStart,available[0]?.[1]??dayStart);
    last=dayStart;longest=0;
    for(const clip of available){
      last=Math.max(last,endOf(clip));longest=Math.max(longest,clip[2]);
    }
    last=Math.min(last,dayEnd);
  }
  function rebuild(){
    toggleSound(false);
    const options=cameras();
    // Monitor membership and selection order are independent of playback order.
    ids=saved.selected?options.map(c=>c.id).filter(id=>saved.selected.includes(id)):defaultIds();
    if(!ids.length)ids=defaultIds();
    for(const id of listening)if(!(prefs.rememberAudio?options.some(c=>c.id===id):ids.includes(id)))listening.delete(id);
    if(!ids.includes(saved.focus))saved.focus=ids[0]||'';
    if(!ids.includes(picked))picked='';
    choose.disabled=!options.length;
    const group=monitors().find(m=>m.id===saved.monitor&&m.cameras.length===ids.length&&ids.every(id=>m.cameras.includes(id)));
    choose.querySelector('span').textContent=saved.solo?name(saved.focus):group?group.name+' · '+ids.length:cameraCount(ids.length);
    choose.setAttribute('aria-label',saved.solo?'Switch playback camera':'Choose playback cameras');
    shell.classList.toggle('solo',saved.solo);backGrid.hidden=!saved.solo;
    document.body.classList.toggle('playbackSolo',saved.solo);
    if(rangeCamera&&rangeCamera!==saved.focus)toggleRange(false);
    if(rangeCamera){
      exportName.replaceChildren(...shown().map(id=>new Option(name(id),id)));
      exportName.value=rangeCamera;
    }
    updateBounds();
    if(!available.length){
      toggleRange(false);pause();disposeTiles();
      const any=Object.keys(tracks).length>0;
      const waiting=!any&&saved.day===today()&&options.some(c=>c.record);
      layout.hidden=true;stage.replaceChildren(el('p',any?'No recordings for these cameras. Choose other cameras.':
        waiting?'Waiting for the first completed clip…':'No recordings on this day.'));
      bottom.hidden=true;
      return;
    }
    bottom.hidden=false;
    if(at===null){
      // Prefer a recent point where all selected cameras have a completed
      // clip. Their segment boundaries rarely fall at the same time.
      const candidates=[Math.max(first,last-Math.min(30,(last-first)/2)),Math.max(first,last-.2)];
      for(const c of available.slice(-80).reverse())if(endOf(c)>last-360){
        candidates.push(Math.max(first,Math.min(last-.01,endOf(c)-.5)));
        candidates.push(Math.max(first,Math.min(last-.01,c[1]+.5)));
      }
      let best=-1;
      for(const t of candidates){
        const count=shown().filter(id=>clipAt(id,t)).length;
        if(count>best){at=t;best=count;}
        if(count===shown().length)break;
      }
      if(!clipAt(saved.focus,at)){
        saved.focus=shown().find(id=>clipAt(id,at))||saved.focus;
        if(saved.solo)choose.querySelector('span').textContent=name(saved.focus);
      }
    }
    at=clamp(at,dayStart,dayEnd-.001);
    const visible=shown();
    for(const [id,tile] of tiles)if(!visible.includes(id)){tile.dispose();tiles.delete(id);}
    const cols=Math.ceil(Math.sqrt(visible.length));
    stage.style.setProperty('--cols',cols);stage.style.setProperty('--rows',Math.ceil(visible.length/cols));
    stage.classList.toggle('pair',visible.length===2);
    layout.hidden=saved.solo||visible.length<2;
    if(!tiles.size)stage.replaceChildren();
    for(const id of visible){
      if(!tiles.has(id)){const tile=makeTile(id);tiles.set(id,tile);stage.append(tile.node);}
      tiles.get(id).node.style.order=visible.indexOf(id);
    }
    initial=false;
    center();sync(true);
  }
  function firstAfter(rows,t,includeEqual=false){
    let lo=0,hi=rows.length;
    while(lo<hi){
      const mid=(lo+hi)>>1,start=rows[mid][1];
      if(start<t||(!includeEqual&&start===t))lo=mid+1;else hi=mid;
    }
    return lo;
  }
  function clipAt(id,t){
    const rows=tracks[id]||[],lo=firstAfter(rows,t);
    return lo&&endOf(rows[lo-1])>t?rows[lo-1]:null;
  }
  function inWindow(rows){
    // Include clips crossing the left edge, even with overlapping cameras.
    return rows.slice(firstAfter(rows,left-longest-.001),firstAfter(rows,left+span));
  }
  function focusCamera(id){
    if(id===saved.focus&&!saved.solo&&picked===id)return;
    picked=id;
    if(id!==saved.focus&&rangeCamera){
      if(task||saved.solo)toggleRange(false);
      else{rangeCamera=id;exportName.value=id;validateRange();}
    }
    saved.focus=id;
    if(saved.solo){rebuild();return;}
    drawTracks();sync();
  }
  function makeTile(id){
    const v=el('video');v.playsInline=true;v.muted=true;v.preload='auto';
    v.disablePictureInPicture=true;
    const msg=el('span','','reviewTileMessage');
    const label=el('span',name(id),'reviewName');
    const pick=button('',()=>{
      if(saved.solo)return;
      if(picked===id&&saved.focus===id)enterSolo(id);
      else focusCamera(id);
    },'reviewPick');
    const badge=div('listeningBadge',tool('sound','Audio',null).firstChild);
    badge.hidden=true;badge.setAttribute('aria-hidden','true');
    const node=div('reviewTile',v,msg,pick,label,badge);
    digitalZoom(node);
    const lock=admin()?tool('unlock','Lock clip',()=>toggleLock(id,clipAt(id,at))):null;
    if(lock){lock.hidden=true;lock.classList.add('tileLock');node.append(lock);}
    let currentClip,lockState;
    function showLock(clip){
      if(!lock)return;
      const key=clip&&keyFor(id,clip[0]);
      const mode=!key||!lockIndex?'hidden':pendingLocks.has(key)?'pending':lockIndex.has(key)?'locked':'unlocked';
      if(currentClip===key&&lockState===mode)return;
      currentClip=key;lockState=mode;
      lock.hidden=mode==='hidden';
      lock.disabled=mode==='pending';
      if(lock.hidden||lock.disabled)return;
      const locked=mode==='locked';
      const title=(locked?'Unlock':'Lock')+' clip for '+name(id);
      setDockIcon(lock,locked?'lock':'unlock',title);
      lock.title=title+' · '+clockAt(clip[1])+' – '+clockAt(endOf(clip));
      lock.classList.toggle('locked',locked);
    }
    function markSelection(){
      const selected=picked===id&&saved.focus===id;
      node.classList.toggle('selected',selected);
      pick.disabled=saved.solo;
      pick.setAttribute('aria-pressed',String(selected));
      pick.setAttribute('aria-label',(selected?'Expand ':'Select ')+label.textContent);
    }
    let loaded='',failed=false,starting=false;
    function release(){
      v.pause();v.removeAttribute('src');v.load();loaded='';starting=false;
    }
    v.onerror=()=>{
      if(!loaded||!v.error)return;
      failed=true;v.hidden=true;msg.textContent='Clip unavailable · Try another time';
    };
    v.onloadedmetadata=()=>{
      if(v.videoWidth&&v.videoHeight)node.style.setProperty('--videoRatio',v.videoWidth+'/'+v.videoHeight);
      if(loaded)align(true);
    };
    v.onloadeddata=()=>{if(loaded&&!failed)msg.textContent='';};
    function align(force=false){
      const clip=clipAt(id,at);
      showLock(clip);
      const silent=!listening.has(id)||!clip?.[3];
      if(v.muted!==silent)v.muted=silent;
      if(badge.hidden!==silent)badge.hidden=silent;
      if(!clip){
        if(loaded)release();
        if(!v.hidden)v.hidden=true;
        if(msg.textContent!=='No recording here')msg.textContent='No recording here';
        return;
      }
      if(clip[0]!==loaded){
        loaded=clip[0];failed=false;starting=false;
        msg.textContent='';v.hidden=false;v.src=path(id,clip);
      }
      if(failed)return;
      if(v.playbackRate!==saved.speed)v.playbackRate=saved.speed;
      if(v.readyState<1)return;
      const offset=clamp(at-clip[1],0,Math.max(0,v.duration-.02));
      if((force||(!v.seeking&&Math.abs(v.currentTime-offset)>.4))&&Math.abs(v.currentTime-offset)>.018)v.currentTime=offset;
      if(playing&&drag===null&&v.paused&&!starting){
        starting=true;
        v.play().catch(e=>{
          if(e.name==='NotAllowedError'&&!disposed&&v.isConnected){
            listening.delete(id);v.muted=true;badge.hidden=true;updateSound();
            status.textContent='Audio blocked. Press Play and select audio again.';
          }
        }).finally(()=>{starting=false;});
      }else if((!playing||drag!==null)&&!v.paused)v.pause();
    }
    return {node,align,markSelection,dispose(){v.onloadedmetadata=v.onerror=v.onloadeddata=null;release();node.remove();}};
  }
  function disposeTiles(){for(const tile of tiles.values())tile.dispose();tiles.clear();}
  function center(){
    span=Math.min(saved.span||dayEnd-dayStart,dayEnd-dayStart);
    left=clamp(at-span/2,dayStart,dayEnd-span);
    drawTracks();position();
  }
  function drawTracks(){
    if(!available.length||!span)return;
    const width=strip.clientWidth;
    const tick=[5,10,15,30,60,120,300,600,900,1800,3600,7200,10800,21600,43200].find(d=>d*width/span>=70)||43200;
    ruler.replaceChildren();labels.replaceChildren(el('span','Local time'));ruler.title='Local time';bands.replaceChildren();
    for(let t=Math.ceil((left-dayStart)/tick)*tick+dayStart;t<left+span;t+=tick){
      const ratio=(t-left)/span;
      if(ratio*width>width-50)continue;
      const mark=el('span',clockAt(t).slice(0,tick<60?8:5));
      mark.style.left=pct(ratio);ruler.append(mark);
    }
    for(const tile of tiles.values())tile.markSelection();
    const compact=timeline.classList.contains('compact');
    const visible=new Map(shown().map(id=>[id,name(id)]));
    for(const id of compact?['']:visible.keys()){
      const label=button(id?visible.get(id):saved.solo?visible.get(saved.focus):'Combined',()=>{if(id)focusCamera(id);});
      label.title=id?visible.get(id):'Footage from visible cameras';label.disabled=!id;label.setAttribute('aria-pressed',String(saved.focus===id));labels.append(label);
      const lane=div('reviewLane');lane.dataset.id=id;
      lane.classList.toggle('selected',compact||saved.focus===id);
      // Merge contiguous footage before touching the DOM, especially at full-day zoom.
      let pending=null;
      function paintBlock(){
        const block=el('i');
        block.style.left=pct((pending.start-left)/span);
        block.style.width=pct((pending.end-pending.start)/span);
        lane.append(block);
      }
      for(const [,start,duration] of inWindow(compact?available:tracks[id]||[])){
        const a=Math.max(left,start),b=Math.min(left+span,start+duration);
        if(b<=a)continue;
        if(pending&&a-pending.end<.005&&(compact||span>3600)){
          pending.end=Math.max(b,pending.end);continue;
        }
        if(pending)paintBlock();
        pending={start:a,end:b};
      }
      if(pending)paintBlock();
      if(lockIndex?.size){
        for(const camera of compact?shown():[id]){
          for(const [file,start,duration] of inWindow(tracks[camera]||[])){
            const a=Math.max(left,start),b=Math.min(left+span,start+duration);
            if(b<=a||!lockIndex.has(keyFor(camera,file)))continue;
            const mark=el('i',undefined,'lockedSpan');
            mark.style.left=pct((a-left)/span);mark.style.width=pct((b-a)/span);
            lane.append(mark);
          }
        }
      }
      bands.append(lane);
    }
    strip.setAttribute('aria-valuemin',Math.floor(left));strip.setAttribute('aria-valuemax',Math.ceil(left+span));
    shell.style.setProperty('--lanes',compact?1:Math.min(5,shown().length));
    drawMarkers();
    paintRange();
  }
  function drawMarkers(){
    const width=strip.clientWidth;
    const compact=timeline.classList.contains('compact');
    const visible=new Map(shown().map(id=>[id,name(id)]));
    // Newest first. Group neighbors at the current zoom to keep glyphs legible.
    const byLane=new Map(),intervals=new Map(),filter=displayPrefs().markerTypes;
    function caption(e){
      const stop=e.ongoing?'Ongoing':e.until>e.at?clockAt(e.until):'';
      return (eventTypes[e.kind]||'Event')+' · '+clockAt(e.at)+(stop?' – '+stop:'')+
        (e.count>1?' · '+e.count+' detections':'');
    }
    for(const e of markers){
      if((e.until??e.at)<left)continue;
      if(e.at>=left+span||!visible.has(e.camera)||(filter&&!filter.includes(e.kind)))continue;
      const lane=compact?'':e.camera;
      if(!byLane.has(lane))byLane.set(lane,[]);
      const groups=byLane.get(lane),last=groups[groups.length-1];
      const x=Math.max(0,e.at-left)/span*width;
      if(e.until>e.at){
        if(!intervals.has(lane))intervals.set(lane,[]);
        intervals.get(lane).push(e);
      }
      if(last&&last.x-x<20){
        last.count++;last.types.add(e.kind);
        // Prefer a classified event over ordinary motion in a cluster.
        if(last.event.kind==='motion'&&e.kind!=='motion')last.event=e;
      }else groups.push({x,event:e,count:1,types:new Set([e.kind])});
    }
    for(const lane of bands.children){
      const id=lane.dataset.id;
      const next=[];
      // Keep the footage and lock colors visible under the activity bands.
      for(const e of intervals.get(id)||[]){
        const a=Math.max(e.at,left),b=Math.min(e.until,left+span);
        const band=el('span',undefined,'eventSpan '+e.kind);
        band.style.left=pct((a-left)/span);band.style.width=pct((b-a)/span);
        band.classList.toggle('ongoing',!!e.ongoing);
        band.dataset.caption=caption(e);
        band.title=band.dataset.caption+' · '+visible.get(e.camera);
        next.push(band);
      }
      for(const group of byLane.get(id)||[]){
        const e=group.event,marker=el('span',undefined,'eventMarker '+e.kind);
        marker.style.left='clamp(9px,'+pct(group.x/Math.max(width,1))+',100% - 9px)';
        const types=[...group.types].map(k=>eventTypes[k]||'Event').join(', ');
        marker.dataset.time=e.at;marker.dataset.camera=e.camera;
        marker.dataset.caption=caption(e)+(group.count>1?' · +'+(group.count-1)+' nearby':'');
        marker.title=marker.dataset.caption+' · '+visible.get(e.camera)+(group.types.size>1?' · '+types:'');
        marker.setAttribute('role','img');marker.setAttribute('aria-label',marker.title);
        marker.classList.toggle('cluster',group.count>1);
        marker.append(eventGlyph(e.kind));next.push(marker);
      }
      // A marker refresh must not rebuild footage, locks or unchanged glyphs.
      const old=[...lane.querySelectorAll('.eventSpan,.eventMarker')];
      let prefix=0,suffix=0;
      while(prefix<old.length&&old[prefix].isEqualNode(next[prefix]||null))prefix++;
      while(suffix<old.length-prefix&&suffix<next.length-prefix&&
            old[old.length-1-suffix].isEqualNode(next[next.length-1-suffix]))suffix++;
      for(let i=prefix;i<old.length-suffix;i++)old[i].remove();
      const ref=old[old.length-suffix]||null;
      for(let i=prefix;i<next.length-suffix;i++)lane.insertBefore(next[i],ref);
    }
  }
  function position(){
    if(!available.length)return;
    saved.at=at;
    const label=clockAt(at);
    if(document.activeElement!==time&&time.value!==label)time.value=label;
    cursor.style.left=pct((at-left)/span);
    if(strip.getAttribute('aria-valuetext')!==label||strip.getAttribute('aria-valuenow')!==String(Math.floor(at))){
      strip.setAttribute('aria-valuenow',Math.floor(at));strip.setAttribute('aria-valuetext',label);
    }
    const clip=clipAt(saved.focus,at);
    download.classList.toggle('unavailable',!clip);
    if(clip){
      if(download.download!==clip[0]||download.dataset.id!==saved.focus){
        download.href=path(saved.focus,clip)+'?download=1';download.download=clip[0];download.dataset.id=saved.focus;
        download.title='Download whole clip · '+name(saved.focus)+' · '+clockAt(clip[1])+' – '+clockAt(endOf(clip));
      }
    }else if(download.hasAttribute('href')||!download.title){
      download.removeAttribute('href');download.removeAttribute('download');
      download.title='No clip at this time for the selected camera';
    }
  }
  function sync(force=false){
    if(!available.length)return;
    for(const tile of tiles.values())tile.align(force);
    updateSound();
    position();
  }
  function seek(t,recenter=false){
    if(!available.length)return;
    at=clamp(t,dayStart,dayEnd-.001);lastTick=performance.now();
    if(recenter||at<left||at>left+span)center();
    sync(true);
  }
  function moveClip(dir){
    const rows=tracks[saved.focus]?.length?tracks[saved.focus]:available;
    const target=rows[dir<0?firstAfter(rows,at-.25,true)-1:firstAfter(rows,at+.01)];
    seek(target?target[1]:dir<0?first:last-.1,true);
  }
  function pause(){
    playing=false;cancelAnimationFrame(frame);play.title='Play';setDockIcon(play,'play','Play');
    for(const v of stage.querySelectorAll('video'))v.pause();
  }
  function skipGaps(){
    if(at>=last){at=Math.max(first,last-.08);pause();return;}
    if(shown().some(id=>clipAt(id,at)))return;
    const next=available[firstAfter(available,at)];
    if(next)at=next[1];
    else{at=Math.max(first,last-.08);pause();}
  }
  function tick(now){
    if(!playing||disposed)return;
    if(drag===null&&now-lastTick>=45){
      at+=Math.min(.25,(now-lastTick)/1000)*saved.speed;
      lastTick=now;skipGaps();
      if(at>left+span||at<left)center();
      sync();
    }
    if(playing)frame=requestAnimationFrame(tick);
  }
  function toggle(){
    if(!available.length)return;
    if(playing){pause();return;}
    if(at>=last-.1)at=first;
    playing=true;play.title='Pause';setDockIcon(play,'pause','Pause');
    skipGaps();seek(at);lastTick=performance.now();frame=requestAnimationFrame(tick);
  }
  function scrub(e,final=false){
    const rect=strip.getBoundingClientRect();
    const f=clamp((e.clientX-rect.left)/rect.width,0,1);
    const t=Math.min(dayEnd-.001,left+f*span);
    const hit=drag===null?e.target.closest('.eventMarker,.eventSpan'):null;
    tip.textContent=hit?.dataset.caption||clockAt(t);tip.hidden=false;
    const inset=hit?Math.min(rect.width/2,tip.offsetWidth/2):38;
    tip.style.left=clamp(f*rect.width,inset,rect.width-inset)+'px';
    if(drag===null)return;
    if(edge){
      const point=clamp(Math.round(t),dayStart,dayEnd);
      if(edge==='start')from=Math.min(point,to-1);
      else if(edge==='end')to=Math.max(point,from+1);
      else{
        from=Math.min(anchor,point);to=Math.max(anchor,point);
        if(from===to)to=Math.min(dayEnd,from+1);
      }
      setTimes();
      at=edge==='start'||(edge==='new'&&point<anchor)?from:to-.06;
      tip.textContent=clockAt(Math.round(at));
    }else at=t;
    position();
    const now=performance.now();
    if(final||now-lastPreview>85){lastPreview=now;sync(true);}
  }
  // Pan the footage beneath the playhead. Limit media seeks during a
  // gesture even when the trackpad delivers many events per frame.
  let wheelTimer,panFrame,gesture=null,safariScale=0;
  const touches=new Map();
  function redrawWindow(){
    if(panFrame)return;
    panFrame=requestAnimationFrame(()=>{
      panFrame=0;
      if(disposed||!available.length)return;
      drawTracks();position();showZoom();
    });
  }
  function slide(delta){
    at=clamp(at+delta,dayStart,dayEnd-.001);
    left=clamp(left+delta,dayStart,dayEnd-span);
    lastTick=performance.now();tip.hidden=true;
    redrawWindow();
    if(lastTick-lastPreview>150){lastPreview=lastTick;sync(true);}
  }
  function magnify(next,clientX){
    const rect=strip.getBoundingClientRect();
    const ratio=clamp((clientX-rect.x)/rect.width,0,1);
    const prior=span;
    span=clamp(Math.round(next),60,dayEnd-dayStart);
    saved.span=span===dayEnd-dayStart?0:span;
    // Keep the playhead on screen even if pinching at an edge.
    left=clamp(left+ratio*(prior-span),Math.max(dayStart,at-span),Math.min(dayEnd-span,at));
    tip.hidden=true;redrawWindow();
  }
  strip.addEventListener('wheel',e=>{
    if(!available.length||drag!==null||touches.size)return;
    const unit=e.deltaMode===1?16:e.deltaMode===2?strip.clientWidth:1;
    if(e.ctrlKey||e.metaKey){
      e.preventDefault();
      if(!safariScale)magnify(span*Math.exp(clamp(e.deltaY*unit*.008,-1,1)),e.clientX);
      return;
    }
    const delta=e.deltaX||(e.shiftKey?e.deltaY:0);
    if(!delta||(!e.shiftKey&&Math.abs(delta)<Math.abs(e.deltaY)))return;
    e.preventDefault();
    slide(delta*unit*span/strip.clientWidth);
    clearTimeout(wheelTimer);
    wheelTimer=setTimeout(()=>sync(true),130);
  },{passive:false,signal:cleanup.signal});
  for(const type of ['gesturestart','gesturechange','gestureend'])listen(strip,type,e=>{
    e.preventDefault();
    if(touches.size||!available.length)return;
    if(type==='gesturestart')safariScale=span;
    else if(type==='gestureend')safariScale=0;
    else if(safariScale&&e.scale>0)magnify(safariScale/e.scale,e.clientX||strip.getBoundingClientRect().left+strip.clientWidth/2);
  });
  cleanup.signal.addEventListener('abort',()=>{clearTimeout(wheelTimer);cancelAnimationFrame(panFrame);});
  function distance(){
    const [a,b]=touches.values();
    return Math.max(1,Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY));
  }
  function touchDown(e){
    if(touches.size>=2||!available.length)return;
    strip.setPointerCapture(e.pointerId);touches.set(e.pointerId,e);
    if(touches.size===2){
      gesture={kind:'pinch',span,distance:distance()};
      return;
    }
    gesture={kind:'tap',x:e.clientX,y:e.clientY,origin:e,scroll:timeline.scrollTop};
    drag=e.pointerId;
    for(const v of stage.querySelectorAll('video'))v.pause();
  }
  function touchMove(e){
    if(!touches.has(e.pointerId))return;
    touches.set(e.pointerId,e);
    if(gesture.kind==='pinch'){
      if(touches.size===2){
        const [a,b]=touches.values();
        magnify(gesture.span*gesture.distance/distance(),(a.clientX+b.clientX)/2);
      }
      return;
    }
    const dx=e.clientX-gesture.x,dy=e.clientY-gesture.y;
    if(gesture.kind==='tap'){
      if(Math.hypot(dx,dy)<5)return;
      const playX=cursor.getBoundingClientRect().left;
      gesture.kind=Math.abs(dy)>Math.abs(dx)?'scroll':
        !rangeBar.hidden||Math.abs(gesture.x-playX)<12?'scrub':'pan';
      if(gesture.kind==='scrub')beginScrub(gesture.origin);
    }
    if(gesture.kind==='scroll')timeline.scrollTop=gesture.scroll-dy;
    else if(gesture.kind==='scrub')scrub(e);
    else{slide(-dx*span/strip.clientWidth);gesture.x=e.clientX;}
  }
  function endTouch(e){
    if(!touches.delete(e.pointerId)||touches.size)return;
    if(e.type==='pointerup'){
      if(gesture.kind==='tap')beginScrub(gesture.origin);
      else if(gesture.kind==='scrub')scrub(e,true);
    }
    gesture=null;finishDrag();
  }
  let markerPress=null;
  strip.onpointerdown=e=>{
    if(e.pointerType==='touch'){touchDown(e);return;}
    if(e.button!==0||drag!==null)return;
    strip.setPointerCapture(e.pointerId);drag=e.pointerId;
    beginScrub(e);
  };
  function beginScrub(e){
    const hit=rangeBar.hidden&&e.target.closest('.eventMarker');
    if(hit){
      if(!saved.solo)focusCamera(hit.dataset.camera);
      if(e.pointerType!=='touch')markerPress=e.clientX;
      seek(+hit.dataset.time);return;
    }
    const id=e.target.closest('.reviewLane')?.dataset.id;
    if(!rangeBar.hidden&&!task){
      if(id&&!saved.solo&&id!==rangeCamera)focusCamera(id);
      pause();
      edge=e.target===startGrip?'start':e.target===endGrip?'end':'new';
      const rect=strip.getBoundingClientRect();
      anchor=clamp(Math.round(left+(e.clientX-rect.left)*span/rect.width),dayStart,dayEnd-1);
    }else if(!rangeCamera&&id&&!saved.solo)focusCamera(id);
    for(const v of stage.querySelectorAll('video'))v.pause();
    scrub(e,true);
  }
  function finishDrag(){
    markerPress=null;drag=null;edge='';tip.hidden=true;lastTick=performance.now();sync(true);
  }
  strip.onpointermove=e=>{
    if(e.pointerType==='touch')touchMove(e);
    else if(drag===null||drag===e.pointerId){
      if(markerPress!==null&&Math.abs(e.clientX-markerPress)<4)return;
      markerPress=null;scrub(e);
    }
  };
  strip.onpointerleave=()=>{if(drag===null)tip.hidden=true;};
  strip.onpointerup=e=>{
    if(e.pointerType==='touch')endTouch(e);
    else if(e.pointerId===drag&&markerPress===null)scrub(e,true);
  };
  strip.onpointercancel=strip.onlostpointercapture=e=>{
    if(e.pointerType==='touch')endTouch(e);
    else if(e.pointerId===drag)finishDrag();
  };
  listen(document,'keydown',e=>{
    if(e.key==='Escape'&&!document.querySelector('dialog[open]')){
      if(!soundMenu.hidden){toggleSound(false);sound.focus();}
      else if(!menu.hidden){toggleMenu(false);choose.focus();}
      else if(!rangeBar.hidden)toggleRange(false);
      else if(saved.solo)leaveSolo();
      return;
    }
    if(e.defaultPrevented||e.isComposing||e.altKey||e.ctrlKey||e.metaKey||document.querySelector('dialog[open]')||
       e.target.closest('select,input,textarea,[contenteditable],.timelineGrip'))return;
    if(!available.length||!menu.hidden||!soundMenu.hidden||!profileMenu.hidden||drag!==null)return;
    if(e.key===' '&&!e.target.closest('button,a'))toggle();
    else if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
      const step=e.shiftKey?1:jump;
      seek(at+(e.key==='ArrowLeft'?-step:step),!e.shiftKey);
    }
    else if(e.target===strip&&['Home','End'].includes(e.key))seek(e.key==='Home'?first:last-.1,true);
    else return;
    e.preventDefault();
  });
  bottom.hidden=true;
  if(admin()){
    const timer=setInterval(loadLocks,30000);
    cleanup.signal.addEventListener('abort',()=>clearInterval(timer));
    listen(document,'visibilitychange',loadLocks);
    loadLocks();
  }
  listen(document,'visibilitychange',()=>{
    clearTimeout(refreshTimer);
    if(!document.hidden)loadDay(false,true);
  });
  loadDay(!saved.day);
  return ()=>{
    disposed=true;toggleRange(false);document.body.classList.remove('playbackSolo');request++;clearTimeout(refreshTimer);pause();disposeTiles();cleanup.abort();resize.disconnect();
    shell.querySelector('dialog[open]')?.close();
  };
}

function confirmUnlock(camera,start){
  return confirmAction('Unlock '+camera+' from '+new Date(start*1000).toLocaleString()+'? Automatic cleanup can then remove this clip when space is needed or its retention period ends.','Unlock clip?','Unlock');
}
function setClipLock(camera,file,locked){
  return api('/api/clip-locks/'+camera+'/'+file,{locked,confirm:!locked});
}

// The library loads metadata only. Open exactly one file on demand.
function archiveFilters(load){
  const camera=el('select'),date=el('input'),sort=el('select');
  date.type='date';
  function field(title,input){
    input.setAttribute('aria-label',title);
    const label=el('label',title);label.append(input);return label;
  }
  sort.append(new Option('Newest first','new'),new Option('Oldest first','old'));
  const reload=iconLabel('reset','Refresh',load);
  const filters=div('filters lockFilters',field('Camera',camera),field('Date',date),field('Sort',sort),reload);
  return {camera,date,sort,reload,filters};
}
function archiveDate(t){
  return [t.getFullYear(),String(t.getMonth()+1).padStart(2,'0'),String(t.getDate()).padStart(2,'0')].join('-');
}
const archiveDay=t=>t.toLocaleDateString(undefined,{weekday:'short',month:'short',day:'numeric',year:'numeric'});
function mountLockedClips(host){
  const names=new Map([...state.cameras,...(state.removed||[])].map(c=>[c.id,c.name]));
  const name=item=>names.get(item.camera)||'Removed camera';
  const start=item=>new Date(item.start*1000);
  const day=item=>archiveDay(start(item));
  const clock=item=>start(item).toLocaleTimeString();
  const length=item=>{
    const seconds=Math.round(item.duration);
    return Math.floor(seconds/60)+':'+String(seconds%60).padStart(2,'0');
  };
  const path=item=>'/media/'+item.camera+'/'+item.clip;
  const {camera,date,sort,reload,filters}=archiveFilters(load);
  const summary=el('small','Loading clips…');summary.setAttribute('role','status');
  const error=el('p','','reviewStatus');error.setAttribute('role','alert');
  const list=div('savedClips'),pages=div('pagination');
  host.append(filters,summary,error,list,pages);
  let items=[],page=0,closed=false,modal=null,revision=0;
  const pageSize=20;
  function play(item){
    modal=el('dialog',undefined,'lockedPlayer');
    const d=modal;
    d.setAttribute('aria-label','Play locked clip');
    const v=el('video');
    v.controls=true;v.playsInline=true;v.autoplay=true;v.src=path(item);
    const problem=el('p','','reviewStatus');
    v.onerror=()=>{problem.textContent='Clip unavailable. Check recording storage.';};
    const close=dockButton('close','Close locked clip',()=>d.close());
    const timeline=iconLabel('latest','View on timeline',()=>{
      const t=start(item);
      const day=[t.getFullYear(),String(t.getMonth()+1).padStart(2,'0'),String(t.getDate()).padStart(2,'0')].join('-');
      const at=item.start+Math.min(item.duration-.01,Math.max(0,v.currentTime));
      Object.assign(playbackPosition,{day,at,focus:item.camera,selected:[item.camera],monitor:'',jump:item.clip});
      d.close();archiveTab='video';render();
    });
    d.append(div('dialogHead',div('',el('h2',name(item)),el('small',day(item)+' · '+clock(item))),timeline,close),v,problem);
    d.onclose=()=>{v.onerror=null;v.pause();v.removeAttribute('src');v.load();d.remove();if(modal===d)modal=null;};
    host.append(d);d.showModal();
  }
  async function unlock(item,button){
    if(!await confirmUnlock(name(item),item.start)||closed)return;
    button.disabled=true;error.textContent='';
    try{
      await setClipLock(item.camera,item.clip,false);
      if(closed)return;
      ++revision;reload.disabled=false;
      items=items.filter(row=>row.camera!==item.camera||row.clip!==item.clip);
      populate();draw();
      summary.textContent='Clip unlocked · '+summary.textContent;
    }catch(e){error.textContent=e.message;button.disabled=false;}
  }
  function populate(){
    const cam=camera.value;
    const cameras=[...new Map(items.map(item=>[item.camera,name(item)]))].sort((a,b)=>byName.compare(a[1],b[1]));
    camera.replaceChildren(new Option('All cameras',''),...cameras.map(([id,title])=>new Option(title,id)));
    if(cameras.some(([id])=>id===cam))camera.value=cam;
  }
  function draw(){
    const rows=items.filter(item=>(!camera.value||item.camera===camera.value)&&(!date.value||archiveDate(start(item))===date.value));
    if(sort.value==='old')rows.reverse();
    page=Math.min(page,Math.max(0,Math.ceil(rows.length/pageSize)-1));
    summary.textContent=(rows.length===items.length?'':rows.length+' of ')+items.length+' locked clip'+(items.length===1?'':'s')+' · Excluded from automatic cleanup';
    list.replaceChildren();pages.replaceChildren();
    if(!rows.length){
      list.append(div('empty',el('strong',items.length?'No matching clips':'No locked clips yet'),
        el('p',items.length?'Try another camera or day.':'Use the padlock on a video tile to keep a clip here.')));
      return;
    }
    let group;
    for(const item of rows.slice(page*pageSize,(page+1)*pageSize)){
      if(day(item)!==group){group=day(item);list.append(el('h2',group));}
      const open=iconLabel('play','Play',()=>play(item));
      open.setAttribute('aria-label','Play '+name(item)+' at '+clock(item));
      const dl=el('a',undefined,'action');
      dl.append(dockButton('download','Download',null).firstChild,el('span','Download'));
      dl.setAttribute('aria-label','Download '+name(item)+' at '+clock(item));dl.title='Download clip';
      dl.href=path(item)+'?download=1';dl.download=item.clip;
      const release=iconLabel('unlock','Unlock',()=>unlock(item,release));
      release.setAttribute('aria-label','Unlock '+name(item)+' at '+clock(item));
      const label=div('lockedLabel',el('strong',name(item)),el('small',clock(item)+' · '+length(item)));
      list.append(div('lockedRow',dockButton('lock','Locked',null).firstChild,label,open,dl,release));
    }
    if(rows.length>pageSize){
      const prev=button('Previous',()=>{page--;draw();filters.scrollIntoView();},'ghost');
      const next=button('Next',()=>{page++;draw();filters.scrollIntoView();},'ghost');
      prev.disabled=!page;next.disabled=(page+1)*pageSize>=rows.length;
      pages.append(prev,el('span',(page+1)+' / '+Math.ceil(rows.length/pageSize)),next);
    }
  }
  async function load(){
    const seq=++revision;
    reload.disabled=true;error.textContent='';
    try{
      const result=await api('/api/clip-locks');
      if(seq!==revision||closed)return;
      items=result.items;populate();draw();
    }catch(e){
      if(!closed&&seq===revision){summary.textContent='';error.textContent=e.message;}
    }finally{if(seq===revision)reload.disabled=false;}
  }
  camera.onchange=date.onchange=sort.onchange=()=>{page=0;draw();};
  load();
  return ()=>{closed=true;modal?.close();};
}

function showDetection(item){
  const day=archiveDate(new Date(item.at*1000));
  Object.assign(playbackPosition,{day,at:item.at,focus:item.camera,selected:[item.camera],monitor:'',jump:null});
  archiveTab='video';
  if(view==='recordings')render();else navTo('recordings','');
}
let detectionFilters={camera:'',kind:'',day:'',page:0};
function mountDetections(host){
  const prefs=detectionFilters;
  let revision=0;
  const cameras=[...state.cameras,...(state.removed||[])];
  const list=div('savedClips'),pages=div('pagination'),summary=el('small','');
  summary.setAttribute('role','status');
  const {camera,date,sort,filters}=archiveFilters(load);
  sort.parentElement.remove();
  const kinds=selectSetting('Event',[['','All events'],...Object.entries(eventTypes)],prefs.kind,x=>{prefs.kind=x;reset();});
  filters.insertBefore(kinds,date.parentElement);
  camera.append(new Option('All cameras',''));
  for(const c of cameras.sort((a,b)=>byName.compare(a.name,b.name)))camera.append(new Option(c.name,c.id));
  camera.value=prefs.camera;date.value=prefs.day;
  if(!camera.value){prefs.camera='';camera.value='';}
  camera.onchange=date.onchange=()=>{prefs.camera=camera.value;prefs.day=date.value;reset();};
  host.append(filters,summary,list,pages);
  function reset(){prefs.page=0;load();}
  async function load(){
    const seq=++revision;
    const query=new URLSearchParams({camera:prefs.camera,kind:prefs.kind,page:prefs.page,grouped:1});
    if(prefs.day){
      const d=new Date(prefs.day+'T00:00:00');
      query.set('from',d.getTime()/1000);d.setDate(d.getDate()+1);query.set('to',d.getTime()/1000);
    }
    summary.textContent='Loading events…';list.replaceChildren();pages.replaceChildren();
    try{
      const {items,more}=await api('/api/detections?'+query);
      if(seq!==revision)return;
      summary.textContent='Same camera and event type · Grouped within 1 minute';
      if(!items.length)list.append(div('empty',el('strong','No matching events'),el('p','Try another filter.')));
      let day='';
      for(const item of items){
        const t=new Date(item.at*1000);
        if(day!==t.toLocaleDateString()){
          day=t.toLocaleDateString();list.append(el('h3',day));
        }
        const title=cameras.find(c=>c.id===item.camera)?.name||'Removed camera';
        const tag=el('span',eventTypes[item.kind],'eventTag '+item.kind);
        const jump=button('View on timeline',()=>showDetection(item),'ghost');
        tag.prepend(eventGlyph(item.kind));
        const end=new Date((item.until??item.at)*1000);
        const label=div('lockedLabel',el('strong',title));
        const times=el('small',t.toLocaleTimeString());
        if(item.ongoing)times.append(el('span','Ongoing','eventActive'));
        else if(item.until>item.at){
          times.append(' – '+(end.toLocaleDateString()===day?end.toLocaleTimeString():end.toLocaleString()));
        }
        if(item.count>1)times.append(' · '+item.count+' detections');
        label.append(times);
        list.append(div('eventRow detectionRow',tag,label,jump));
      }
      if(prefs.page||more){
        const prev=button('Previous',()=>{prefs.page--;load();},'ghost'),next=button('Next',()=>{prefs.page++;load();},'ghost');
        prev.disabled=prefs.page===0;next.disabled=!more;
        pages.append(prev,el('small','Page '+(prefs.page+1)),next);
      }
    }catch(e){if(seq===revision)summary.textContent=e.message;}
  }
  load();
  return ()=>{revision++;};
}
