import {useCallback,useEffect,useState} from 'react'
import {call} from './native'
import './startup.css'

const fonts=Promise.allSettled(Array.from(document.fonts,face=>face.load()))
const nextFrame=()=>new Promise<void>(resolve=>requestAnimationFrame(()=>resolve()))
const reduced=matchMedia('(prefers-reduced-motion: reduce)')
const splash=document.getElementById('startup')!
const app=document.getElementById('root')!
const timeoutMs=8000
const timeline:Animation[]=[]

// Prepare the exact native artwork alongside the local fonts, before loading sessions.
async function prepareCards(){
  if(reduced.matches)return false
  const data=await call('window_startup')
  if(!splash.isConnected||data?.cards?.length!==3)return false
  const images=Array.from(splash.querySelectorAll('img'))
  for(let i=0;i<3;i++){
    const image=images[i]
    image.src=data.cards[i]
    image.style.setProperty('--x',data.offsets[i][0]+'px')
    image.style.setProperty('--y',data.offsets[i][1]+'px')
  }
  await Promise.all(images.map(img=>img.decode()))
  if(!splash.isConnected||reduced.matches)return false
  splash.hidden=false
  document.body.classList.add('opening')
  app.inert=true
  return true
}
function clearSplash(){
  for(const animation of timeline.splice(0))animation.cancel()
  document.body.classList.remove('opening')
  splash.remove()
  splash.replaceChildren()
  app.inert=false
}
const watchdog=window.setTimeout(clearSplash,timeoutMs)
const cards=prepareCards().catch(()=>false)

// Expand the live workspace from the native card. Its layout never leaves the viewport.
function prepareOverview(){
  const panel=app.querySelector('[data-home-panel]')
  const avatar=app.querySelector('[data-home-avatar]')
  const nav=app.querySelector('[data-home-nav]')
  const header=panel?.firstElementChild,body=panel?.querySelector('.overview-scroll')
  if(!panel||!avatar||!nav||!header||!body)return
  const [left,right,center,brand,track]=Array.from(splash.children)
  const box=panel.getBoundingClientRect(),target=avatar.getBoundingClientRect()
  const cx=innerWidth/2,cy=innerHeight/2
  const card=`inset(${cy-102-box.top}px ${box.right-cx-156}px ${box.bottom-cy-102}px ${cx-156-box.left}px round 28px)`
  const icon=brand.getBoundingClientRect()
  const size=target.width/icon.width
  const dx=target.x+target.width/2-cx,dy=target.y+target.height/2-icon.y-icon.height/2
  const glide='cubic-bezier(.32,0,.14,1)'
  const spring='cubic-bezier(.2,.8,.3,1.15)'
  // Keep every layer on the same clock, including the holds before and after its motion.
  // The host still covers the WebView while it rasterizes the real UI and the first pose.
  const total=830
  const pending=Number(document.timeline.currentTime)+timeoutMs
  function play(node:Element,frames:Keyframe[],delay:number,duration:number,easing='linear'){
    const keys=frames.map((frame,i)=>({...frame,easing:frame.easing??easing,
      offset:(delay+duration*(frame.offset??i/(frames.length-1)))/total}))
    if(delay)keys.unshift({...keys[0],offset:0})
    if(delay+duration<total)keys.push({...keys[keys.length-1],offset:1})
    const animation=node.animate(keys,{duration:total,fill:'both'})
    animation.startTime=pending
    timeline.push(animation)
  }
  for(const [i,sheet] of [left,right].entries()){
    const side=i?1:-1
    play(sheet,[
      {transform:getComputedStyle(sheet).transform,opacity:1,easing:spring},
      {transform:`translate(${side*130}px,-26px) rotate(${side*5}deg)`,opacity:1,offset:.51,easing:glide},
      {transform:`translate(${side*48}px,0) rotate(${-side*10}deg)`,opacity:0}
    ],0,460)
  }
  play(track,[{opacity:1},{opacity:0}],0,160)
  play(center,[{opacity:1},{opacity:0}],180,95)
  play(panel,[{clipPath:card},{clipPath:'inset(0px round 12px)'}],230,385,glide)

  // Lead with the horizontal motion so the mark arcs into the live account avatar.
  play(brand,[{transform:'none'},{transform:`translateX(${dx}px) scale(${size})`}],275,440,glide)
  play(brand,[{translate:'0px 0px'},{translate:`0px ${dy}px`}],275,440,'cubic-bezier(.42,0,.2,1.04)')
  play(brand,[{opacity:1},{opacity:0}],695,90)
  play(avatar,[{opacity:0},{opacity:1}],680,90)
  // Keep the scroll layer composited through the last frame, even at zero offset.
  const rise=[{opacity:.004,transform:'translate3d(0,12px,0)'},{opacity:1,transform:'translate3d(0,0,0)'}]
  play(nav,rise,390,380,spring)
  // Moving the native drag region forces a redraw during the reveal.
  play(header,[{opacity:.004},{opacity:1}],510,295,spring)
  play(body,rise,545,285,spring)
}

