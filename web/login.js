'use strict';
// A browser may carry the original monitor fragment through an HTTP redirect.
if(location.href!==location.origin+'/login')history.replaceState(null,'','/login');
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
const login=document.querySelector('#login'),password=document.querySelector('#password');
const setup=!document.querySelector('#firstLogin').hidden;
const confirmation=document.querySelector('#confirmPassword'),code=document.querySelector('#setupCode');
const submit=login.querySelector('[type=submit]');
if(setup){
  document.title='Create admin password · Couch Pups NVR';
  const username=document.querySelector('#username');
  username.value='admin';username.readOnly=true;
  document.querySelector('#userRow').hidden=true;
  document.querySelector('#confirmRow').hidden=document.querySelector('#codeRow').hidden=false;
  document.querySelector('label[for=password]').textContent='New password for admin';
  password.autocomplete='new-password';
  confirmation.required=code.required=true;
  password.maxLength=confirmation.maxLength=256;
  submit.querySelector('span').textContent='Create password and sign in';
  const hint=document.querySelector('#passwordHint');
  function check(){
    const n=Array.from(password.value).length;
    const valid=n>=12&&n<=128&&password.value===password.value.trim();
    const matches=valid&&password.value===confirmation.value;
    hint.textContent=!valid?'Use 12–128 characters with no spaces at either end.':
      matches?'✓ Passwords match':confirmation.value?'Passwords do not match.':'✓ Length met. Confirm your password.';
    hint.classList.toggle('ready',matches);
    submit.disabled=!matches||!code.value.trim();
  }
  login.addEventListener('input',check);
  check();
  code.focus({preventScroll:true});
}
const reveal=document.querySelector('#reveal');
function setVisible(visible){
  password.type=visible?'text':'password';
  if(setup)confirmation.type=password.type;
  reveal.title=visible?'Hide password':'Show password';
  reveal.setAttribute('aria-label',reveal.title);
}
reveal.onclick=()=>setVisible(password.type==='password');
login.onsubmit=async event=>{
  event.preventDefault();
  const error=login.querySelector('.error');
  if(submit.disabled)return;
  submit.disabled=true;submit.querySelector('span').textContent='Signing in…';error.hidden=true;
  try{
    const keyResponse=await fetch('/api/sign-in-key',{cache:'no-store'});
    if(!keyResponse.ok)throw Error();
    const {key}=await keyResponse.json();
    const path=setup?'/api/sign-up':'/api/sign-in';
    const data={username:document.querySelector('#username').value.trim(),password:password.value};
    if(setup)Object.assign(data,{code:code.value,confirm:confirmation.value});
    const local=location.protocol==='https:'||['localhost','127.0.0.1'].includes(location.hostname);
    if(!key&&!local)throw Error();
    const body=key?protectForm(path,data,key):data;
    const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-NVR-Request':'1'},body:JSON.stringify(body)});
    const result=await r.json();
    if(r.ok&&result.ok){
      login.reset();
      try{sessionStorage.setItem('nvr.started','yes');}catch{}
      location.replace('/#all');
      return;
    }
    error.textContent=result.error||'Sign-in failed.';
  }catch{error.textContent='Could not sign in. Check the connection and try again.';}
  error.hidden=false;setVisible(false);
  if(setup){
    submit.querySelector('span').textContent='Create password and sign in';
    code.focus();code.select();
    code.dispatchEvent(new Event('input',{bubbles:true}));
  }else{
    password.value='';password.focus();
    submit.disabled=false;submit.querySelector('span').textContent='Sign in';
  }
};
