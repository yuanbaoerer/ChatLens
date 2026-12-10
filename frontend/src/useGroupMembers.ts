import {useEffect,useState} from 'react'
import type {ChatlensGroupMember} from '@/types/chatlens'

type MemberCall = (
  action: 'chatlens_group_members',
  payload: {group_id:string;start:string;end:string},
) => Promise<{members?:ChatlensGroupMember[]}>

export function useGroupMembers({
  libraryRoot,
  accountKey,
  demo,
  group,
  startIso,
  endIso,
  call,
  debounceMs=120,
}:{
  libraryRoot?:string
  accountKey?:string
  demo:boolean
  group:string
  startIso?:string
  endIso?:string
  call:MemberCall
  debounceMs?:number
}){
  const [members,setMembers]=useState<ChatlensGroupMember[]>([])
  const [busy,setBusy]=useState(false)

  useEffect(()=>{
    if(!libraryRoot||demo||!group||!startIso||!endIso){
      setMembers([])
      setBusy(false)
      return
    }
    let cancelled=false
    // Clear the previous group/range immediately; the debounce must not leave
    // stale members selectable while the new request is in flight.
    setMembers([])
    setBusy(true)
    const timer=window.setTimeout(()=>{
      void call('chatlens_group_members',{group_id:group,start:startIso,end:endIso})
        .then(data=>{if(!cancelled)setMembers(data.members||[])})
        .catch(()=>{if(!cancelled)setMembers([])})
        .finally(()=>{if(!cancelled)setBusy(false)})
    },debounceMs)
    return()=>{
      cancelled=true
      window.clearTimeout(timer)
    }
  },[libraryRoot,accountKey,demo,group,startIso,endIso,call,debounceMs])

  return {members,busy}
}
