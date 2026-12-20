'use strict'
// Local alpha corrections with measured coordinates. Never run a recipe on another image.
const {sharp,hash,box,put}=require('./compose.cjs')
const {inspect}=require('./edges.cjs')
const fs=require('node:fs'),path=require('node:path')
const [photo,cutout,recipe,output]=process.argv.slice(2)
async function main(){
  if(!photo||!cutout||!!recipe!==!!output)throw Error('node retouch.cjs PHOTO ALIGNED.png [edits.json NEW.png]')
  const source=fs.readFileSync(photo), bytes=fs.readFileSync(cutout)
  const opts={limitInputPixels:36000000,failOn:'error'}
  const raw=sharp(source,opts), mask=sharp(bytes,opts)
  const a=await raw.metadata(),b=await mask.metadata()
  if(a.width!==b.width||a.height!==b.height||!b.hasAlpha||b.format!=='png'||
     (a.pages||1)!==1||(b.pages||1)!==1||(a.orientation||1)!==1||(b.orientation||1)!==1||
     !['png','jpeg','webp'].includes(a.format))throw Error('Use a registered still and its same-size alpha PNG.')
  const p=await mask.toColourspace('srgb').ensureAlpha().raw().toBuffer()
  const w=a.width,h=a.height
  const report={photo:hash(source),cutout:hash(bytes),width:w,height:h,risks:inspect(p,w,h,box(p,w,h))}
  if(!recipe){console.log(JSON.stringify(report));return}
  if(path.extname(output).toLowerCase()!=='.png'||fs.existsSync(output))throw Error('Choose a new PNG.')
  if(fs.statSync(recipe).size>1048576)throw Error('Recipe too large.')
  const edits=JSON.parse(fs.readFileSync(recipe,'utf8'))
  if(edits.photo!==report.photo||edits.cutout!==report.cutout)throw Error('Photo or cutout changed.')
  if(!Array.isArray(edits.strokes)||edits.strokes.length<1||edits.strokes.length>256)
    throw Error('Expected 1 to 256 reviewed strokes.')
  const orig=await raw.toColourspace('srgb').ensureAlpha().raw().toBuffer()
  const changed=Buffer.alloc(w*h)
  for(const op of edits.strokes){
    if(!['remove','restore'].includes(op.mode)||!Array.isArray(op.points)||
       op.points.length<(op.width===undefined?3:2)||op.points.length>1024)throw Error('Invalid stroke.')
    for(const pair of op.points){
      if(!Array.isArray(pair)||pair.length!==2||!pair.every(Number.isFinite)||
         pair[0]<0||pair[1]<0||pair[0]>w||pair[1]>h)throw Error('Point outside original image.')
    }
    if(op.width!==undefined&&(!Number.isFinite(op.width)||op.width<=0||op.width>Math.max(w,h)))throw Error('Invalid brush size.')
    if(op.opacity!==undefined&&(!Number.isFinite(op.opacity)||op.opacity<=0||op.opacity>1))throw Error('Invalid opacity.')
    const xy=op.points.map(pair=>pair.join(',')).join(' ')
    const pad=Math.ceil((op.width||0)/2+2)
    const left=Math.max(0,Math.floor(Math.min(...op.points.map(p=>p[0])))-pad)
    const top=Math.max(0,Math.floor(Math.min(...op.points.map(p=>p[1])))-pad)
    const width=Math.min(w,Math.ceil(Math.max(...op.points.map(p=>p[0])))+pad)-left
    const height=Math.min(h,Math.ceil(Math.max(...op.points.map(p=>p[1])))+pad)-top
    const shape=op.width===undefined?'<polygon fill="white" points="'+xy+'"/>':
      '<polyline stroke="white" fill="none" stroke-width="'+op.width+'" stroke-linecap="round" stroke-linejoin="round" points="'+xy+'"/>'
    const svg='<svg xmlns="http://www.w3.org/2000/svg" width="'+width+'" height="'+height+
      '" viewBox="'+[left,top,width,height].join(' ')+'">'+shape+'</svg>'
    const alpha=await sharp(Buffer.from(svg),opts).extractChannel('alpha').raw().toBuffer()
    for(let y=0;y<height;y++)for(let x=0;x<width;x++){
      const mix=alpha[y*width+x]/255*(op.opacity??1)
      if(!mix)continue
      const idx=(top+y)*w+left+x, j=idx*4
      const next=Math.round(p[j+3]*(1-mix)+(op.mode==='restore'?orig[j+3]:0)*mix)
      if(next===p[j+3])continue
      changed[idx]=1
      if(next>p[j+3])orig.copy(p,j,j,j+3)
      p[j+3]=next
    }
  }
  let modified=0
  for(let i=0;i<changed.length;i++){
    modified+=changed[i]
    if(!p[4*i+3])p.fill(0,4*i,4*i+3)
  }
  const bounds=box(p,w,h,1)
  if(!modified||bounds.count===w*h)throw Error('No changes or no clear background.')
  const buf=await sharp(p,{raw:{width:w,height:h,channels:4}}).png().toBuffer()
  put(output,buf)
  console.log(JSON.stringify({...report,modified,output:hash(buf),after:inspect(p,w,h,bounds),review:'pending'}))
}
main().catch(e=>{console.error(e.message);process.exitCode=2})
