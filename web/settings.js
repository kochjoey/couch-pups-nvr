'use strict';

const compactViewer=matchMedia('(max-width:720px), (max-width:960px) and (pointer:coarse)');
compactViewer.addEventListener('change',()=>{
  for(const b of document.querySelectorAll('.layoutSwitch'))b.updateLayout();
});
const ranges=[[60,'1 min'],[300,'5 min'],[900,'15 min'],[3600,'1 hour'],[21600,'6 hours'],[0,'Full day']];
const localStamp=t=>new Date(t*1000).toLocaleString();

function selectSetting(title,options,initial,onChange){
  const label=el('label',title),select=el('select');
  for(const [value,name] of options)select.append(new Option(name,value));
  select.value=String(initial);
  if(select.selectedIndex<0)select.selectedIndex=0;
  select.onchange=()=>onChange(select.value);
  label.append(select);return label;
}
function checkSetting(title,initial,onChange){
  const box=el('input'),label=el('label',undefined,'check');
  box.type='checkbox';box.checked=initial;
  box.onchange=()=>onChange(box.checked);
  label.append(box,el('span',title));return label;
}
function settingsPanel(title,...children){
  return div('panel optionPanel',el('h2',title,'panelTitle'),div('panelBody',...children));
}
function personalOptions(){
  const p=displayPrefs();
  function save(k,v){p[k]=v;saveDisplay();}
  const startup=selectSetting('Start page', [['','All cameras'],...rotatable().map(m=>[m.id,m.name])],
    p.startup,v=>save('startup',v));
  const body=settingsPanel('Viewing preferences',startup);
  const fields=body.lastChild;
  if(can('archive')){
    fields.append(selectSetting('Default timeline range',ranges,p.range,v=>{
      savePreference('range',+v);playbackPosition.span=+v;
    }),selectSetting('Skip duration',[5,10,15,30,60].map(n=>[n,n+' seconds']),p.skip,v=>savePreference('skip',+v)),
      el('small','← / → to skip · Shift + ← / → for one second'));
  }
  fields.append(checkSetting('Remember camera audio',p.rememberAudio,on=>{
    if(!on){p.reviewAudio=[];p.liveAudio=[];}
    save('rememberAudio',on);
  }));
  return body;
}
function saveLiveSound(id,enabled){
  const p=displayPrefs();
  if(!p.rememberAudio)return;
  p.liveAudio=p.liveAudio.filter(x=>x!==id);
  if(enabled)p.liveAudio.push(id);
  saveDisplay();
}
function restoreLiveSound(v,c,button,full=false){
  const prefs=displayPrefs();
  if(!c.audio||!prefs.rememberAudio||!prefs.liveAudio.includes(c.id))return;
  function apply(){
    if(!v.isConnected||v.dataset.transport==='jpeg'||!prefs.liveAudio.includes(c.id)||v.dataset.paused==='yes')return;
    const update=()=>{
      const label=v.muted?'Unmute':'Mute';
      setDockIcon(button,v.muted?'mute':'sound',label+(full?'':' '+c.name));
      button.title=label;
    };
    v.muted=false;update();
    v.play().catch(()=>{
      if(!v.isConnected||v.dataset.paused==='yes')return;
      v.muted=true;update();v.play().catch(()=>{});
    });
  }
  if(!v.paused)queueMicrotask(apply);
  else v.addEventListener('playing',apply,{once:true});
}
function startView(){
  let signedIn=false;
  try{signedIn=sessionStorage.getItem('nvr.started')==='yes';sessionStorage.removeItem('nvr.started');}catch{}
  const prefs=displayPrefs();
  playbackPosition.span=prefs.range;
  if((!location.hash||(signedIn&&location.hash==='#all'))&&rotatable().some(m=>m.id===prefs.startup)){
    history.replaceState(null,'','#monitor='+encodeURIComponent(prefs.startup));
  }
}

