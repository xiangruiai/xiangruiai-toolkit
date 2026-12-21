'use strict'
// Called only by artwork.py render. Never turn an opaque provider image or a mask into a sale image.
const fs=require('node:fs'), path=require('node:path')
const {sharp,hash,put,render}=require('./compose.cjs')
const csv=v=>{
  let s=String(v??'').replace(/[\r\n]+/g,' ')
  if(/^[\s]*[+=@-]/.test(s)) s="'"+s
  return '"'+s.replaceAll('"','""')+'"'
}
const lines=table=>Buffer.from('\ufeff'+table.map(row=>row.map(csv).join(',')).join('\r\n')+'\r\n')
const sections={
  'source touches frame':'原图贴边，检查截断及背景残留',
  'inspect straight weak edge against original':'直线残边风险，对照原图',
  'inspect fine or translucent edges':'细丝或半透明区域，请看深浅两种背景',
  'check translucent outliers':'远处疑有半透明杂点'
}
async function sheet(items,out,n){
  const layers=[]
  const w=320,h=356,cols=Math.min(5,items.length),rows=Math.ceil(items.length/cols)
  for(const [i,item] of items.entries()){
    const left=i%cols*w,top=Math.floor(i/cols)*h
    const data=await sharp(item.thumb).resize(316,316).jpeg({quality:90}).toBuffer()
    const label=String(item.number).padStart(4,'0')+(item.risks.length?'    *':'')
    const svg='<svg xmlns="http://www.w3.org/2000/svg" width="316" height="36"><rect width="100%" height="100%" fill="'+
      (item.risks.length?'#fae6cc':'#edf0ed')+'"/><text x="158" y="27" font-size="23" font-family="sans-serif" text-anchor="middle" fill="#172327">'+label+'</text></svg>'
    layers.push({input:data,left,top},{input:Buffer.from(svg),left,top:top+316})
  }
  const data=await sharp({create:{width:cols*w,height:rows*h,channels:3,background:'#d2d6d3'}})
     .composite(layers).jpeg({quality:92,chromaSubsampling:'4:4:4'}).toBuffer()
  put(path.join(out,'preview-'+String(n).padStart(3,'0')+'.jpg'),data)
}
async function main(args){
  const sizes=args.sizes.split(',').map(Number)
  if(!sizes.length||sizes.length>8||!sizes.every(n=>Number.isInteger(n)&&n>=256&&n<=4096)) throw Error('Invalid sizes')
  const out=args.destination
  const friendly=!!args.friendly
  const config={plan:args.plan,sizes,proof:args.proof,jpg:args.jpg,contact:args.contact}
  if(friendly)config.angle=args.angle||0
  put(path.join(out,friendly?'校样/plan.json':'plan.json'),Buffer.from(JSON.stringify(config,null,2)+'\n'))
  const index=new Map()
  let count=0, skipped=0, flagged=0, page=1, previews=[]
  for(const [key,item] of Object.entries(args.jobs)){
    if(!/^[a-f0-9]{64}$/.test(key)) throw Error('Invalid job identifier.')
    const number=++count, dest=friendly?out:path.join(out,key), risks=[...(item.risks||[])]
    let thumb=null,reason='',master='',alpha='',upscaled=false
    if(!item.source)reason=item.reason||(item.state==='saved'?'单独查看该接口结果':'等待处理或核账')
    else {
      const data=fs.readFileSync(item.source)
      if(hash(data)!==item.sha256) throw Error('Input changed during rendering.')
      try{
        const r=await render({source:item.source,expectedHash:item.sha256,destination:dest,
                              sizes,proof:args.proof,jpg:args.jpg,label:friendly?item.label:null,angle:item.angle??args.angle??0})
        risks.push(...r.flags.map(s=>sections[s]||s))
        if(r.outputs.some(o=>Math.abs(o.visible_fill-.9)>.025))risks.push('检查主体占比')
        thumb=path.join(dest,friendly?r.outputs[0].white:sizes[0]+'-white.png')
        if(friendly){
          master=r.master
          alpha=r.outputs[0].alpha
          upscaled=r.outputs.some(o=>o.upscaled)
        }
      }catch(err){
        if(err.code||/Output already exists|Input changed|Invalid label/.test(err.message))throw err
        reason='未合成，请检查透明度、分辨率和原图边界'
      }
    }
    if(!thumb) skipped++
    if(risks.length)flagged++
    const record={number,thumb,risks,reason,master,alpha,upscaled}
    index.set(key,record)
    if(args.contact&&thumb){
      previews.push(record)
      if(previews.length===25){await sheet(previews,out,page++);previews=[]}
    }
  }
  if(previews.length)await sheet(previews,out,page)
  const rows=[['序号','SKU','图位','原图','操作','缓存状态','首张白底文件','处理状态','复核提示','任务指纹']]
  if(friendly)rows[0].push('首张透明图','原尺寸透明稿','含放大规格')
  for(const row of args.rows){
    const r=index.get(row.key), j=args.jobs[row.key]
    rows.push([r.number,row.sku,row.slot,row.source,j.route,j.state,
      r.thumb?path.relative(out,r.thumb):'',r.reason||'待目检',r.risks.join('，'),row.key])
    if(friendly)rows[rows.length-1].push(r.alpha,r.master,r.upscaled?'是':'否')
  }
  for(const exc of args.excluded||[])rows.push(['','','',exc.name,'','','','未处理',exc.reason,'','','',''])
  put(path.join(out,friendly?'处理清单.csv':'review.csv'),lines(rows))
  const issues=rows.slice(1).filter(r=>r[7]!=='待目检'||r[8])
  put(path.join(out,friendly?'待复核.csv':'exceptions.csv'),lines([rows[0],...issues]))
  const extras={}
  if(friendly){
    const first=[...index.values()].find(i=>i.thumb)
    extras.directory=out
    extras.first=first?{white:first.thumb,alpha:path.join(out,first.alpha),master:path.join(out,first.master)}:null
    extras.upscaled=[...index.values()].filter(i=>i.upscaled).length
    extras.excluded=(args.excluded||[]).length
    extras.review_file=path.join(out,'待复核.csv')
    extras.list=path.join(out,'处理清单.csv')
    if(page>1||previews.length)extras.preview=path.join(out,'preview-001.jpg')
  }
  console.log(JSON.stringify({...extras,rows:args.rows.length,unique:count,framed:count-skipped,skipped,
    flagged,unsettled_plan:args.unsettled,review:'pending',network:false},null,2))
  if(skipped||args.unsettled)process.exitCode=1
}
main(JSON.parse(fs.readFileSync(0,'utf8'))).catch(e=>{console.error(e.message);process.exitCode=2})
