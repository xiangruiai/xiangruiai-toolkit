#!/usr/bin/env node
// Local artwork composition. No network, no key. One versioned sharp runtime per user.
'use strict'
const fs = require('node:fs')
const path = require('node:path')
const crypto = require('node:crypto')
const {parseArgs} = require('node:util')
const {inspect} = require('./edges.cjs')
function loadSharp(){
  const os=require('node:os')
  const skill=path.dirname(fs.realpathSync(__dirname))
  const managed=path.resolve(skill,'../../.runtime/skills',path.basename(skill))
  const fallback=process.platform==='win32'?(process.env.LOCALAPPDATA||path.join(os.homedir(),'AppData/Local')):
      process.platform==='darwin'?path.join(os.homedir(),'Library/Application Support'):
      process.env.XDG_DATA_HOME||path.join(os.homedir(),'.local/share')
  const base=process.env.ECOMMERCE_ARTWORK_HOME || (path.basename(path.dirname(skill))==='skills' && fs.existsSync(managed)
      ?managed:path.join(fallback,'ecommerce-artwork'))
  const lock=crypto.createHash('sha256').update(fs.readFileSync(path.join(skill,'package-lock.json'))).digest('hex').slice(0,16)
  const expected=JSON.parse(fs.readFileSync(path.join(skill,'package.json'))).dependencies.sharp
  for (const root of [path.join(base,'runtime',lock),base,skill]) {
    const lib=path.resolve(root,'node_modules/sharp')
    if(!fs.existsSync(lib)) continue
    const mod=require(lib)
    if(mod.versions.sharp===expected)return mod
  }
  throw Error('Missing sharp. Run scripts/ecommerce.py setup.')
}
const sharp=loadSharp()
const hash = bytes => crypto.createHash('sha256').update(bytes).digest('hex')
const image = buf => sharp(buf, {limitInputPixels: 50_000_000, failOn:'error'})
const rgba = (buf,w,h) => sharp(buf,{raw:{width:w,height:h,channels:4}})
const white = '#ffffff'

function box(pixels, w,h, minAlpha=1) {
  let l=w, r=-1, t=h, b=-1, count=0, translucent=0
  for (let y=0; y<h; y++) for (let x=0; x<w; x++) {
    const a=pixels[(y*w+x)*4+3]
    if (a<minAlpha) continue
    count++
    if (a<232) translucent++
    l=Math.min(l,x); r=Math.max(r,x); t=Math.min(t,y); b=Math.max(b,y)
  }
  if (!count) throw Error('Empty foreground')
  return {left:l,top:t,width:r-l+1,height:b-t+1,count,translucent}
}

function put(file, buf) {
  fs.mkdirSync(path.dirname(file), {recursive:true, mode:0o700})
  if (fs.existsSync(file)) {
    if (hash(fs.readFileSync(file))!==hash(buf)) throw Error('Output already exists. Use a new version: '+file)
    return
  }
  fs.writeFileSync(file,buf,{flag:'wx',mode:0o600})
}

