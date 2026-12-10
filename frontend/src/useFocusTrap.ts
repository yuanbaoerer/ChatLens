import {useEffect,useRef} from 'react'

const FOCUSABLE =
  'a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'

export function useFocusTrap<T extends HTMLElement>(active:boolean){
  const ref=useRef<T|null>(null)

  useEffect(()=>{
    if(!active)return
    const root=ref.current
    if(!root)return
    const previous=document.activeElement instanceof HTMLElement?document.activeElement:null
    const focusables=()=>Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE))
    if(!(document.activeElement instanceof HTMLElement)||!root.contains(document.activeElement)){
      const first=focusables()[0]||root
      first.focus()
    }

    const trap=(event:KeyboardEvent)=>{
      if(event.key!=='Tab')return
      const items=focusables()
      if(items.length===0){
        event.preventDefault()
        root.focus()
        return
      }
      const current=document.activeElement instanceof HTMLElement?document.activeElement:null
      const index=current?items.indexOf(current):-1
      if(event.shiftKey){
        if(index<=0){
          event.preventDefault()
          items[items.length-1].focus()
        }
      }else if(index===-1||index===items.length-1){
        event.preventDefault()
        items[0].focus()
      }
    }
    document.addEventListener('keydown',trap,true)
    return()=>{
      document.removeEventListener('keydown',trap,true)
      if(previous?.isConnected)previous.focus()
    }
  },[active])

  return ref
}
