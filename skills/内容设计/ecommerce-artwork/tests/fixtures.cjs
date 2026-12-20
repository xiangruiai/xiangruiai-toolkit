'use strict'
// All fixtures are synthetic, written only into the test's temporary directory.
const [dir,skill,count]=process.argv.slice(2)
const fs=require('node:fs')
const {sharp}=require(skill+'/scripts/compose.cjs')
const path=require('node:path')
async function main(){
  const write=(p,file)=>p.png().toFile(path.join(dir,file+'.png'))
  for(const [name,color] of [['a','#d49833'],['b','#205040'],['c','#153443'],['d','#552244'],['white','#ffffff']]){
    await write(sharp({create:{width:128,height:128,channels:3,background:color}}),name)
  }
  for(const n of [2048,2049,4097,6001])await write(sharp({create:{width:n,height:24,channels:3,background:'#fffff0'}}),'px'+n)
  for(const n of [0,1,2,3,4]){
    const buf=Buffer.alloc(128*128)
    buf.fill(n==4?42:255,0,n==4?16:n*128*32)
    await write(sharp(buf,{raw:{width:128,height:128,channels:1}}).toColourspace('b-w'),'mask'+n)
  }
  const svg='<svg width="128" height="128"><rect width="72" height="96" x="25" y="18" fill="#234b46" rx="12" /></svg>'
  await write(sharp(Buffer.from(svg)),'alpha')
  for(const [name,background] of [['photo1','#bcb9b8'],['photo2','#c9a198']]){
    const image=()=>sharp({create:{width:128,height:128,channels:3,background}}).composite([{input:Buffer.from(svg)}])
    await write(image(),name)
    if(name==='photo1')await image().resize(154,128).withMetadata({orientation:6}).jpeg().toFile(path.join(dir,'rotated.jpg'))
  }
  const hole=Buffer.alloc(128*128*4,255)
  hole[3]=0
  await write(sharp(hole,{raw:{width:128,height:128,channels:4}}),'hole')
  if(count){
    const folder=path.join(dir,'simulated')
    fs.mkdirSync(folder)
    for(let i=0;i<Number(count);i+=20){
      const jobs=[]
      for(let j=i;j<Math.min(i+20,Number(count));j++){
        const rgb={r:20+(j%210),g:10+Math.floor(j/210)%210,b:53}
        jobs.push(write(sharp({create:{width:24,height:24,channels:3,background:rgb}}).composite([{input:Buffer.from([0,0,0]),raw:{width:1,height:1,channels:3},left:12,top:12}]),'simulated/item'+(10000+j)))
      }
      await Promise.all(jobs)
    }
  }
}
main().catch(err=>{console.error(err);process.exitCode=1})
