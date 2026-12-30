// Run before publishing: node _tools/city-build.cjs path/to/zp.json
const fs=require('node:fs'), path=require('node:path'),render=require('../city-board.js');
const data=JSON.parse(fs.readFileSync(process.argv[2],'utf8').trim());
const now=Math.floor(Date.now()/1000);
if(!Array.isArray(data.jobs)||!Number.isInteger(data.updated)||now-data.updated>36*3600||data.updated>now+3600)throw Error('Use a fresh zp.json');
const dir=path.resolve(__dirname,'../rabota');
const files=[];
for(const file of fs.readdirSync(dir,{recursive:true})){
  if(!file.endsWith('index.html')) continue;
  const full=path.join(dir,file), page=fs.readFileSync(full,'utf8');
  const section=page.match(/<section [^>]*data-city-board[^>]*>/);
  if(!section)continue;
  const config=Object.fromEntries([...section[0].matchAll(/data-(\w+)="([^"]*)"/g)].map(m=>[m[1],m[2]]));
  if(!/^site_geo_\w+$/.test(config.source)||!config.town)throw Error(file);
  const board=render(config,data,now);
  const updated=page.replace(/data-snapshot="\d+"/,'data-snapshot="'+data.updated+'"')
    .replace(/<!--offers-->[\s\S]*?<!--endoffers-->/,()=>'<!--offers-->\n'+board+'\n<!--endoffers-->')
    .replace(/(<i data-salary="(\w+):(\w+)">)[^<]*<\/i>/g,(_,tag,role,exp)=>{
      const rate=data.profs?.[role]?.[exp];
      const value=rate?.sum+' '+rate?.unit;
      return tag+(/^[\d –]+ ₽ (за смену|в час)$/.test(value)?value:'Сравни условия в боте')+'</i>';
    });
  if(!updated.includes(board)||/недостаточно данных|пока нет актуальных/i.test(updated))throw Error(file);
  files.push([full,updated]);
}
for(const [file,html] of files) fs.writeFileSync(file,html);
console.log('Built',files.length);
