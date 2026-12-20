'use strict'
// Flag a long straight, weakly attached silhouette (e.g. a sofa edge passing through fringe).
// Detection only. A legitimate edge can also be straight, and this is not an acceptance test.
function inspect(pixels, width, height, bounds) {
  const hits=[]
  const left=bounds.left, right=left+bounds.width-1, top=bounds.top, bottom=top+bounds.height-1
  for(const side of ['bottom','top','left','right']){
    const vertical=side==='left'||side==='right'
    const first=vertical?top:left, last=vertical?bottom:right
    const low=vertical?left:top, high=vertical?right:bottom
    const direction=side==='bottom'||side==='right'?-1:1
    const start=direction<0?high:low
    const span=last-first+1
    const length=Math.max(32,Math.floor(span*.18))
    const tolerance=Math.max(1.55,length*.008)
    if(length>span) continue
    const near=new Int32Array(span).fill(-1), thin=new Uint8Array(span)
    for(let p=first;p<=last;p++){
      let idx=(vertical?p*width+start:start*width+p)*4+3
      const stride=(vertical?4:4*width)*direction
      for(let q=start;q<=high&&q>=low;q+=direction,idx+=stride){
        const a=pixels[idx]
        if(a<24) continue
        near[p-first]=q
        let opaque=false
        for(let n=0;n<Math.max(5,Math.round(.008*(high-low+1)));n++){
          const s=q+n*direction
          if(s<low||s>high) break
          if(pixels[idx+n*stride]>=174){opaque=true;break}
        }
        thin[p-first]=opaque?0:1
        break
      }
    }
    let best=null
    for(let i=0;i<=span-length;i+=Math.max(1,Math.floor(length/16))){
      let sy=0,sxy=0,weak=0,valid=true
      const center=(length-1)/2
      for(let j=0;j<length;j++){
        if(near[i+j]<0){valid=false;break}
        sy+=near[i+j]
        sxy+=near[i+j]*(j-center)
        weak+=thin[i+j]
      }
      if(!valid||weak<length*.22) continue
      const slope=12*sxy/(length*(length*length-1))
      if(Math.abs(slope)>1.25)continue
      const y=sy/length-center*slope
      let fit=0
      for(let j=0;j<length;j++) if(Math.abs(near[i+j]-y-slope*j)<=tolerance) fit++
      if(fit/length<.93||best&&best.weak_pixels>=weak)continue
      const xy=j=>vertical?[Math.round(y+slope*j),first+i+j]:[first+i+j,Math.round(y+slope*j)]
      best={side,from:xy(0),to:xy(length-1),weak_pixels:weak,span:length}
    }
    if(best) hits.push(best)
  }
  return hits
}
module.exports={inspect}