let soundContext,lastAlarm='';
async function alertChime(){
  try{
    soundContext??=new AudioContext();
    if(soundContext.state==='suspended')await soundContext.resume();
    for(const [offset,pitch] of [[0,660],[.23,880]]){
      const tone=soundContext.createOscillator(),level=soundContext.createGain();
      const t=soundContext.currentTime+offset;
      tone.frequency.value=pitch;level.gain.setValueAtTime(.08,t);
      level.gain.exponentialRampToValueAtTime(.001,t+.2);
      tone.connect(level).connect(soundContext.destination);tone.start(t);tone.stop(t+.2);
    }
  }catch{note('Alert sound is unavailable in this browser.');}
}
function updateAlertBadge(offline){
  const b=$('#alertsLink'),info=state.alerts;
  if(!b)return;
  b.hidden=!admin()||!info;
  if(b.hidden)return;
  const count=info.unread;
  const preview=$('#notifications');
  if(preview&&!preview.hidden&&preview.dataset.revision!==String(info.revision))preview.reload();
  b.classList.toggle('urgent',!!info.active.length||info.failed);
  b.classList.toggle('unread',!!count);
  b.title=info.unread+' new notifications · '+info.active.length+' active issues';
  const key=offline?'offline':info.failed?'history':info.latest;
  // A recovery or dismissal must not sound like a new incident.
  const fresh=typeof key==='number'&&typeof lastAlarm==='number'?key>lastAlarm:key!==lastAlarm;
  if(key&&fresh&&displayPrefs().chime)alertChime();
  lastAlarm=key;
  $('#coverage')?.update();
  const history=$('#alertHistory');
  if(history&&history.dataset.revision!==String(info.revision))history.reload();
}
let selectedAlert=null,selectedDiagnostic=null;
// The server stores the original kind for older viewers and grouped alerts.
const lowDelayKind='Low delay failed';
const fallbackTitle='Live view tried buffered playback';
const fallbackAdvice='This affects live viewing only. If video is playing, no action is needed. If it keeps happening, try Buffered in Settings → Live playback.';
function noticeText(item){
  if(!item.key?.startsWith('diagnostic/')||!item.message.startsWith(lowDelayKind+' · '))return item.message;
  return fallbackTitle+item.message.slice(lowDelayKind.length);
}
function initAlertLink(){
  const list=div('notificationList');
  const b=dockButton('bell','Notifications',()=>toggle(menu.hidden));
  b.id='alertsLink';b.hidden=true;
  const clearAll=button('Clear all',async()=>{
    const through=Number(clearAll.dataset.through);
    if(!through)return;
    clearAll.disabled=true;
    try{
      await api('/api/alerts',{through});
      await refresh();
      if(!menu.hidden)menu.reload();
    }catch(e){clearAll.disabled=false;note(e.message);}
  },'ghost');
  clearAll.title='Clear notifications for all administrators. Keep history.';
  const menu=div('notificationPanel',div('notificationHead',el('strong','Notifications'),clearAll,
    dockButton('close','Close notifications',()=>{toggle(false);b.focus();})),list,
    button('View all notifications',()=>openHistory(null),'ghost'));
  menu.id='notifications';menu.hidden=true;
  b.setAttribute('aria-controls',menu.id);
  b.setAttribute('aria-expanded','false');
  const wrap=div('bellMenu',b,menu);
  $('#profile').before(wrap);
  let request=0;
  function openHistory(id){
    toggle(false);selectedAlert=id;
    if(view==='admin/alerts')render();
    else navTo('admin/alerts','');
  }
  let limit=5;
  function toggle(on){
    limit=5;clearAll.hidden=true;
    b.setAttribute('aria-expanded',String(on));menu.hidden=!on;
    if(!on){++request;return;}
    toggleProfile(false);
    list.replaceChildren(el('p','Loading alerts…'));
    menu.reload();
  }
  menu.reload=async()=>{
    const id=++request;
    menu.dataset.revision=String(state.alerts?.revision);
    try{
      const {items}=await api('/api/alerts');
      if(id!==request)return;
      list.replaceChildren();
      const inbox=items.filter(x=>!x.seen).sort((x,y)=>y.id-x.id);
      clearAll.dataset.through=inbox[0]?.id||0;
      clearAll.hidden=!inbox.length;clearAll.disabled=false;
      for(const item of inbox.slice(0,limit)){
        const update=item.key.startsWith('update/');
        const row=button('',()=>{
          if(update){toggle(false);navTo('admin/updates','');}
          else openHistory(item.id);
        },'notificationRow newNotice');
        const detection=item.key.startsWith('detection/');
        const login=item.key.startsWith('signin/');
        const diagnostic=item.key.startsWith('diagnostic/');
        const title=noticeText(item);
        row.append(el('strong',title),el('small',update?'Review update · '+localStamp(item.opened):detection?'Camera event · '+localStamp(item.opened):diagnostic?'Report Logs · '+localStamp(item.closed):(login?'Sign-in activity':item.closed?'Started':'Active')+' · '+localStamp(item.opened)));
        if(title!==item.message)row.append(el('small','Live video may be a few seconds behind. Recording is independent.'));
        if(!update&&!detection&&!diagnostic&&!login&&item.closed)row.append(el('small','Resolved · '+localStamp(item.closed),'resolvedAt'));
        const clear=dockButton('close','Clear notification · '+title,async()=>{
          clear.disabled=true;
          try{
            await api('/api/alerts',{id:item.id});
            await refresh();
            if(clear.isConnected&&!menu.hidden)menu.reload();
          }catch(e){clear.disabled=false;note(e.message);}
        });
        list.append(div('inboxItem',row,clear));
      }
      if(inbox.length>limit)list.append(button('Show more ('+(inbox.length-limit)+')',()=>{limit+=10;menu.reload();},'ghost'));
      if(!inbox.length)list.append(el('p','No new notifications.'));
    }catch(e){if(id===request)list.replaceChildren(el('p',e.message,'error'));}
  };
  for(const event of ['pointerdown','focusin'])document.addEventListener(event,e=>{
    if(!menu.hidden&&!wrap.contains(e.target))toggle(false);
  });
  document.addEventListener('keydown',e=>{
    if(e.key==='Escape'&&!menu.hidden){toggle(false);b.focus();}
  });
  window.addEventListener('hashchange',()=>toggle(false));
}
function eventPanel(alerts){
  const kind=alerts?'alerts':'activity';
  const list=div('eventRows'),pager=div('pagination');
  const search=el('input');search.type='search';search.placeholder=alerts?'Find an alert or camera':'Find a user, action or IP address';
  search.setAttribute('aria-label',search.placeholder);
  let rows=[],page=0,request=0;
  const mark=button('Clear all notifications',async()=>{
    try{
      await api('/api/alerts',{through:rows.reduce((n,r)=>Math.max(n,r.id),0)});
      await refresh();
    }catch(e){note(e.message);}
  },'ghost');
  const renew=dockButton('reset','Refresh history',load);
  const bar=div('eventTools',search,renew);
  if(alerts){mark.disabled=true;bar.append(mark);}
  const panel=settingsPanel(alerts?'Notifications':'Activity & sign-ins',bar,list,pager);
  if(alerts){
    const overview=div('coverage');
    overview.id='coverage';
    overview.update=()=>{
      const enabled=state.cameras.filter(c=>c.record&&c.status!=='Scheduled');
      const count=enabled.filter(c=>c.status==='Recording').length;
      const caption=!state.archive?'Storage disconnected':!enabled.length?'No cameras due to record':count+' of '+enabled.length+' recording';
      const indicator=div('',el('strong',caption),el('small',diskText()));
      overview.classList.toggle('fault',!!state.problem||count<enabled.length);
      overview.replaceChildren(indicator,button('View storage',()=>navTo('admin/storage',''),'ghost'));
    };
    overview.update();
    panel.id='alertHistory';panel.reload=load;
    const controls=div('eventTools',checkSetting('Play a sound on this device',displayPrefs().chime,on=>{
      displayPrefs().chime=on;saveDisplay();if(on)alertChime();
    }),button('Test sound',alertChime,'ghost'));
    panel.lastChild.prepend(overview,controls,el('small','Clearing affects all admins. Sound requires an open tab.'));
  }else{
    panel.lastChild.prepend(el('small','Latest 2,000 actions · Local time'));
  }
  async function load(){
    const id=++request;
    if(alerts)panel.dataset.revision=String(state.alerts?.revision);
    try{
      const result=await api('/api/'+kind);
      if(id!==request)return;
      rows=result.items;
      if(alerts&&selectedAlert!=null){
        const index=rows.findIndex(r=>r.id===selectedAlert);
        if(index>=0)page=Math.floor(index/20);
      }
      draw();
      if(alerts&&selectedAlert!=null){
        const target=list.querySelector('.highlightAlert');
        selectedAlert=null;
        if(target){target.tabIndex=-1;target.focus({preventScroll:true});target.scrollIntoView({block:'center'});}
      }
    }catch(e){list.replaceChildren(el('p',e.message,'error'));delete panel.dataset.revision;}
  }
  function draw(){
    const term=search.value.toLowerCase().trim();
    const shown=rows.filter(r=>[r.message,noticeText(r),r.actor,r.peer,r.action].join(' ').toLowerCase().includes(term));
    page=Math.min(page,Math.max(0,Math.ceil(shown.length/20)-1));
    mark.disabled=!!term||!rows.some(r=>!r.seen);
    list.replaceChildren();pager.replaceChildren();
    if(!shown.length)list.append(el('p',term?'No matches.':alerts?'No notifications yet.':'No activity yet.','quiet'));
    for(const r of shown.slice(page*20,page*20+20)){
      const line=alerts?div('eventRow',div('',el('strong',noticeText(r)),
        el('small',localStamp(r.opened)+(r.closed?' – '+localStamp(r.closed):''))),
        el('span',r.closed?(r.seen?'Resolved':'Resolved · New'):'Active',r.closed?'cleared':'warning')):
        div('eventRow',div('',el('strong',r.action),el('small',r.actor+' · '+r.peer)),el('small',localStamp(r.at)));
      if(alerts&&r.key.startsWith('update/')){
        line.querySelector('small').textContent=localStamp(r.opened);
        line.lastChild.replaceWith(div('incidentActions',el('span',r.seen?'Reviewed':'New',r.seen?'cleared':'warning'),
          button('App updates',()=>navTo('admin/updates',''),'ghost')));
      }
      if(alerts&&r.key.startsWith('diagnostic/')){
        line.lastChild.replaceWith(div('incidentActions',el('span',r.seen?'Reviewed':'New',r.seen?'cleared':'warning'),
          button('View report',()=>{
            selectedDiagnostic=Number(r.key.split('/').pop());
            navTo('admin/diagnostics','');
          },'ghost')));
        line.querySelector('small').textContent='Last reported · '+localStamp(r.closed);
        if(noticeText(r)!==r.message)line.firstChild.append(el('small',fallbackAdvice));
      }
      if(alerts&&r.key.startsWith('detection/')){
        line.querySelector('small').textContent=localStamp(r.opened);
        line.lastChild.replaceWith(div('incidentActions',el('span',r.seen?'Reviewed':'New',r.seen?'cleared':'warning'),
          button('View on timeline',()=>showDetection({camera:r.key.split('/')[1],at:r.opened}),'ghost')));
      }
      if(alerts&&r.key.startsWith('signin/')){
        line.lastChild.replaceWith(div('incidentActions',el('span',r.seen?'Reviewed':'New',r.seen?'cleared':'warning'),
          button('View activity',()=>navTo('admin/activity',''),'ghost')));
        line.querySelector('small').textContent=localStamp(r.opened);
      }
      if(alerts&&r.id===selectedAlert)line.classList.add('highlightAlert');
      if(alerts&&r.key.startsWith('camera/')){
        const id=r.key.slice(7);
        if(r.closed){
          const duration=Math.max(0,r.closed-r.opened);
          const elapsed=duration<60?duration+'s':Math.floor(duration/60)+'m '+duration%60+'s';
          line.querySelector('small').append(' · '+elapsed);
        }
        if(state.archive&&[...state.cameras,...(state.removed||[])].some(c=>c.id===id)){
          const review=button('View on timeline',()=>{
            const at=r.opened-15,t=new Date(at*1000);
            const day=[t.getFullYear(),String(t.getMonth()+1).padStart(2,'0'),String(t.getDate()).padStart(2,'0')].join('-');
            Object.assign(playbackPosition,{day,at,focus:id,selected:[id],monitor:'',jump:null});
            archiveTab='video';navTo('recordings','');
          },'ghost');
          review.title='15 seconds before the alert · Active archive';
          const badge=line.lastChild;
          line.append(div('incidentActions',badge,review));
        }
      }
      list.append(line);
    }
    if(shown.length>20){
      const prev=button('Newer',()=>{page--;draw();}),next=button('Older',()=>{page++;draw();});
      prev.disabled=!page;next.disabled=(page+1)*20>=shown.length;
      pager.append(prev,el('small',(page+1)+' / '+Math.ceil(shown.length/20)),next);
    }
  }
  search.oninput=()=>{page=0;draw();};
  load();return panel;
}
function portablePanel(reload){
  const path='/api/portable';
  const inventory=el('strong','Checking the active archive…'),hint=el('small'),setup=el('code');
  const result=el('p','', 'backupResult');result.setAttribute('role','status');
  const action=selectSetting('Backup action',[
    ['download','Download encrypted backup'],['drive','Save to a mounted drive'],
    ['verify','Verify a backup file'],['import','Import configuration from a file']
  ],'download',display).querySelector('select');
  const actionLabel=action.parentElement;
  const destination=el('select'),drive=el('label','Backup drive');drive.append(destination);
  const rescan=button('Rescan drives',scan,'ghost');
  const devices=div('eventTools',drive,rescan);
  const include=checkSetting('Include snapshots',false,display);
  const file=el('input'),source=el('label','Encrypted backup file');
  file.type='file';file.accept='.cpnvr';source.append(file);
  function secret(title,autocomplete){
    const box=el('input'),label=el('label',title);
    box.type='password';box.autocomplete=autocomplete;box.maxLength=256;
    label.append(box);return box;
  }
  const current=secret('Current admin password','current-password');
  const pass=secret('Backup passphrase','new-password'),confirmPass=secret('Confirm passphrase','new-password');
  const submit=button('Download backup',transfer,'primary');
  const details=el('details'),link=el('a','Download recovery tool');
  link.href=path+'/recovery';link.download='recovery.py';
  details.append(el('summary','How to recover clips and snapshots'),
    el('p','Keep the recovery tool with your backup. On a trusted computer with Python 3 and libsodium, run this command with your file name. Enter the passphrase when prompted.'),
    el('code','python3 recovery.py my-backup.cpnvr --media recovered'),
    el('small','Use a new folder. Recovered videos and photos are unencrypted. Match folder IDs to camera names in cameras.json. Camera passwords stay out of that folder.'),link);
  const fields=div('backupFields',current.parentElement,pass.parentElement,confirmPass.parentElement);
  const choices=div('backupChoices',actionLabel,devices,setup);
  const panel=settingsPanel('Encrypted backups',choices,inventory,include,source,hint,fields,
    div('backupActions',submit,result),details);
  panel.classList.add('portable');
  let info;
  destination.onchange=display;
  function display(){
    const mode=action.value,read=mode==='verify'||mode==='import',external=mode==='drive';
    const selected=info?.drives[destination.selectedIndex];
    inventory.hidden=read;include.hidden=read||!info?.snapshots;
    devices.hidden=!external;drive.hidden=!info?.drives.length;
    source.hidden=!read;confirmPass.parentElement.hidden=read;
    setup.hidden=!external||!selected?.command;
    setup.textContent=selected?.command||'';
    submit.disabled=!read&&(!info||(external&&(!selected||!!selected.command)));
    result.textContent='';
    submit.textContent=({download:'Download backup',drive:'Save and verify',verify:'Verify file',import:'Import configuration'})[mode];
    hint.textContent=({
      verify:'Checks the entire file and reports camera and media counts. Nothing is saved or changed.',
      import:'Only use a trusted backup. The app verifies the whole file and adds a local configuration copy below. Review it before choosing Restore. Media stays in the backup.',
      download:'Includes camera logins, schedules and monitors. Keep a separate passphrase of at least 12 characters somewhere safe. It cannot be reset.',
      drive:!selected?'Mount a separate drive or NAS share on the recorder, then rescan. Recording drives are excluded.':
        selected.command?'Create the private backup folder on the mount, then rescan.':
        'Saves one encrypted copy in couch-pups-backups and checks it. Use a separate passphrase of at least 12 characters. Keep at least 1 GiB free.'
    })[mode];
    if(info){
      const n=info.snapshots;
      include.querySelector('span').textContent='Include '+n+' snapshot'+(n===1?'':'s');
      include.querySelector('input').disabled=!n;
      const bytes=info.bytes-(include.querySelector('input').checked?0:info.photo_bytes);
      inventory.textContent='Configuration · '+info.locked+' locked clip'+(info.locked===1?'':'s')+
        (bytes?' · '+(bytes>1024**3?gb(bytes):(bytes/1024**2).toFixed(1)+' MiB')+' of media':'');
    }
  }
  async function scan(){
    info=null;rescan.disabled=true;display();
    try{
      info=await api(path);
      destination.replaceChildren(...info.drives.map(d=>new Option(d.target,d.target)));
      display();
    }catch(e){inventory.textContent=e.message;}
    finally{rescan.disabled=false;}
  }
  async function transfer(){
    const mode=action.value,read=!source.hidden;
    const data={action:mode,current:current.value,password:pass.value};
    result.classList.add('error');
    if(read&&!file.files.length){result.textContent='Choose a backup file.';return;}
    if(!current.value||Array.from(pass.value.trim()).length<12){result.textContent='Enter your admin password and a backup passphrase of at least 12 characters.';return;}
    if(!read){
      if(pass.value!==confirmPass.value){result.textContent='Passphrases must match.';return;}
      data.confirm=confirmPass.value;data.snapshots=include.querySelector('input').checked;
      if(mode==='drive'){
        const selected=info.drives[destination.selectedIndex];
        data.target=selected.target;data.device=selected.device;
      }
    }
    current.value=pass.value=confirmPass.value='';
    result.classList.remove('error');result.textContent=read?'Checking the entire file…':'Preparing encrypted backup…';
    panel.inert=true;
    try{
      const reply=await api(path,data);
      if(mode==='drive'){result.textContent='Saved and verified '+reply.name;return;}
      const url=path+'/'+reply.token;
      if(!read){
        const a=el('a');a.href=url;a.download='';a.click();
        result.textContent='Download requested. Check your browser’s downloads, then use Verify a backup file.';
        return;
      }
      const r=await fetch(url,{method:'POST',headers:{'X-NVR-Request':'1','Content-Type':'application/octet-stream'},body:file.files[0]});
      const verified=await r.json();
      if(!r.ok)throw Error(verified.error||'Verification failed.');
      if(mode==='import')await reload();
      result.textContent=(mode==='import'?'Configuration added below. ':'')+'Verified · '+cameraCount(verified.cameras)+' · '+verified.locked+' locked · '+verified.snapshots+' snapshots';
    }catch(e){result.textContent=e.message;result.classList.add('error');}
    finally{panel.inert=false;}
  }
  file.onchange=()=>{result.textContent='';};
  scan();return panel;
}

