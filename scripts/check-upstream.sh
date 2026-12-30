#!/usr/bin/env bash
set -euo pipefail
docker exec -i npm-npm-1 node - <<'JS'
const http = require('http');
function read(path) {
  return new Promise((resolve,reject)=>{
    const req=http.get({hostname:'my-admin-master-web',port:8080,path,headers:{Host:'productionai.ru'}},res=>{
      let body='';
      res.setEncoding('utf8');
      res.on('data',part=>body+=part);
      res.on('end',()=>resolve([res.statusCode,body]));
      res.on('error',reject);
    });
    req.setTimeout(6000,()=>req.destroy(new Error('timeout')));
    req.on('error',reject);
  });
}
(async()=>{
  const [status,body]=await read('/health');
  const health=JSON.parse(body);
  if(status!==200 || health.service!=='my-admin-public' || health.db!==true) throw Error('public health');
  for(const [path,code,marker] of [['/',200,'id="quick"'],['/master/login',200,'type="password"'],['/master-admin/invites',404,'']]){
    const [actual,html]=await read(path);
    if(actual!==code||!html.includes(marker))throw Error(path);
  }
  console.log('MY_ADMIN_NPM_UPSTREAM_OK');
})().catch(e=>{console.error('UPSTREAM_ERROR',e.message);process.exitCode=1});
JS
