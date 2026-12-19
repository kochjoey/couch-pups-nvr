'use strict';
function protectForm(path,body,key){
  if(!window.nacl?.box)throw new Error('Form protection unavailable. Reload this page.');
  const message=new TextEncoder().encode(JSON.stringify({path,body}));
  const server=Uint8Array.from(atob(key),c=>c.charCodeAt(0));
  const pair=nacl.box.keyPair(),nonce=nacl.randomBytes(nacl.box.nonceLength);
  const encode=bytes=>btoa(String.fromCharCode(...bytes));
  const box=nacl.box(message,nonce,server,pair.secretKey);
  return {key,client:encode(pair.publicKey),nonce:encode(nonce),box:encode(box)};
}