function backupsPanel(){
  const label=el('input');label.placeholder='Backup name';label.maxLength=64;
  label.setAttribute('aria-label','Backup name');
  const list=div('eventRows'),create=button('Create backup',()=>run({action:'create',label:label.value}),'primary');
  const panel=settingsPanel('Local configuration backups',
    el('p','Save cameras, their connection details, recording selections, weekly schedules, presets and monitors on this recorder.'),
    el('small','Restore keeps the current drives, storage policies, users and footage. These local copies share the system disk.'),
    div('eventTools',label,create),list);
  async function run(body){
    panel.inert=true;
    try{
      await api('/api/backups',body);
      label.value='';
      if(body.action==='restore'){await refresh();render();}
      else await load();
      note(({create:'Configuration saved.',restore:'Configuration restored. A copy of the previous setup was saved.',delete:'Backup removed.'})[body.action],true);
    }catch(e){note(e.message);}
    finally{panel.inert=false;}
  }
  async function load(){
    try{
      const {items}=await api('/api/backups');
      list.replaceChildren(el('small',items.length+' of 30 backup slots used'));
      for(const r of items){
        const restore=button('Restore',async()=>{
          if(await confirmAction('Replace cameras, monitors and schedules? '+cameraCount(r.recording)+' will be enabled for recording. '+(state.loop?'The current loop policy can recycle old unlocked clips. ':'')+'Recording may be interrupted. The current setup will be backed up first.', 'Restore '+r.label+'?', 'Restore configuration'))
            run({action:'restore',id:r.id,confirm:true});
        },'ghost');
        restore.disabled=r.invalid||items.length>=30;
        const remove=dockButton('trash','Delete backup '+(r.label||'unreadable'),async()=>{
          if(await confirmAction('Permanently remove this configuration backup? Camera recordings stay on disk.','Delete backup?','Delete backup'))
            run({action:'delete',id:r.id,confirm:true});
        });
        list.append(div('eventRow',div('',el('strong',r.invalid?'Unreadable backup':r.label),
          el('small',r.invalid?'Restore unavailable':localStamp(r.at)+' · '+cameraCount(r.cameras)+' · '+r.monitors+' monitors')),div('buttons',restore,remove)));
      }
    }catch(e){list.replaceChildren(el('p',e.message,'error'));}
  }
  load();return div('settingsSide',portablePanel(load),panel);
}

