'use strict'
// Local image metadata inspector. Decode actual image bytes. No paths, URLs or keys.
const {sharp}=require('./compose.cjs')
const fs=require('node:fs')
sharp.cache(false)
function read(length){
  const buf=Buffer.allocUnsafe(length)
  let n=0
  while(n<length){
    const got=fs.readSync(0,buf,n,length-n,null)
    if(!got) return null
    n+=got
  }
  return buf
}
function extraChunks(data,format){
  // Unknown PNG and WebP chunks, JPEG trailers and non-image comments require a clean copy.
  if(format==='jpeg')return data[data.length-2]!==0xff||data[data.length-1]!==0xd9
  if(format==='png'){
    const safe=new Set(['IHDR','IDAT','PLTE','IEND','tRNS','pHYs','gAMA','cHRM','sRGB','sBIT','bKGD'])
    let pos=8
    while(pos+12<=data.length){
      const kind=data.toString('latin1',pos+4,pos+8)
      if(!safe.has(kind))return true
      pos+=data.readUInt32BE(pos)+12
      if(kind==='IEND')return pos!==data.length
    }
    return true
  }
  const safe=new Set(['VP8X','VP8L','VP8 ','ALPH'])
  let pos=12
  while(pos+8<=data.length){
    if(!safe.has(data.toString('latin1',pos,pos+4)))return true
    const n=data.readUInt32LE(pos)
    pos+=8+n+(n%2)
  }
  return pos!==data.length
}
async function inspect(data,output){
  const valid=data[0]===255&&data[1]===216||
     data.subarray(0,8).toString('hex')==='89504e470d0a1a0a'||
     data.toString('latin1',0,4)==='RIFF'&&data.toString('latin1',8,12)==='WEBP'
  if(!valid)return {error:'Invalid or unsupported image.'}
  const limitInputPixels=output?50000000:36000000
  const image=sharp(data,{limitInputPixels,failOn:'error'})
  const m=await image.metadata()
  if(!['png','jpeg','webp'].includes(m.format)||(m.pages||1)!==1||!m.width||!m.height||
     m.width*m.height>limitInputPixels)return {error:'Use a single still image within size limits.'}
  if(!output&&(m.orientation||1)!==1)return {error:'Normalize EXIF orientation on a copy before quoting.'}
  const mode=m.space==='cmyk'?'CMYK':m.channels===1?'L':m.channels===2?'LA':m.hasAlpha?'RGBA':'RGB'
  const pixels=await image.toColourspace('srgb').ensureAlpha().raw().toBuffer()
  let uniform=true,low=255,high=0,clearPixels=0,black=0,white=0,borderWhite=true,clearBorder=0
  for(let i=0;i<pixels.length;i+=4){
    const a=pixels[i+3]
    if(uniform&&(a!==pixels[3]||pixels[i]!==pixels[0]||pixels[i+1]!==pixels[1]||pixels[i+2]!==pixels[2]))uniform=false
    if(!a)clearPixels++
    if(a<low)low=a
    if(a>high)high=a
    if(mode==='L'){
      if(!pixels[i])black++
      if(pixels[i]===255)white++
    }
  }
  const w=m.width,h=m.height
  for(let i=0;i<=64;i++){
    const x=Math.floor(i*(w-1)/64),y=Math.floor(i*(h-1)/64)
    for(const p of [x,(h-1)*w+x,y*w,y*w+w-1]){
      if(Math.min(pixels[4*p],pixels[4*p+1],pixels[4*p+2])<250)borderWhite=false
      if(!pixels[4*p+3])clearBorder++
    }
  }
  return {ext:m.format==='jpeg'?'jpg':m.format,width:w,height:h,mode,
    uniform,low,high,black,white,clearPixels,borderWhite,clearBorder,hasExif:!!m.exif,orientation:m.orientation||1,privateMeta:!!(m.exif||m.xmp||m.iptc||m.comments?.length||extraChunks(data,m.format))}
}
async function loop(){
  for(;;){
    const header=read(5)
    if(!header)return
    const n=header.readUInt32BE()
    if(!n||n>64*1024*1024)return
    const buf=read(n)
    if(!buf)return
    let result
    try{result=await inspect(buf,!!header[4])}
    catch{result={error:'Invalid, oversized or unsupported image.'}}
    fs.writeSync(1,JSON.stringify(result)+'\n')
  }
}
loop().catch(()=>{process.exitCode=1})
