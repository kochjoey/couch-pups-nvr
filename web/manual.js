'use strict';
window.setupManual=function(scope,root,signal){
const embedded=scope!==document;
const prefix=embedded?'#manual/':'#';
const get=id=>scope.getElementById(id);
const chapters=[...scope.querySelectorAll('main>section')];
const rail=get('chapters'),menu=get('menu');
const search=get('search'),contents=get('contents'),results=get('results'),pager=get('pager');
const title=node=>node.firstElementChild.textContent;
function link(node,label=title(node)){
  const a=document.createElement('a');
  a.href=prefix+node.id;
  a.textContent=label;
  return a;
}
function drawer(open){
  rail.classList.toggle('open',open);
  menu.setAttribute('aria-expanded',String(open));
  menu.setAttribute('aria-label',open?'Close contents':'Open contents');
}
function theme(dark){
  root.classList.toggle('dark',dark);
  get('theme').setAttribute('aria-pressed',String(dark));
  get('theme').querySelector('span').textContent=dark?'Light mode':'Dark mode';
  get('theme').title=dark?'Light mode':'Dark mode';
}
try{theme(localStorage.getItem('nvr.manualTheme')!=='light');}catch{theme(true);}
get('theme').onclick=()=>{
  theme(!root.classList.contains('dark'));
  try{localStorage.setItem('nvr.manualTheme',root.classList.contains('dark')?'dark':'light');}catch{}
};
get('print').onclick=()=>window.print();
menu.onclick=()=>drawer(!rail.classList.contains('open'));
scope.addEventListener('pointerdown',e=>{
  if(!rail.contains(e.target)&&!menu.contains(e.target))drawer(false);
});
const topics=[];
for(const chapter of chapters){
  const group=document.createElement('div');
  group.className='sub';
  contents.append(link(chapter),group);
  for(const article of chapter.querySelectorAll('article')){
    group.append(link(article));
    topics.push({article,chapter,text:article.textContent.trim().replace(/\s+/g,' ')});
  }
}
function filter(){
  const term=search.value.trim().toLowerCase();
  contents.hidden=!!term;
  results.hidden=!term;
  results.replaceChildren();
  if(!term){get('count').textContent='';return;}
  const words=term.split(/\s+/);
  for(const {article,chapter,text} of topics){
    const body=text.toLowerCase();
    if(!words.every(w=>body.includes(w)||title(chapter).toLowerCase().includes(w)))continue;
    const a=link(article);
    const snippet=document.createElement('small');
    const start=Math.max(title(article).length,body.indexOf(words[0])-26);
    snippet.textContent=title(chapter)+' · '+(start>title(article).length?'…':'')+text.slice(start,start+96).trim()+(text.length>start+96?'…':'');
    a.append(snippet);results.append(a);
  }
  const n=results.childElementCount;
  get('count').textContent=n?n+' result'+(n===1?'':'s'):'No results. Try another term.';
  rail.scrollTop=0;
}
search.oninput=filter;
search.onkeydown=e=>{if(e.key==='Enter')results.firstElementChild?.click();};
document.addEventListener('keydown',e=>{
  if(e.key==='/'&&scope.activeElement!==search&&!e.metaKey&&!e.ctrlKey&&!e.altKey){
    e.preventDefault();drawer(true);search.select();search.focus();
  }else if(e.key==='Escape'){
    if(search.value){search.value='';filter();search.focus();}
    else{drawer(false);search.blur();}
  }
},{signal});
function navigate(initial=false){
  const target=get(location.hash.slice(prefix.length));
  const chapter=target?.closest('main>section')||chapters[0];
  const index=chapters.indexOf(chapter);
  search.value='';filter();drawer(false);
  if(!embedded||location.hash.startsWith('#manual'))document.title=title(chapter)+' · Couch Pups NVR manual';
  for(const [i,node] of chapters.entries()){
    node.classList.toggle('current',i===index);
    contents.children[i*2+1].hidden=i!==index;
  }
  for(const a of contents.querySelectorAll('a')){
    if(a.hash===prefix+chapter.id||a.hash===location.hash)a.setAttribute('aria-current',a.parentElement===contents?'page':'location');
    else a.removeAttribute('aria-current');
  }
  const active=contents.children[index*2];
  if(active.offsetTop<rail.scrollTop||active.offsetTop+active.nextSibling.offsetHeight>rail.scrollTop+rail.clientHeight)
    rail.scrollTop=Math.max(0,active.offsetTop-100);
  pager.replaceChildren();
  if(index)pager.append(link(chapters[index-1],'← '+title(chapters[index-1])));
  if(index+1<chapters.length){
    const next=link(chapters[index+1],title(chapters[index+1])+' →');
    next.rel='next';pager.append(next);
  }
  const anchor=target?.matches('article')?target:chapter;
  if(!initial){
    const heading=anchor.firstElementChild;
    heading.tabIndex=-1;
    heading.focus({preventScroll:true});
  }
  if(anchor===chapter)window.scrollTo(0,0);
  else anchor.scrollIntoView();
}
scope.addEventListener('click',e=>{
  const a=e.target.closest('a');
  if(a&&a.hash===location.hash){e.preventDefault();navigate();}
});
if(embedded){
  for(const a of scope.querySelectorAll('a[href^="#"]')){
    if(!a.hash.startsWith(prefix))a.href=prefix+a.hash.slice(1);
  }
}
window.addEventListener('hashchange',()=>navigate(),{signal});
root.classList.add('enhanced');
navigate(true);
};
if(document.getElementById('chapters'))window.setupManual(document,document.documentElement);