function recordingSettings(){
  const list=div('eventRows');
  for(const c of alphabetical()){
    const plan=c.schedule;
    const status=el('span','','recordStatus'),retry=el('small','','retryNote');
    const details=div('scheduleInfo',div('scheduleName',el('strong',c.name),status),
      el('small',plan?'Weekly · '+plan.zone:'Continuous'));
    if(plan)for(const row of plan.windows){
      const days=row.days.length===7?'Every day':row.days.map(i=>['Mon','Tue','Wed','Thu','Fri','Sat','Sun'][i]).join(', ');
      details.append(el('small',days+' · '+row.start+' – '+row.end+(row.end<row.start?' (+1 day)':'')));
    }
    const info=el('small');
    details.append(info,retry);
    const events=button('Camera events',()=>detectionEditor(cam(c.id)),'ghost');
    events.disabled=!c.onvif||!c.detection;
    events.title=events.disabled?'Configure ONVIF in camera settings first':'Detection settings for '+c.name;
    const edit=button('Edit schedule',()=>scheduleEditor(cam(c.id)),'ghost');
    const toggle=recordButton(c,note);
    const row=div('eventRow scheduleRow',details,div('buttons',events,edit,toggle));
    row.update=()=>{
      const camera=cam(c.id);
      if(!camera)return;
      info.textContent=detectionSummary(camera);
      status.textContent=camera.record?camera.status:'Off';
      status.dataset.state=camera.record?camera.status.toLowerCase():'off';
      const last=camera.last_retry;
      retry.hidden=!last;
      if(last)retry.textContent=last.count+(last.count===1?' retry':' retries')+' · '+last.reason+' · '+localStamp(last.at);
      edit.disabled=!state.archive||!state.configured;
    };
    row.update();
    list.append(row);
  }
  if(!list.childElementCount)list.append(el('p','Add a camera to configure recording.'));
  const health=settingsPanel('Recording health',healthReport());
  const actions=div('eventTools',el('small',state.archive?
    'Saving a schedule enables recording. Stop pauses future windows until you start again.':
    'Choose a recording destination in Storage.'));
  if(state.archive&&state.manage_storage&&state.cameras.length)actions.append(button('Recording cameras',()=>storageDialog(true),'ghost'));
  if(!state.archive)actions.append(button('Open storage',()=>navTo('admin/storage',''),'primary'));
  const schedules=settingsPanel('Cameras and schedules',actions,list);
  return div('recordingPanels',health,schedules);
}
function planFields(c,changed=()=>{}){
  let weekly=!!c.schedule;
  const group=div('planWindows'),windows=div('planList');
  const mode=modes('Recording mode',[['always','Continuous'],['weekly','Weekly']],weekly?'weekly':'always',v=>{
    weekly=v==='weekly';group.hidden=!weekly;changed();
  });
  const zone=c.schedule?.zone||Intl.DateTimeFormat().resolvedOptions().timeZone||'UTC';
  const zones=new Set([zone,'UTC',...(Intl.supportedValuesOf?.('timeZone')||[])]);
  let selected=zone;
  const timeZone=selectSetting('Schedule time zone',[...zones].sort().map(z=>[z,z.replaceAll('_',' ')]),zone,v=>selected=v);

  const add=button('Add time window',()=>appendWindow(),'ghost');
  function appendWindow(row={days:[0,1,2,3,4,5,6],start:'08:00',end:'18:00'}){
    const days=div('weekdays');
    ['Mon','Tue','Wed','Thu','Fri','Sat','Sun'].forEach((title,i)=>{
      const b=button(title,()=>b.setAttribute('aria-pressed',String(b.getAttribute('aria-pressed')!=='true')));
      b.setAttribute('aria-pressed',String(row.days.includes(i)));days.append(b);
    });
    const clock=(title,value)=>{
      const label=el('label',title),input=el('input');input.type='time';input.value=value;
      label.append(input);return label;
    };
    const start=clock('Start',row.start),end=clock('End',row.end);
    const remove=dockButton('trash','Remove time window',()=>{card.remove();add.disabled=false;});
    const card=div('planCard',days,div('planTimes',start,end,remove));
    card.values=()=>({start:start.lastChild.value,end:end.lastChild.value,
      days:[...days.children].flatMap((b,i)=>b.getAttribute('aria-pressed')==='true'?[i]:[])});
    windows.append(card);add.disabled=windows.childElementCount>=14;
  }
  for(const row of c.schedule?.windows||[undefined])appendWindow(row);
  group.hidden=!weekly;
  group.append(timeZone,el('small','Overnight schedules use the day they start.'),windows,add);
  group.addEventListener('change',changed);
  group.addEventListener('click',e=>{if(e.target.closest('button'))changed();});
  function read(){
    const schedule=weekly?{zone:selected,windows:[...windows.children].map(n=>n.values())}:null;
    if(weekly&&(!schedule.windows.length||schedule.windows.some(r=>!r.days.length||!r.start||!r.end||r.start===r.end))){
      throw Error('Choose days and distinct start and end times for each window.');
    }
    return schedule;
  }
  return {mode,group,read,weekly:()=>weekly};
}
function scheduleEditor(c){
  const dialog=el('dialog',undefined,'planDialog');
  dialog.setAttribute('aria-label','Recording schedule');
  const {mode,group,read}=planFields(c);
  const error=el('small','','error');error.setAttribute('role','alert');
  const save=button('Save schedule',async()=>{
    let schedule;
    try{schedule=read();}catch(e){error.textContent=e.message;return;}
    if(!state.archive||!state.configured){error.textContent='Set up storage before enabling recording.';return;}
    const message=c.detection?.triggers.length?'Apply this schedule to event-only recording?':schedule?'Enable recording during these weekly windows and stop outside them?':'Enable continuous recording at all hours?';
    if(!await confirmAction(message+(state.loop?' Loop recording can recycle older unlocked clips.':''),'Change recording for '+c.name+'?','Apply schedule'))return;
    save.disabled=true;
    try{
      await api('/api/storage',{action:'schedule',id:c.id,schedule,confirm:true});
      dialog.close();await refresh();render();note('Schedule saved.',true);
    }catch(e){error.textContent=e.message;}
    finally{save.disabled=false;}
  },'primary');
  dialog.append(div('dialogHead',el('h2',c.name),dockButton('close','Close',()=>dialog.close())),
    div('panelBody',el('strong','Recording schedule'),mode,group,...(c.record?[]:[el('small','Saving enables recording for this camera.')]),error),
    div('formActions',button('Cancel',()=>dialog.close()),save));
  dialog.onclose=()=>dialog.remove();
  document.body.append(dialog);dialog.showModal();
}
function drawAvatar(target,choice={},member){
  const {icon='initial',color='blue',version}=choice||{};
  target.dataset.color=color;
  if(icon==='photo'&&version){
    const path=member?'/api/users/photo?name='+encodeURIComponent(member)+'&':'/api/profile/photo?';
    const src=path+'v='+encodeURIComponent(version);
    if(target.firstChild?.getAttribute?.('src')===src)return;
    const image=el('img');image.alt='';image.draggable=false;
    image.onerror=()=>{if(image.isConnected)target.textContent=(member||state.account.name)[0].toUpperCase();};
    image.src=src;target.replaceChildren(image);
  }else if(icon==='initial')target.textContent=(member||state.account.name)[0].toUpperCase();
  else target.replaceChildren(dockButton(icon,icon,null).firstChild);
}
function profileOptions(){
  const panel=el('details',undefined,'panel iconPanel');
  const error=el('small','','error');error.setAttribute('role','alert');
  const symbols=div('avatarChoices'),colors=div('avatarChoices'),preview=el('span',undefined,'profilePreview');
  let {icon='initial',color='blue',version}=state.account.avatar||{};
  const file=el('input');file.type='file';file.accept='image/jpeg,image/png,image/webp';file.hidden=true;
  const upload=iconLabel('camera','Upload photo',()=>file.click());
  const crop=el('canvas'),sample=el('canvas'),zoom=el('input');
  crop.width=crop.height=384;sample.width=sample.height=128;
  crop.tabIndex=0;crop.setAttribute('aria-label','Move photo with arrow keys or drag');
  zoom.type='range';zoom.min='1';zoom.max='4';zoom.step='0.01';zoom.value='1';
  const zoomLabel=el('label','Zoom');zoomLabel.append(zoom);
  const guide=div('cropGuide',crop);
  const cropper=div('photoCrop',guide,div('cropTools',zoomLabel,el('small','Drag or use the arrow keys to reposition.')));
  let image=null,x=0,y=0,drag=null;
  function drawCrop(){
    const size=Math.min(image.width,image.height)/Number(zoom.value);
    x=Math.min(image.width-size/2,Math.max(size/2,x));
    y=Math.min(image.height-size/2,Math.max(size/2,y));
    for(const canvas of [crop,sample]){
      const ctx=canvas.getContext('2d');
      ctx.fillStyle='#142037';ctx.fillRect(0,0,canvas.width,canvas.height);
      ctx.imageSmoothingQuality='high';
      ctx.drawImage(image,x-size/2,y-size/2,size,size,0,0,canvas.width,canvas.height);
    }
    zoom.setAttribute('aria-valuetext',Math.round(100*zoom.value)+'%');
  }
  function pan(dx,dy){
    const scale=Math.min(image.width,image.height)/Number(zoom.value)/crop.clientWidth;
    x-=dx*scale;y-=dy*scale;drawCrop();
  }
  crop.onpointerdown=e=>{
    if(e.button!==0||drag)return;
    crop.setPointerCapture(e.pointerId);drag=e;
  };
  crop.onpointermove=e=>{
    if(e.pointerId!==drag?.pointerId)return;
    pan(e.clientX-drag.clientX,e.clientY-drag.clientY);drag=e;
  };
  crop.onlostpointercapture=()=>{drag=null;};
  crop.onkeydown=e=>{
    const step=e.shiftKey?12:3;
    const delta={ArrowLeft:[-step,0],ArrowRight:[step,0],ArrowUp:[0,-step],ArrowDown:[0,step]}[e.key];
    if(delta){e.preventDefault();pan(...delta);}
  };
  zoom.oninput=drawCrop;
  file.onchange=async()=>{
    const selected=file.files[0];file.value='';
    if(!selected)return;
    error.textContent='';
    if(!['image/jpeg','image/png','image/webp'].includes(selected.type)||selected.size>20*1024*1024){
      error.textContent='Choose a JPEG, PNG or WebP photo up to 20 MB.';return;
    }
    const url=URL.createObjectURL(selected);
    upload.disabled=save.disabled=true;
    try{
      const candidate=new Image();candidate.src=url;await candidate.decode();
      if(!panel.isConnected)return;
      image=candidate;x=image.width/2;y=image.height/2;zoom.value='1';icon='photo';
      refreshChoices();crop.focus();
    }catch{error.textContent='This photo could not be opened. Try another image.';}
    finally{URL.revokeObjectURL(url);upload.disabled=save.disabled=false;}
  };
  function refreshChoices(){
    cropper.hidden=!(icon==='photo'&&image);
    if(cropper.hidden)drawAvatar(preview,{icon,color,version});
    else{preview.replaceChildren(sample);drawCrop();}
    save.disabled=icon==='photo'&&!image;
    colors.parentNode.hidden=icon==='photo';
    for(const b of symbols.children){
      b.setAttribute('aria-pressed',String(b.value===icon));
      drawAvatar(b,{icon:b.value,color});
    }
    for(const b of colors.children)b.setAttribute('aria-pressed',String(b.value===color));
  }
  for(const value of ['initial','paw','camera','room','heart','star','shield']){
    const b=button('',()=>{icon=value;refreshChoices();});
    b.value=value;b.title=value==='initial'?'Use initial':value[0].toUpperCase()+value.slice(1)+' icon';
    b.setAttribute('aria-label',b.title);symbols.append(b);
  }
  for(const value of ['blue','teal','purple','rose','orange','slate']){
    const b=button('',()=>{color=value;refreshChoices();});
    b.value=value;b.dataset.color=value;b.title=value[0].toUpperCase()+value.slice(1);
    b.setAttribute('aria-label',b.title);colors.append(b);
  }
  const save=button('Save icon',async()=>{
    panel.inert=true;error.textContent='';
    const chosen={icon,color};
    try{
      if(icon==='photo'){
        for(const q of [.9,.78,.62,.45]){
          chosen.photo=sample.toDataURL('image/jpeg',q).split(',')[1];
          if(chosen.photo.length<=15000)break;
        }
      }
      const result=await api('/api/profile',chosen);
      state.account.avatar=result.avatar;
      version=result.avatar?.version;image=null;
      refreshChoices();
      drawAvatar($('#avatar'),state.account.avatar);
      renderedConfig=configSignature();
      note('Profile icon saved.',true);
    }catch(e){error.textContent=e.message;}
    finally{panel.inert=false;}
  },'primary');
  const reset=button('Reset',()=>{icon='initial';color='blue';image=null;refreshChoices();},'ghost');
  const summary=el('summary','Profile icon','panelTitle');
  summary.append(dockButton('down','Expand',null).firstChild);
  panel.append(summary,
    div('panelBody',preview,div('iconPicker',el('small','Symbol'),symbols,
      div('iconPicker',el('small','Color'),colors),file,upload,cropper,error)),
    div('iconActions',reset,save));
  refreshChoices();
  return panel;
}

