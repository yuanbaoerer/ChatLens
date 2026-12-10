import {useEffect,useRef} from 'react'

export function useVisibleInterval(callback:()=>void,delay:number,enabled=true){
  const callbackRef=useRef(callback)
  callbackRef.current=callback

  useEffect(()=>{
    if(!enabled)return
    let timer:number|undefined
    const tick=()=>{
      if(document.visibilityState==='visible')callbackRef.current()
    }
    const start=()=>{
      if(timer===undefined)timer=window.setInterval(tick,delay)
    }
    const stop=()=>{
      if(timer!==undefined){
        window.clearInterval(timer)
        timer=undefined
      }
    }
    const onVisibilityChange=()=>{
      if(document.visibilityState==='visible'){
        tick()
        start()
      }else{
        stop()
      }
    }
    if(document.visibilityState==='visible')start()
    document.addEventListener('visibilitychange',onVisibilityChange)
    return()=>{
      stop()
      document.removeEventListener('visibilitychange',onVisibilityChange)
    }
  },[delay,enabled])
}
