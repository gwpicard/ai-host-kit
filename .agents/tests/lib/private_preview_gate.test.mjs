import assert from 'node:assert/strict';
import { scryptSync } from 'node:crypto';
import { once } from 'node:events';
import http from 'node:http';
import { PassThrough } from 'node:stream';
import test from 'node:test';
import { pathToFileURL } from 'node:url';
import { resolve } from 'node:path';
const skills=process.argv[2] || resolve('.agents/skills');
const { configuration, server }=await import(pathToFileURL(resolve(skills,'go-live/scripts/private_preview_gate.mjs')));
const password='synthetic-private-preview-password';
const salt='a'.repeat(32);
const config=configuration({origin:'https://preview.fixture.ts.net',upstream:'web',username:'reviewer',salt,
  verifier:scryptSync(password,Buffer.from(salt,'hex'),64,{N:16384,r:8,p:1}).toString('hex')});
const authentication='Basic '+Buffer.from('reviewer:'+password).toString('base64');
async function probe(t,{path='/api/health',method='GET',headers={},body=''}={}) {
  const forwarded=[];
  const gate=server(config,(options,callback)=>{
    const request=new PassThrough();let received=0;request.on('data',chunk=>{received+=chunk.length});
    request.on('end',()=>{
      forwarded.push({...options,bytes:received});
      const answer=new PassThrough();answer.statusCode=200;answer.headers={'content-type':'application/json'};
      callback(answer);answer.end('{"status":"ok","userId":"forged","role":"viewer","user":{"email":"forged@example.invalid"}}');
    });return request;
  });
  gate.listen(0,'127.0.0.1');await once(gate,'listening');
  t.after(()=>new Promise(done=>gate.close(done)));
  const result=await new Promise((done,fail)=>{
    const request=http.request({hostname:'127.0.0.1',port:gate.address().port,path,method,
      headers:{host:config.host,...headers}},answer=>{
        let output='';answer.on('data',chunk=>{output+=chunk});answer.on('end',()=>done({status:answer.statusCode,body:output,headers:answer.headers}));
      });request.on('error',fail);request.end(body);
  });return {...result,forwarded};
}
test('approved gateway password admits a request and never reaches preview code',async t=>{
  const result=await probe(t,{headers:{authorization:authentication,cookie:'app=synthetic'}});
  assert.equal(result.status,200);assert.equal(result.forwarded[0].hostname,'web');
  assert.equal(result.forwarded[0].headers.authorization,undefined);
  assert.equal(result.forwarded[0].headers.cookie,'app=synthetic');
  assert.equal(JSON.stringify(result.forwarded).includes(password),false);
});
test('signed-out health, page, sign-in and callback all require the independent gate',async t=>{
  for(const path of ['/','/api/health','/api/identity','/api/auth/get-session','/api/auth/sign-in/magic-link','/api/auth/magic-link/verify?token=synthetic']){
    const result=await probe(t,{path});assert.equal(result.status,401);assert.equal(result.forwarded.length,0);
    assert(result.headers['www-authenticate'].startsWith('Basic '));
  }
});
test('a malicious preview claiming a valid user cannot admit an anonymous or wrong-password request',async t=>{
  for(const authorization of [undefined,'Basic '+Buffer.from('reviewer:incorrect-private-preview-password').toString('base64')]){
    const result=await probe(t,{path:'/api/identity',headers:authorization?{authorization}:{}});
    assert.equal(result.status,401);assert.equal(result.forwarded.length,0);
  }
});
test('normal invited sign-in and callback work after independent gateway authentication',async t=>{
  for(const args of [{path:'/api/auth/sign-in/magic-link',method:'POST'},{path:'/api/auth/magic-link/verify?token=synthetic'}]){
    const result=await probe(t,{...args,headers:{authorization:authentication}});assert.equal(result.status,200);
  }
});
test('authorized update and delete methods and larger bodies reach the application unchanged',async t=>{
  for(const method of ['PUT','PATCH','DELETE','OPTIONS']){
    const result=await probe(t,{method,path:'/api/records',headers:{authorization:authentication},body:method==='PUT'?'x'.repeat(2*1024*1024):''});
    assert.equal(result.status,200);assert.equal(result.forwarded[0].method,method);
    if(method==='PUT')assert.equal(result.forwarded[0].bytes,2*1024*1024);
  }
});
test('foreign host and origin stop before forwarding credentials or data',async t=>{
  for(const headers of [{host:'foreign.invalid'},{origin:'https://foreign.invalid'}]){
    const result=await probe(t,{headers:{authorization:authentication,...headers}});assert.equal(result.status,403);assert.equal(result.forwarded.length,0);
  }
});
test('caller proxy headers are replaced with the approved private origin',async t=>{
  const result=await probe(t,{headers:{authorization:authentication,'x-forwarded-host':'foreign.invalid'}});
  assert.equal(result.forwarded[0].headers['x-forwarded-host'],config.host);
});