function reportExplanation(r){
  const retry='Compare other devices at the same time. If only one viewer is affected, try Low quality for the monitor or Compatibility under Settings → Live playback.';
  const script='Reload the viewer. If it recurs, note the action, device and source location when reporting it.';
  const hints={
    nullRead:'The script tried to read a property of null.',
    undefinedRead:'The script tried to read a property of an undefined value.',
    notFunction:'The value called by the script was not a function.',
    notDefined:'The script referenced a name that was not defined.',
    fetchFailed:'A network request failed before returning a response.',
    quota:'The browser reported that a storage quota was exceeded.',
    blockedPlay:'The browser requires a tap or click to start playback.',
    invalidJson:'The response could not be read as JSON.',
    scriptLoad:'A script failed to load.',styleLoad:'A linked resource failed to load.',
    startupTimeout:'Buffered video did not start within 17 seconds. The viewer tried Compatibility mode.',
    progressTimeout:'Buffered video stopped advancing for at least 18 seconds.'
  };
  switch(r.kind){
    case lowDelayKind:
      return [DirectLive.fallbackInfo(r.code),r.code%100===8?
        'Try Low quality for this monitor. If the queue keeps filling, use Compatibility under Settings → Live playback. Recording runs separately.':fallbackAdvice];
    case 'Buffered playback stalled':
      return [hints[r.detail]||'The buffered player timed out waiting for video to start or advance.',
        'If this follows a screen lock, check whether playback resumes on unlock. Otherwise, compare a single camera with the full monitor. '+retry];
    case 'Video error':
      return [[null,'Playback was cancelled.','The video transfer failed.','The browser received video but could not decode it.',
        'The browser could not play this media source.'][r.code]||'The browser reported a media error.',
        r.code>=3?'Test the same camera on another device. Check that the stream uses a supported codec such as H.264. For live video, try Compatibility mode.':retry];
    case 'Buffered playback failed':
      return ['The HLS player reported a fatal error and tried to reconnect.',
        /Load|network/.test(r.detail)?'Check the viewer’s connection to the recorder and whether the live stream is still available.':retry];
    case 'Playlist unavailable':
      return ['The viewer could not retrieve the live video playlist after five attempts.',
        'Test the camera stream in camera settings. Check whether other cameras on this recorder play.'];
    case 'Recorder unreachable':
      return ['The browser did not receive a response from the recorder.',
        'Check that the recorder is running and reachable from this device. Compare the event time with the receipt time below for delayed reports.'];
    case 'Request failed':
      return ['The recorder could not complete this request.',
        r.type==='PermissionError'?'Check access to the target directory as the account running the recorder.':
        /errno 28\b|SQLITE_FULL/.test(r.detail)?'Check free space on both the recording drive and the system disk.':
        'Match the receipt time and source location with the recorder service log. Check storage access and the affected operation.'];
    case 'Server error':
      return ['The recorder returned an HTTP error to this browser.',
        'Look for a matching Request failed entry from the recorder. Check the recorder service log at the same time.'];
    case 'Resource failed':
      return [hints[r.detail]||'The browser could not load a required file.',
        'Reload the viewer and check that the recorder is serving the installed web files.'];
    case 'Unhandled rejection':
      return [hints[r.detail]||'An asynchronous operation failed without an error handler.',script];
    default:
      return [hints[r.detail]||'A script stopped with an uncaught error.',script];
  }
}
function reportDetails(r,where){
  const [message,advice]=reportExplanation(r);
  const body=div('reportBody');
  const field=(label,value)=>{
    if(value)body.append(el('span',label),el('div',value));
  };
  field('What happened',message);
  field('What to check',advice);
  const code=r.code?(r.kind==='Video error'?'MediaError ':r.kind===lowDelayKind?'Player code ':'HTTP ')+r.code:'';
  field('Technical details',[r.type,code,r.detail,where].filter(Boolean).join(' · ')||'No further error details were recorded.');
  field('Reported from',[r.screen,r.actor,r.device,r.peer].join(' · '));
  field('Received',new Date(r.received).toLocaleString()+' · Report #'+r.id);
  return body;
}