async function render({source, expectedHash, destination, sizes=[1088], coverage=.9, angle=0, proof=false, jpg=false, label=null}) {
  if(label!==null&&(!label||/[\\/:*?"<>|\x00-\x1f]/u.test(label)||/^\.+$/.test(label)))throw Error('Invalid label')
  if (!sizes.length || sizes.length>8 || !sizes.every(s=>Number.isInteger(s)&&s>=256&&s<=4096) ||
      !(coverage>=.5 && coverage<=.98) || !Number.isFinite(angle) || Math.abs(angle)>180)
    throw Error('Check sizes, coverage and angle')
  const original=fs.readFileSync(source)
  if(expectedHash && hash(original)!==expectedHash) throw Error('Input changed during rendering.')
  const input=await image(original).metadata()
  if (!input.hasAlpha || (input.pages||1)!==1 || (input.orientation||1)!==1)
    throw Error('Expected a single correctly oriented transparent cutout. Inspect flattened files separately.')
  const {data:p,info}=await image(original).toColourspace('srgb').ensureAlpha().raw().toBuffer({resolveWithObject:true})
  const initial=box(p, info.width,info.height)
  if (initial.count===info.width*info.height) throw Error('No fully transparent background. Inspect provider output.')
  // Clear invisible pixels as well: an exported PNG must not expose a hidden original.
  for(let j=0;j<p.length;j+=4)if(p[j+3]===0)p.fill(0,j,j+3)
  const flags=[]
  const line_risks=inspect(p,info.width,info.height,initial)
  if(line_risks.length) flags.push('inspect straight weak edge against original')
  if (initial.left===0 || initial.top===0 || initial.left+initial.width===info.width || initial.top+initial.height===info.height)
    flags.push('source touches frame')
  if (initial.translucent/initial.count>.12) flags.push('inspect fine or translucent edges')
  // For small source photos, supersample before the rotation to keep fine yarn / print.
  const sampling = angle ? Math.max(1,Math.min(3,Math.floor(Math.sqrt(8000000/(info.width*info.height))))) : 1
  const rotatedInput = sampling>1 ? await rgba(p,info.width,info.height).resize(info.width*sampling)
    .raw().toBuffer() : p
  const full = angle ? await rgba(rotatedInput,info.width*sampling,info.height*sampling)
       .rotate(angle,{background:'#00000000'}).raw().toBuffer({resolveWithObject:true}) : {data:p,info}
  const {width:w,height:h}=full.info
  const bounds=box(full.data,w,h)
  const core=box(full.data,w,h,128)
  const {left,top,width,height}=bounds
  if (Math.max(width,height)>1.03*Math.max(core.width,core.height)) flags.push('check translucent outliers')
  const report={input_sha256:hash(original),source_dimensions:[info.width,info.height],rotation_deg:angle,
    fill_target:coverage,source_box:initial,rotation_sample_factor:sampling,box_after_rotation:bounds,line_risks,flags,review:'pending',outputs:[]}
  if(label){
    report.master=path.join('原尺寸透明',label+'.png')
    put(path.join(destination,report.master),await rgba(p,info.width,info.height).png().toBuffer())
  }
  // Resize full coverage with guard pixels. Do not discard faint detached components.
  const pad=3
  const crop=await rgba(full.data,w,h).extract({left,top,width,height})
    .extend({top:pad,bottom:pad,left:pad,right:pad,background:'#00000000'}).png().toBuffer()
  for (const size of [...new Set(sizes)]) {
    const scale=size*coverage/Math.max(width,height)
    const rw=Math.round((width+pad*2)*scale),rh=Math.round((height+pad*2)*scale)
    if(rw>size||rh>size||!rw||!rh) throw Error('Insufficient resolution / margins')
    const foreground=await image(crop).resize(rw,rh,{fit:'fill',kernel:'lanczos3'}).png().toBuffer()
    const x=Math.floor((size-rw)/2), y=Math.floor((size-rh)/2)
    const transparent=await image(foreground).extend({
        top:y,bottom:size-rh-y,left:x,right:size-rw-x,background:'#00000000'}).png().toBuffer()
    const alpha=await image(transparent).raw().toBuffer()
    // Flatten only once, after resampling, to keep true RGB 255 in every empty pixel.
    const rgb=await image(transparent).flatten({background:white}).png().toBuffer()
    const check=await image(rgb).raw().toBuffer()
    let bg=0, badWhite=0
    for(let i=0;i<size*size;i++) if(alpha[i*4+3]===0){
      bg++
      if(check[i*3]!==255||check[i*3+1]!==255||check[i*3+2]!==255)badWhite++
    }
    const visible=box(alpha,size,size,128)
    const margins=[visible.left,visible.top,size-visible.left-visible.width,size-visible.top-visible.height]
    if(!bg||badWhite||margins.some(m=>m<=0)) throw Error('Clipped subject or non-white background')
    const files={'white.png':rgb,'transparent.png':transparent}
    if(proof) files['gray.png']=await image(transparent).flatten({background:'#686b70'}).png().toBuffer()
    if(jpg) files['white.jpg']=await image(rgb).jpeg({quality:98,chromaSubsampling:'4:4:4'}).toBuffer()
    const entry={size,scale:scale*sampling,upscaled:scale*sampling>1,background_pixels:bg,nonwhite_background:badWhite,
      margins,visible_fill:Math.max(visible.width,visible.height)/size,files:{}}
    for(const [name,buf] of Object.entries(files)){
      const group=name==='gray.png'?'校样':name==='transparent.png'?'透明':'白底'
      const file=label?path.join(group,label+'-'+size+path.extname(name)):size+'-'+name
      put(path.join(destination,file),buf)
      entry.files[file]=hash(buf)
      if(label&&name==='white.png')entry.white=file
      if(label&&name==='transparent.png')entry.alpha=file
    }
    report.outputs.push(entry)
  }
  put(path.join(destination,label?path.join('校样','检查记录',label+'.json'):'qa.json'),Buffer.from(JSON.stringify(report,null,2)+'\n'))
  return report
}
module.exports={render,box,sharp,put,hash}
if(require.main===module){
  const {values:v,positionals:[source,destination,...extra]}=parseArgs({
    allowPositionals:true,options:{sizes:{type:'string',default:'1088'},coverage:{type:'string',default:'0.9'},
    angle:{type:'string',default:'0'},proof:{type:'boolean'},jpg:{type:'boolean'},help:{type:'boolean'}}})
  if(v.help||!source||!destination||extra.length){
    console.log('node compose.cjs CUTOUT.png OUT_DIR [--sizes 1088,1600] [--coverage 0.9] [--angle=-2] [--proof] [--jpg]')
    process.exit(v.help?0:2)
  }
  render({source,destination,sizes:v.sizes.split(',').map(Number),coverage:Number(v.coverage),
     angle:Number(v.angle),proof:v.proof,jpg:v.jpg}).then(r=>console.log(JSON.stringify(r,null,2)))
    .catch(err=>{console.error(err.message);process.exitCode=1})
}
