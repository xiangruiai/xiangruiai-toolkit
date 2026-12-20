#!/usr/bin/env node
'use strict'
// The original supplies all RGB, only opacity comes from the explicitly reviewed mask.
const fs=require('node:fs'), path=require('node:path')
const {sharp,hash,put}=require('./compose.cjs')
const {parseArgs}=require('node:util')
async function main(){
  const {values:v,positionals:files}=parseArgs({allowPositionals:true,
    options:{alpha:{type:'boolean'},help:{type:'boolean'}}})
  if(v.help||files.length!==3){
    console.log('node matte.cjs SOURCE MASK NEW.png [--alpha]   white=keep, black=remove, gray=partial')
    process.exit(v.help?0:2)
  }
  const [source,mask,out]=files
  if(path.extname(out).toLowerCase()!=='.png'||fs.existsSync(out))throw Error('Use a new PNG path')
  const src=fs.readFileSync(source),msk=fs.readFileSync(mask)
  const pic=sharp(src,{limitInputPixels:36e6}),map=sharp(msk,{limitInputPixels:36e6})
  const a=await pic.metadata(),b=await map.metadata()
  if(a.width!==b.width||a.height!==b.height||[a,b].some(m=>(m.pages||1)!==1||(m.orientation||1)!==1||
    !['png','jpeg','webp'].includes(m.format)))
    throw Error('Check dimensions, format, orientation and registration. No automatic alignment.')
  if(v.alpha?!b.hasAlpha:b.channels!==1)
    throw Error('Use a single grayscale mask, or --alpha for an aligned RGBA cutout.')
  const rgb=await pic.toColourspace('srgb').ensureAlpha().raw().toBuffer()
  const alpha=await (v.alpha?map.extractChannel('alpha'):map.greyscale()).raw().toBuffer()
  if(alpha.length!==a.width*a.height||rgb.length!==alpha.length*4) throw Error('Unexpected channels')
  let kept=0,empty=0
  for(let i=0;i<alpha.length;i++){
    const k=i*4
    const opacity=Math.min(rgb[k+3],alpha[i])
    rgb[k+3]=opacity
    if(!opacity){
      rgb[k]=rgb[k+1]=rgb[k+2]=0
      empty++
    }else kept++
  }
  if(!kept||!empty)throw Error('Mask has no subject or no clear background.')
  const result=await sharp(rgb,{raw:{width:a.width,height:a.height,channels:4}}).png().toBuffer()
  put(out,result)
  console.log(JSON.stringify({source:hash(src),mask:hash(msk),output:hash(result),kept,empty,review:'pending'}))
}
main().catch(err=>{console.error(err.message);process.exitCode=1})