function diagnosticsPanel(){
  const list=div('eventRows'),summary=el('small','Loading reports…'),filter=el('select');
  let target=selectedDiagnostic;
  selectedDiagnostic=null;
  filter.setAttribute('aria-label','Filter by device');
  const refresh=button('Refresh',()=>load(),'ghost');
  let rows=[],loading=false;
  const clear=button('Clear log',async()=>{
    const through=rows[0]?.id;
    if(through&&await confirmAction('Clear the report log for all administrators? Activity and notifications will stay intact.'))load({through});
  },'ghost');
  clear.disabled=true;
  const panel=settingsPanel('Report Logs',div('eventTools',filter,refresh,clear),summary,list);
  panel.id='browserDiagnostics';
  panel.redraw=()=>load();
  const device=r=>r.device==='Recorder'?'Recorder':r.device+' · '+r.peer;
  function draw(){
    const shown=rows.filter(r=>!filter.value||filter.value===device(r));
    clear.disabled=!rows.length||!!filter.value;
    summary.textContent=shown.length?shown.length+(shown.length===1?' entry':' entries')+' · Updated '+new Date().toLocaleTimeString():'No errors reported.';
    const expanded=new Set([...list.querySelectorAll('details[open]')].map(n=>n.dataset.report));
    list.replaceChildren();
    for(const r of shown){
      const where=r.file?[r.file,r.line,r.col].filter(Boolean).join(':'):'';
      const media=['','','Network','Decode','Unsupported source'];
      const fallback=r.kind===lowDelayKind;
      const code=fallback?'':r.kind==='Video error'?media[r.code]:r.code?'HTTP '+r.code:'';
      const title=[fallback?fallbackTitle:r.kind,r.type,code,r.count>1?'×'+r.count:''].filter(Boolean).join(' · ');
      const line=el('details',undefined,'reportEntry');
      line.dataset.report=String(r.id);
      const heading=el('summary',undefined,'eventRow');
      heading.append(div('',el('strong',title),el('small',[r.actor,device(r)].join(' · ')),
        el('small',[r.screen,where].filter(Boolean).join(' · '))),el('small',new Date(r.at).toLocaleString()));
      line.append(heading,reportDetails(r,where));
      if(r.id===target)line.classList.add('highlightAlert');
      line.open=r.id===target||expanded.has(line.dataset.report);
      list.append(line);
    }
    if(target){
      const match=list.querySelector('.highlightAlert summary');
      if(match){
        match.focus({preventScroll:true});
        match.scrollIntoView({block:'center'});
      }else summary.textContent='This report is no longer in the log.';
      target=null;
    }
  }
  filter.onchange=draw;
  async function load(body){
    if(loading&&!body)return;
    const request=loading={};
    try{
      const since=!body&&rows.length?'?latest='+rows[0].id:'';
      const result=await api('/api/diagnostics'+since,body);
      if(loading!==request)return;
      if(result.unchanged){
        if(summary.textContent.startsWith('Could not'))draw();
        return;
      }
      rows=result.items;
      const selected=filter.value;
      const devices=[...new Set(rows.map(device))].sort();
      filter.replaceChildren(new Option('All devices',''),...devices.map(d=>new Option(d,d)));
      if(devices.includes(selected))filter.value=selected;
      draw();
    }catch{summary.textContent='Could not update reports. Try Refresh.';}
    finally{if(loading===request)loading=false;}
  }
  load();
  return panel;
}

