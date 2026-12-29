import {useEffect,useRef,useState, type ReactElement, type ReactNode} from 'react'
import * as Popover from '@radix-ui/react-popover'
import {ChevronDown} from 'lucide-react'
import {AnimatedCollapse} from '@/components/ui/animated-collapse'
import {call} from './native'

type Month = {month:string; hd:number; thumbnail:number; missing:number}

export function MomentImageDetails({id,trigger,children}:{id:string;trigger:ReactElement;children:ReactNode}) {
  const [mode,setMode]=useState<'hover'|'pinned'|null>(null)
  const [expanded,setExpanded]=useState(false)
  const [rows,setRows]=useState<Month[]>()
  const [failed,setFailed]=useState(false)
  // Measure the final content once. A loading row gives height:auto the wrong target.
  const pending=expanded&&!rows&&!failed
  const visible=expanded&&!pending
  const loading=useRef(false)
  const timer=useRef<number>(undefined)
  const cancelClose=()=>window.clearTimeout(timer.current)
  useEffect(()=>cancelClose,[])

  const close=()=>{
    cancelClose()
    setMode(null)
    setExpanded(false)
  }
  const leave=()=>{
    cancelClose()
    if(mode==='hover')timer.current=window.setTimeout(close,240)
  }
  const pin=()=>{cancelClose();setMode('pinned')}
  async function load(){
    if(loading.current||rows)return
    loading.current=true
    setFailed(false)
    try{
      const result:Month[]=await call('task_moment_months',{id})
      setRows(result)
    }catch{setFailed(true)}
    finally{loading.current=false}
  }

  return <Popover.Root open={mode!==null} onOpenChange={open=>open?pin():close()}>
    <Popover.Trigger asChild
      onPointerEnter={event=>{cancelClose();if(event.pointerType==='mouse')setMode(current=>current??'hover')}}
      onPointerLeave={leave}
      onClick={event=>{event.preventDefault();if(mode==='pinned')close();else pin()}}>
      {trigger}
    </Popover.Trigger>
    <Popover.Portal>
      <Popover.Content aria-label="朋友圈图片详情" side="top" sideOffset={8} collisionPadding={12} hideWhenDetached
        onOpenAutoFocus={event=>{if(mode==='hover')event.preventDefault()}}
        onCloseAutoFocus={event=>{if(mode!=='pinned')event.preventDefault()}}
        onPointerEnter={cancelClose} onPointerLeave={leave} onPointerDown={pin}
        className="task-size-popover relative z-[200] w-[22rem] max-w-[var(--radix-popover-content-available-width)] before:absolute before:inset-x-0 before:h-2 data-[side=top]:before:top-full data-[side=bottom]:before:bottom-full">
        <div className="task-resource-popover frosted-surface max-h-[var(--radix-popover-content-available-height)] overflow-y-auto overscroll-contain rounded-xl px-3.5 py-3 text-left text-xs text-popover-foreground">
          {children}
          <button type="button" aria-label="按月查看图片" aria-expanded={visible} aria-busy={pending}
            className="mt-2.5 flex w-full items-center justify-between gap-2 border-t border-border pt-2.5 text-[13px] font-medium text-primary"
            onClick={()=>{pin();setExpanded(!expanded);if(!expanded)void load()}}>
            按月查看图片
            {pending&&<span role="status" className="ml-auto truncate text-xs font-normal text-muted-foreground motion-safe:animate-in motion-safe:fade-in-0 motion-safe:[animation-delay:120ms] motion-safe:[animation-fill-mode:backwards]">正在读取图片统计…</span>}
            <ChevronDown aria-hidden="true" className={'size-4 transition-transform '+(visible?'rotate-180':'')}/>
          </button>
          <AnimatedCollapse open={visible}>
            <div className="pt-2.5">
              {failed?<div role="alert" className="flex justify-between gap-2 text-muted-foreground">
                图片统计读取失败<button type="button" className="text-primary" onClick={load}>重试</button>
              </div>:!rows?.length?<p className="text-muted-foreground">暂无图片记录</p>:<>
                <div className="max-h-[min(15rem,32vh)] overflow-y-auto rounded-lg border border-border/70">
                  <table aria-label="每月图片数量" className="w-full text-right tabular-nums">
                    <thead className="sticky top-0 bg-popover text-muted-foreground">
                      <tr><th className="px-2 py-2 text-left font-medium">月份</th>
                        {['高清图','缩略图','缺失'].map(label=><th key={label} className="px-2 py-2 font-medium">{label}</th>)}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {rows.map(row=><tr key={row.month}>
                        <th scope="row" className="whitespace-nowrap px-2 py-1.5 text-left font-normal">{row.month}</th>
                        <td className="px-2 text-primary">{row.hd.toLocaleString()}</td>
                        <td className="px-2">{row.thumbnail.toLocaleString()}</td>
                        <td className="px-2">{row.missing.toLocaleString()}</td>
                      </tr>)}
                    </tbody>
                  </table>
                </div>
                <p className="mt-2 leading-relaxed text-muted-foreground">仅统计动态配图。主图长边 ≥ 700 像素计为高清图，小图归入缩略图。缺失表示没有可用图片。</p>
              </>}
            </div>
          </AnimatedCollapse>
        </div>
      </Popover.Content>
    </Popover.Portal>
  </Popover.Root>
}