async function openOverview(){
  const now=document.timeline.currentTime
  if(!timeline.length||now==null||reduced.matches||document.visibilityState!=='visible')return
  for(const a of timeline)a.startTime=now
  const finish=()=>timeline.forEach(a=>a.finish())
  document.addEventListener('click',finish,{once:true})
  document.addEventListener('visibilitychange',finish,{once:true})
  window.addEventListener('resize',finish,{once:true})
  try{
    await timeline[0].finished
  }finally{
    window.removeEventListener('resize',finish)
    document.removeEventListener('visibilitychange',finish)
    document.removeEventListener('click',finish)
  }
}

export function useStartupScreen(){
  const [phase,setPhase]=useState<'loading'|'painting'|'visible'|'failed'>('loading')
  const overviewLoaded=useCallback((ok=true)=>setPhase(ok?'painting':'failed'),[])
  useEffect(()=>{
    if(phase==='failed'){
      // Keep the retry button accessible without starting onboarding or background polling.
      window.clearTimeout(watchdog)
      clearSplash()
      void call('window_ready').catch(()=>{})
      return
    }
    if(phase!=='painting')return
    let cancelled=false,timer=0,observer:PerformanceObserver|undefined
    const paint=new Promise<void>(resolve=>{
      if(!window.PerformanceObserver?.supportedEntryTypes?.includes('paint')||performance.getEntriesByType('paint').length){
        resolve()
        return
      }
      observer=new PerformanceObserver(()=>resolve())
      observer.observe({type:'paint',buffered:true})
    })
    const rendered=Promise.all([fonts,document.fonts.ready,paint,cards]).then(async([,,,prepared])=>{
      if(cancelled)return false
      await nextFrame()
      await nextFrame()
      if(!prepared||!splash.isConnected||cancelled)return
      document.getElementById('dialog-warmup')?.remove()
      prepareOverview()
      await nextFrame()
      await nextFrame()
      return true
    })
    // Minimized WebViews may suspend requestAnimationFrame.
    const timeout=new Promise<false>(resolve=>{timer=window.setTimeout(()=>resolve(false),5000)})
    // Unsupported animation features must never block the native handoff.
    void Promise.race([rendered.catch(()=>false),timeout]).then(async prepared=>{
      if(cancelled)return
      observer?.disconnect()
      try{
        // The native host acknowledges only after painting a completely filled track.
        const ready=await Promise.race([call('window_ready'),timeout])
        if(ready!==false&&prepared&&!cancelled)await openOverview()
      }finally{
        window.clearTimeout(timer)
        window.clearTimeout(watchdog)
        clearSplash()
        if(!cancelled){
          window.__ready=true
          setPhase('visible')
        }
      }
    }).catch(()=>{})
    return()=>{cancelled=true;observer?.disconnect();window.clearTimeout(timer)}
  },[phase])
  return {visible:phase==='visible',overviewLoaded,startupFailed:phase==='failed',retryStartup:()=>setPhase('loading')}
}
