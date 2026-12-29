import {useEffect, useRef, useState} from 'react'
import {SegmentedControl} from '@/components/ui/segmented-control'
import {BookOpen, Calendar, ChevronDown, Search, User, Users, X} from 'lucide-react'
import {PillDropdown} from '@/components/ui/pill-dropdown'
import {Button} from '@/components/ui/button'
import {Dialog, DialogContent, DialogTitle, DialogDescription} from '@/components/ui/dialog'
import {mountReport} from './annual/report.js'
import reportStyle from './annual/report.css?raw'
import {toast} from '@/components/ui/toast'
import {call,sourceLabel} from './native'

type Friend={username:string;display:string;years:number[]}
type Mode='personal'|'pair'
type HomeControls={years:number[];year:number;select:(year:number)=>void;mode:Mode;selectMode:(mode:Mode)=>void}
type Picker={list:Friend[];year:number;select:(id:string)=>void}
type Props={scope?:string;onSaved:()=>void;onConnect:()=>void;onPreview:(id:string,year:number,day?:string)=>void;onExport:(id:string,year:number)=>void}
let sequence=0

export function AnnualPage({scope,onConnect,onPreview,onExport,onSaved}:Props) {
  const surface=useRef<HTMLDivElement>(null)
  const [home,setHome]=useState<HomeControls>()
  const [picker,setPicker]=useState<Picker>()
  const [query,setQuery]=useState('')
  const [limit,setLimit]=useState(100)
  const actions=useRef({onPreview,onExport})
  actions.current={onPreview,onExport}
  useEffect(()=>{
    const el=surface.current
    if(!el||!scope)return
    const shadow=el.shadowRoot??el.attachShadow({mode:'open'})
    const lifetime=new AbortController()
    let current=''
    function cancel(){
      if(current)void call('annual_cancel',{requestId:current}).catch(()=>{})
      current=''
    }
    async function request(action:string,params:object={}){
      const requestId=current='annual-'+Date.now()+'-'+(++sequence)
      try{return await call(action,{...params,scope,requestId})}
      finally{if(current===requestId)current=''}
    }
    const style=document.createElement('style')
    style.textContent=reportStyle
    const root=document.createElement('main')
    shadow.replaceChildren(style,root)
    mountReport(root,{
      signal:lifetime.signal, cancel,
      options:()=>request('annual_options'),
      homeControls:setHome,
      generate:(params:object)=>request('annual_report',params),
      pick:(list:Friend[],year:number,select:Picker['select'])=>{setQuery('');setLimit(100);setPicker({list,year,select})},
      preview:(id:string,year:number,day?:string)=>actions.current.onPreview(id,year,day),
      exportYear:(id:string,year:number)=>actions.current.onExport(id,year),
      save:async(params:{reportId:string;png?:string})=>{
        await call(params.png?'annual_save':'annual_export',{...params,scope})
        onSaved()
      },
      error:(message:string)=>toast.error(message),
    })
    return ()=>{lifetime.abort();cancel();shadow.replaceChildren()}
  },[scope,onSaved])
  if(!scope)return <div className="grid h-full place-content-center justify-items-center gap-4 p-8 text-center">
    <BookOpen className="size-9 text-primary"/><h2 className="font-semibold">打开会话归档，回顾这一年</h2>
    <Button className="rounded-full" onClick={onConnect}>{sourceLabel}</Button>
  </div>
  const term=query.trim().toLowerCase()
  const choices=picker?.list.filter(f=>!term||f.display.toLowerCase().includes(term)||f.username.toLowerCase().includes(term))
  return <>
    <div ref={surface} className="block flex-1 min-h-0 min-w-0 overflow-hidden">
      {home&&<SegmentedControl slot="mode" label="年报类型" value={home.mode} onChange={home.selectMode}
        options={[
          {value:'personal',label:<><User size={17} strokeWidth={1.7}/>个人年报</>},
          {value:'pair',label:<><Users size={17} strokeWidth={1.7}/>双人年报</>},
        ]}/>}
      {home&&<PillDropdown frosted align="start" value={String(home.year)}
        menuClassName="min-w-0 w-[var(--radix-dropdown-menu-trigger-width)] max-h-[min(214px,var(--radix-dropdown-menu-content-available-height))] overscroll-contain [&_[role=menuitem]]:h-[34px]"
        options={home.years.map(y=>({value:String(y),label:y+' 年'}))}
        onChange={value=>home.select(Number(value))}
        trigger={<button slot="year" type="button" aria-label={'选择年份，'+home.year+' 年'}
          className="flex h-full items-center gap-2 rounded-full border border-primary/15 bg-card px-[15px] text-sm font-medium whitespace-nowrap transition-colors hover:bg-primary/10 data-[state=open]:bg-primary/10 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary">
          <Calendar size={17} strokeWidth={1.7} className="text-primary"/>{home.year} 年<ChevronDown size={17} className="text-primary"/>
        </button>}/>}
    </div>
    <Dialog open={!!picker} onOpenChange={open=>{if(!open)setPicker(undefined)}}>
      <DialogContent frosted className="flex max-h-[min(76vh,34rem)] w-[calc(100%_-_2rem)] max-w-md flex-col gap-4 p-6">
        <div className="flex items-center justify-between"><DialogTitle>选择好友</DialogTitle>
          <Button size="icon" variant="ghost" aria-label="关闭" onClick={()=>setPicker(undefined)}><X/></Button></div>
        <DialogDescription>仅显示 {picker?.year} 年有聊天记录的好友</DialogDescription>
        <label className="flex items-center gap-2 rounded-full bg-primary/6 px-4 py-2.5 text-sm"><Search className="size-4 text-muted-foreground"/><input autoFocus aria-label="搜索好友" placeholder="搜索昵称、备注或账号" value={query} onChange={e=>{setQuery(e.target.value);setLimit(100)}} className="min-w-0 flex-1 bg-transparent outline-none"/></label>
        <div className="min-h-0 overflow-y-auto overscroll-contain" key={term}>
          {choices?.slice(0,limit).map(f=><button key={f.username} className="flex w-full items-center gap-3 rounded-xl px-3 py-2 text-left hover:bg-primary/8 focus-visible:bg-primary/8" onClick={()=>{setPicker(undefined);picker?.select(f.username)}}>
            <span className="grid size-9 shrink-0 place-items-center rounded-full bg-primary/10 text-primary">{Array.from(f.display)[0]}</span>
            <span className="min-w-0"><b className="block truncate text-sm font-medium">{f.display}</b><span className="block truncate text-xs text-muted-foreground">{f.username}</span></span>
          </button>)}
          {!choices?.length&&<p className="py-6 text-center text-sm text-muted-foreground">没有匹配的好友</p>}
          {!!choices&&choices.length>limit&&<Button className="w-full" variant="ghost" onClick={()=>setLimit(n=>n+100)}>显示更多好友</Button>}
        </div>
      </DialogContent>
    </Dialog>
  </>
}