const eventTypes={motion:'Motion',pet:'Pet',person:'Person',vehicle:'Vehicle',package:'Package',
  sound:'Sound',tampering:'Tampering',intrusion:'Intrusion',crossing:'Line crossing'};
const eventIcons={motion:'pulse',pet:'paw',person:'person',vehicle:'vehicle',package:'parcel',
  sound:'sound',tampering:'shield',intrusion:'room',crossing:'crossing'};
function eventGlyph(kind){
  return dockButton(eventIcons[kind]||'record','',null).firstChild;
}
function detectionSummary(c){
  const info=c.event_info;
  if(!info)return 'Checking camera events…';
  const names=info.kinds.map(k=>eventTypes[k]).join(', ');
  return [info.status,names,c.detection?.triggers.length?'Event-only recording':''].filter(Boolean).join(' · ');
}
function detectionEditor(c){
  const dialog=el('dialog',undefined,'orderDialog detectionEditor');
  const cfg=c.detection,info=c.event_info;
  dialog.setAttribute('aria-label','Camera events');
  const known=Object.keys(eventTypes).filter(k=>[...info.kinds,...cfg.notify,...cfg.triggers].includes(k));
  const notify=new Set(cfg.notify),triggers=new Set(cfg.triggers);
  let before=cfg.before,after=cfg.after,enabled=cfg.enabled,only=!!triggers.size;
  const body=div('orderBody'),options=div('detectGroup'),timing=div('detectGroup');
  const error=el('small','','error');error.setAttribute('role','alert');
  const collecting=checkSetting('Collect ONVIF events',enabled,on=>{enabled=on;update();});
  const mode=checkSetting('Event-only recording',only,on=>{only=on;update();});
  const chooser=(label,values)=>div('detectGroup',el('strong',label),
    div('detectTypes',...known.map(k=>checkSetting(eventTypes[k],values.has(k),on=>{
      if(on)values.add(k);else values.delete(k);
    }))));
  const seconds=a=>a.map(n=>[n,n+' seconds']);
  timing.append(chooser('Record when detected',triggers),
    div('detectTypes',selectSetting('Before',seconds([5,10,15,30]),before,x=>before=+x),
      selectSetting('After',seconds([10,20,30,60]),after,x=>after=+x)),
    el('small','If the event feed fails, the recorder saves all footage until events return.'));
  const available=state.archive&&state.configured;
  mode.querySelector('input').disabled=!available&&!only;
  mode.title=available?'':'Set up storage first';
  if(known.length)options.append(chooser('Notify administrators',notify),
    div('detectGroup recordingChoice',mode,el('small','During recording hours, save only selected events and the time around them. Clips remain unlocked.')),
    timing,...(c.record?[]:[el('small','Recording is off. Use Start recording when ready.')]));
  else options.append(el('small','Waiting for supported events. Check the camera’s ONVIF and detection settings, then reopen this panel.'));
  const update=()=>{options.hidden=!enabled;timing.hidden=!only;};
  update();
  const save=button('Save events',async()=>{
    if(enabled&&only&&!triggers.size){error.textContent='Select a recording trigger.';return;}
    const detection={enabled,notify:enabled?[...notify]:[],triggers:enabled&&only?[...triggers]:[],before,after};
    if(c.record&&!!cfg.triggers.length!==!!detection.triggers.length){
      const prompt=detection.triggers.length?'Only selected events and their surrounding footage will be saved during recording hours. Missed camera events can leave gaps.':'Save all footage during recording hours?';
      if(!await confirmAction(prompt+' This restarts recording for this camera.','Change recording for '+c.name+'?','Apply'))return;
    }
    save.disabled=true;
    try{
      await api('/api/storage',{action:'detection',id:c.id,detection,confirm:true});
      dialog.close();await refresh();
      const inline=$('#inlineEvents');
      if(inline)inline.textContent=detectionSummary(cam(c.id));
      if(view==='admin/recording'&&!document.querySelector('dialog[open]'))render();
      note('Event settings saved.',true);
    }catch(e){error.textContent=e.message;save.disabled=false;}
  },'primary');
  body.append(el('strong',c.name),el('small',detectionSummary(c)),collecting,options,error,
    div('formActions',button('Cancel',()=>dialog.close(),'ghost'),save));
  dialog.append(div('dialogHead',el('h2','Camera events'),dockButton('close','Close',()=>dialog.close())),body);
  dialog.onclose=()=>dialog.remove();document.body.append(dialog);dialog.showModal();
}

