'use strict'
// Decode a user-selected still, honor orientation, discard EXIF/XMP/IPTC. Keep resolution.
const path=require('node:path')
const {sharp,hash,put}=require('./compose.cjs')
const fs=require('node:fs')
async function normalize(file,expected,out){
  const buf=fs.readFileSync(file)
  if(hash(buf)!==expected)throw Error('Source changed')
  const p=sharp(buf,{limitInputPixels:36e6,failOn:'error'})
  const meta=await p.metadata()
  if(!['png','jpeg','webp'].includes(meta.format)||(meta.pages||1)>1)throw Error('Unsupported image')
  const data=await p.autoOrient().toColourspace('srgb').png().toBuffer()
  if(data.length>50000000)throw Error('Normalized file too large')
  const name=hash(data)+'.png'
  put(path.join(out,name),data)
  console.log(name)
}
normalize(...process.argv.slice(2)).catch(()=>{console.error('Normalization failed');process.exitCode=2})
