import {type KeyboardEvent,useMemo,useState} from 'react'
import {Search,X} from 'lucide-react'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Input} from '@/components/ui/input'
import {Loader} from '@/components/ui/loader'
import {toast} from '@/components/ui/toast'
import type {ChatlensGroupMember} from '@/types/chatlens'

export function MemberPicker({
  members,
  selected,
  busy=false,
  onChange,
  maxHeightClass='max-h-[168px]',
}:{
  members:ChatlensGroupMember[]
  selected:string[]
  busy?:boolean
  onChange:(next:string[])=>void
  maxHeightClass?:string
}){
  const [query,setQuery]=useState('')
  const selectedSet=useMemo(()=>new Set(selected),[selected])
  const memberById=useMemo(()=>{
    const map:Record<string,ChatlensGroupMember>={}
    for(const item of members)map[item.sender_pseudonym]=item
    return map
  },[members])
  const filtered=useMemo(()=>{
    const needle=query.trim().toLowerCase()
    if(!needle)return members
    return members.filter(item=>(
      item.display_name.toLowerCase().includes(needle)
      ||item.sender_pseudonym.toLowerCase().includes(needle)
    ))
  },[members,query])

  const toggle=(pseudo:string)=>{
    if(selectedSet.has(pseudo)){
      onChange(selected.filter(item=>item!==pseudo))
      return
    }
    if(selected.length>=50){
      toast.error('最多同时聚焦 50 位成员')
      return
    }
    onChange([...selected,pseudo])
  }

  const handleRowKeyDown=(event:KeyboardEvent<HTMLDivElement>,pseudo:string)=>{
    if(event.target!==event.currentTarget)return
    if(event.key==='Enter'||event.key===' '){
      event.preventDefault()
      toggle(pseudo)
    }
  }

  return <div className="rounded-xl border border-border bg-muted/20 p-2.5 space-y-2">
    {selected.length>0&&<div className="flex flex-wrap items-center gap-1.5">
      {selected.map(pseudo=>{
        const label=memberById[pseudo]?.display_name||pseudo
        return <span key={pseudo} className="inline-flex items-center gap-1 rounded-full bg-primary/12 text-foreground px-2 py-0.5 text-[11px]">
          <span className="max-w-[110px] truncate">{label}</span>
          <button
            type="button"
            aria-label={`移除 ${label}`}
            onClick={()=>onChange(selected.filter(item=>item!==pseudo))}
            className="text-muted-foreground hover:text-foreground"
          >
            <X className="size-3"/>
          </button>
        </span>
      })}
      <button
        type="button"
        onClick={()=>onChange([])}
        className="text-[11px] text-primary hover:underline ml-auto"
      >
        清空
      </button>
    </div>}
    <div className="relative flex items-center">
      <Search className="size-3.5 text-muted-foreground absolute left-2.5 pointer-events-none"/>
      <Input
        aria-label="搜索群成员"
        className="h-8 rounded-lg bg-card pl-7 pr-7 text-xs"
        value={query}
        placeholder="搜索群成员昵称…"
        onChange={event=>setQuery(event.target.value)}
      />
      {query&&<button
        type="button"
        aria-label="清空成员搜索"
        onClick={()=>setQuery('')}
        className="absolute right-2 text-muted-foreground hover:text-foreground"
      >
        <X className="size-3.5"/>
      </button>}
    </div>
    <div className={`${maxHeightClass} overflow-y-auto space-y-1 pr-0.5`}>
      {busy&&members.length===0?<div className="flex items-center gap-1.5 py-2 text-xs text-muted-foreground">
        <Loader size={12}/>正在读取成员…
      </div>:filtered.length===0?<p className="py-2 text-center text-xs text-muted-foreground">
        {members.length===0?'当前范围未读取到成员':'无匹配成员'}
      </p>:filtered.map(member=>{
        const checked=selectedSet.has(member.sender_pseudonym)
        return <div
          key={member.sender_pseudonym}
          role="button"
          tabIndex={0}
          aria-pressed={checked}
          onClick={()=>toggle(member.sender_pseudonym)}
          onKeyDown={event=>handleRowKeyDown(event,member.sender_pseudonym)}
          className="flex items-center justify-between gap-2 rounded-lg px-1.5 py-1 text-xs cursor-pointer hover:bg-accent/70 focus-visible:outline-2 focus-visible:outline-primary transition-colors"
        >
          <div className="flex items-center gap-2 min-w-0">
            <SelectionCheckbox
              checked={checked}
              label={member.display_name}
              onCheckedChange={()=>toggle(member.sender_pseudonym)}
            />
            <span className="truncate text-foreground">{member.display_name}</span>
          </div>
          <span className="text-[11px] text-muted-foreground shrink-0 tabular-nums">{member.message_count} 条</span>
        </div>
      })}
    </div>
  </div>
}