// The recorder restarts during installation. Only retry status reads, never the install request.
let updateDialog=null;
function showUpdateProgress(){
  if(updateDialog)return;
  const modal=el('dialog',undefined,'updateProgress');
  const title=el('h2','Installing update…'),message=el('p','The recorder will restart. Sign-in will open when it’s ready.');
  title.id='updateProgressTitle';
  modal.setAttribute('aria-labelledby',title.id);
  const status=div('',title,message);
  status.setAttribute('role','status');
  const progress=el('progress');
  progress.setAttribute('aria-label','Update in progress');
  modal.append($('.identity .brand').cloneNode(true),status,progress);
  modal.oncancel=e=>e.preventDefault();
  document.body.append(modal);
  updateDialog=modal;
  modal.showModal();
}
function closeUpdateProgress(){
  updateDialog.close();updateDialog.remove();updateDialog=null;
}
async function waitForRecorder(){
  const modal=updateDialog;
  const title=modal.querySelector('h2'),message=modal.querySelector('p');
  const start=Date.now();
  let reconnecting=false;
  while(modal===updateDialog){
    await new Promise(resolve=>setTimeout(resolve,1500));
    const controller=new AbortController();
    const timeout=setTimeout(()=>controller.abort(),5000);
    let response,info;
    try{
      response=await fetch('/api/updates',{cache:'no-store',signal:controller.signal});
      if(response.status===401){
        location.replace('/login');
        return;
      }
      if(response.ok)info=await response.json();
    }catch{
      // The socket can close before the last response or stay down during startup.
    }finally{clearTimeout(timeout);}
    if(info&&info.busy!=='install'){
      if(!info.error)info.error='Installation couldn’t be confirmed. Check the installed version before retrying.';
      return info;
    }
    if(response?.status===403)throw Error('Administrator access is required.');
    if(!info&&!reconnecting&&!modal.querySelector('a')){
      reconnecting=true;
      title.textContent='Reconnecting to the recorder…';
      message.textContent='This can take a moment during a restart. Sign-in will open automatically.';
    }
    if(Date.now()-start>90000&&!modal.querySelector('a')){
      title.textContent='Still waiting for the recorder';
      message.textContent='Check the recorder and network connection. We’ll keep trying to reconnect.';
      const link=el('a','Open sign-in','action');link.href='/login';modal.append(link);
    }
  }
}

function updatesPanel(){
  const heading=el('strong','Loading version…'),stamp=el('small');
  const check=button('Check for updates',()=>load({action:'check'}),'primary');
  const result=el('small');result.setAttribute('role','status');
  const daily=checkSetting('Check daily and notify administrators',true,on=>load({action:'schedule',daily:on}));
  const details=div('updateDetails');
  const file=el('input');file.type='file';file.accept='.cpupdate';file.hidden=true;
  const upload=button('Upload update',()=>file.click(),'ghost');
  file.onchange=()=>{
    const selected=file.files[0];file.value='';
    if(selected)load(selected);
  };
  const help=el('small','Offline recorder? Choose the signed .cpupdate file from the GitHub README. You can review it before installing.');
  const actions=div('backupActions',check,upload,file);
  const panel=settingsPanel('App updates',div('coverage',div('',heading,stamp),actions),daily,result,details,help);
  check.disabled=upload.disabled=true;daily.hidden=true;
  let timer;
  async function load(body){
    if(updateDialog)return;
    clearTimeout(timer);
    check.disabled=upload.disabled=true;daily.querySelector('input').disabled=true;
    const uploading=body instanceof File;
    if(body){
      details.replaceChildren();result.classList.remove('error');
      result.textContent=uploading?'Verifying the update file…':body.action==='install'?'Preparing update…':'Working…';
    }
    try{
      const installing=body?.action==='install';
      if(installing)showUpdateProgress();
      let info;
      try{
        if(uploading){
          if(!body.size||body.size>32*1024*1024+4096)throw Error('Choose a .cpupdate file up to 32 MiB.');
          const response=await fetch('/api/updates/upload',{method:'POST',body,
            headers:{'Content-Type':'application/octet-stream','X-NVR-Request':'1'}});
          if(response.status===401){location.replace('/login');return;}
          const preview=await response.json();
          if(!response.ok)throw Error(preview.error||'The update could not be verified.');
          info={...await api('/api/updates'),...preview,error:''};
        }else info=await api('/api/updates',body);
      }catch(e){
        // A restart may interrupt the acknowledgement. Ask for status before reporting a failure.
        if(!installing||!(e instanceof TypeError||e instanceof SyntaxError))throw e;
      }
      if(!info||info.busy==='install'){
        showUpdateProgress();
        info=await waitForRecorder();
        if(!info)return;
      }
      if(updateDialog)closeUpdateProgress();
      if(!panel.isConnected)return;
      heading.textContent='Installed '+info.version;
      const mode=info.mode==='pilot'?'Pilot':info.mode==='package'?'Debian package':'Source';
      stamp.textContent=mode+(info.checked?' · Last check '+localStamp(info.checked):' · No checks yet');
      check.disabled=upload.disabled=!!info.busy||info.mode==='source';
      daily.hidden=upload.hidden=help.hidden=info.mode==='source';
      const box=daily.querySelector('input');
      box.disabled=!!info.busy||!!info.upload;box.checked=info.daily;
      details.replaceChildren();
      result.classList.toggle('error',!!info.error&&!info.busy);
      if(info.busy){
        result.textContent=info.busy==='upload'?'Verifying the update file…':'Checking GitHub…';
        timer=setTimeout(()=>{if(panel.isConnected)load();},1800);
      }else if(info.mode==='source'){
        result.textContent='Install the Debian package to enable app updates.';
      }else{
        check.textContent='Check for updates';check.onclick=()=>load({action:'check'});
        result.textContent=info.upload?'File verified. Confirm installation within 15 minutes.':info.error||(info.available?'Verified update available.':info.checked?'You’re up to date.':'Updates install only when you approve them.');
        if(info.available){
          const current=el('input'),label=el('label','Current admin password');
          current.type='password';current.autocomplete='current-password';label.append(current);
          const install=button('Install update',async()=>{
            if(!current.value){current.focus();return;}
            if(!await confirmAction('The recorder will save a configuration backup and restart. Recording will have a gap and everyone will be signed out.','Install '+info.available+'?','Install and restart'))return;
            const password=current.value;current.value='';
            load({action:'install',version:info.available,confirm:true,current:password,upload:info.upload});
          },'primary');
          const review=div('backupActions',install,button('Backups',()=>navTo('admin/backups',''),'ghost'));
          if(info.upload)review.append(button('Cancel upload',()=>load({action:'discard',upload:info.upload}),'ghost'));
          details.append(el('strong',(info.upload?'Uploaded version ':'Version ')+info.available),
            el('small','Installing interrupts recording and signs everyone out. Choose a quiet time.'),label,
            review);
        }
      }
    }catch(e){
      if(updateDialog)closeUpdateProgress();
      result.textContent=e.message;result.classList.add('error');
      check.disabled=upload.disabled=false;daily.querySelector('input').disabled=false;
      check.textContent='Refresh status';check.onclick=()=>load();
    }
  }
  load();return panel;
}
