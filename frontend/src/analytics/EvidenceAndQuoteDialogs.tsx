import type {KeyboardEvent} from 'react'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Button} from '@/components/ui/button'
import {Dialog,DialogContent,DialogDescription,DialogTitle} from '@/components/ui/dialog'
import {Loader} from '@/components/ui/loader'
import type {ChatlensEvidenceRecord,ChatlensQuote} from '@/types/chatlens'
import {senderName,timeText} from './helpers'

export function EvidenceDialog({
  open,
  onOpenChange,
  loading,
  error,
  records,
  memberLabels,
}:{
  open:boolean
  onOpenChange:(open:boolean)=>void
  loading:boolean
  error:string
  records:ChatlensEvidenceRecord[]
  memberLabels:Record<string,string>
}){
  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent frosted className="max-w-2xl p-6">
      <DialogTitle>原始证据</DialogTitle>
      <DialogDescription>来自本地快照的只读上下文；当前为脱敏视图，未上传任何内容。</DialogDescription>
      <div className="mt-4 max-h-[60vh] space-y-3 overflow-auto">
        {loading?<div className="flex items-center gap-2 py-4 text-sm text-muted-foreground">
          <Loader size={14}/><span>正在加载证据...</span>
        </div>:error?<p role="alert" className="text-sm text-red-600 dark:text-red-300">
          {error}
        </p>:records.length===0?<p className="text-sm text-muted-foreground">
          未找到对应的本地证据
        </p>:records.map(record=><div key={record.evidence_id} className="rounded-xl border border-border bg-muted/25 p-3 text-sm space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
            <span>{senderName(record.sender_pseudonym,memberLabels)} · {record.kind}</span>
            <span>{timeText(record.sent_at)}</span>
          </div>
          {record.context_before.map(item=><p key={item.evidence_id} className="text-xs text-muted-foreground">{senderName(item.sender_pseudonym,memberLabels)}：{item.text||'[无文本]'}</p>)}
          <p className={record.found?'':'italic text-muted-foreground'}>{record.text||'[无文本内容]'}</p>
          {record.context_after.map(item=><p key={item.evidence_id} className="text-xs text-muted-foreground">{senderName(item.sender_pseudonym,memberLabels)}：{item.text||'[无文本]'}</p>)}
          {record.media_refs.length>0&&<p className="text-xs text-muted-foreground">媒体：{record.media_refs.map(ref=>String(ref.status||ref.kind||'')).join('、')}</p>}
        </div>)}
      </div>
    </DialogContent>
  </Dialog>
}

export function QuoteDialog({
  open,
  onOpenChange,
  candidates,
  selection,
  busy,
  error,
  memberLabels,
  onToggle,
  onSave,
}:{
  open:boolean
  onOpenChange:(open:boolean)=>void
  candidates:ChatlensQuote[]
  selection:Set<string>
  busy:boolean
  error:string
  memberLabels:Record<string,string>
  onToggle:(evidenceId:string)=>void
  onSave:(evidenceIds:string[])=>void
}){
  const handleRowKeyDown=(event:KeyboardEvent<HTMLDivElement>,evidenceId:string)=>{
    if(event.target!==event.currentTarget)return
    if(event.key==='Enter'||event.key===' '){
      event.preventDefault()
      onToggle(evidenceId)
    }
  }

  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent frosted className="max-w-2xl p-6">
      <DialogTitle>选择原文引用</DialogTitle>
      <DialogDescription>仅从本地快照复制连续原文，不由模型改写；最多 50 条，导出默认脱敏。</DialogDescription>
      {error&&<p role="alert" className="mt-3 text-sm text-red-600 dark:text-red-300">{error}</p>}
      <div className="mt-4 max-h-[55vh] space-y-2 overflow-auto">
        {candidates.length===0?<p className="text-sm text-muted-foreground">当前分析没有可用的文本引用。</p>:candidates.map(quote=>{
          const checked=selection.has(quote.evidence_id)
          return <div
            key={quote.evidence_id}
            role="button"
            tabIndex={0}
            aria-pressed={checked}
            onClick={()=>onToggle(quote.evidence_id)}
            onKeyDown={event=>handleRowKeyDown(event,quote.evidence_id)}
            className="flex items-start gap-2.5 rounded-xl border border-border bg-muted/25 p-3 cursor-pointer hover:bg-accent/50 focus-visible:outline-2 focus-visible:outline-primary transition-colors"
          >
            <div className="pt-0.5"><SelectionCheckbox checked={checked} label={quote.evidence_id} onCheckedChange={()=>onToggle(quote.evidence_id)}/></div>
            <div className="min-w-0 flex-1 space-y-1">
              <span className="block text-sm whitespace-pre-wrap">{quote.text}</span>
              <span className="block text-xs text-muted-foreground">{senderName(quote.sender_pseudonym,memberLabels)} · {timeText(quote.sent_at)}{quote.truncated?' · 已截断':''}</span>
            </div>
          </div>
        })}
      </div>
      <div className="mt-4 flex items-center justify-between gap-2">
        <Button variant="ghost" className="rounded-full" disabled={busy} onClick={()=>onSave([])}>清空</Button>
        <div className="flex gap-2">
          <Button variant="outline" className="rounded-full" onClick={()=>onOpenChange(false)}>取消</Button>
          <Button className="rounded-full" disabled={busy} onClick={()=>onSave([...selection])}>{busy&&<Loader size={14}/>}保存 {selection.size} 条</Button>
        </div>
      </div>
    </DialogContent>
  </Dialog>
}
