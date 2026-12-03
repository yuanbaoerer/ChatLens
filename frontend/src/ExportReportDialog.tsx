import {useEffect,useState} from 'react'
import {Download,FolderOpen,Loader,ShieldCheck} from 'lucide-react'
import {Button} from '@/components/ui/button'
import {Dialog,DialogContent,DialogDescription,DialogTitle} from '@/components/ui/dialog'
import type {ChatlensExportPreview,ChatlensExportResult} from '@/types/chatlens'
import {call} from './native'

const excludedLabels:Record<string,string>={
  raw_message_text:'原始消息文本',raw_sender_ids:'原始发送者 ID',member_pseudonyms:'成员化名',
  raw_images:'原始图片路径',canonical_urls:'规范 URL',
}
const warningLabels:Record<string,string>={
  pseudonymization_is_not_anonymization_review_before_sharing:'化名不等同匿名化，分享前请复核',
  unredacted_export_selected:'已选择未脱敏导出',
  member_pseudonyms_included:'包含成员化名',
  raw_image_paths_included:'包含原始图片路径',
  canonical_urls_included:'包含规范 URL',
  partial_or_incomplete_report:'报告来自部分完成或未完成的运行',
}

function bytesText(bytes:number){
  if(bytes<1024)return `${bytes} B`
  if(bytes<1024*1024)return `${(bytes/1024).toFixed(1)} KB`
  return `${(bytes/1024/1024).toFixed(1)} MB`
}

export function ExportReportDialog({open,onOpenChange,runId,onOpenOutput}:{open:boolean;onOpenChange:(open:boolean)=>void;runId:string;onOpenOutput?:()=>void}){
  const [format,setFormat]=useState<'html'|'json'>('html')
  const [preview,setPreview]=useState<ChatlensExportPreview|null>(null)
  const [result,setResult]=useState<ChatlensExportResult|null>(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')

  useEffect(()=>{
    if(!open||!runId)return
    let cancelled=false
    setBusy(true);setError('');setResult(null);setPreview(null)
    void call('chatlens_export_preview',{run_id:runId,format,options:{redact:true}})
      .then(data=>{if(!cancelled)setPreview(data)})
      .catch(reason=>{if(!cancelled)setError((reason as Error).message)})
      .finally(()=>{if(!cancelled)setBusy(false)})
    return()=>{cancelled=true}
  },[open,runId,format])

  const save=async()=>{
    setBusy(true);setError('')
    try{
      const data=await call('chatlens_export_save',{run_id:runId,format,options:{redact:true}})
      setResult(data)
    }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }

  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent className="max-w-xl">
      <DialogTitle>导出分析报告</DialogTitle>
      <DialogDescription>先预览脱敏范围，再保存到设置中的导出位置。报告只包含本地分析结果。</DialogDescription>
      <div className="mt-4 space-y-3 text-sm">
        <label className="flex items-center gap-2"><span className="text-muted-foreground">格式</span><select className="h-9 rounded-lg border border-black/[0.06] dark:border-white/[0.08] bg-transparent px-2 text-sm" value={format} onChange={event=>setFormat(event.target.value as 'html'|'json')}><option value="html">HTML</option><option value="json">JSON</option></select></label>
        {busy&&!preview?<div className="flex items-center gap-2 text-muted-foreground"><Loader size={14}/>正在生成脱敏预览…</div>:preview&&<div className="space-y-2 rounded-xl border border-black/[0.06] dark:border-white/[0.08] p-3">
          <div className="flex flex-wrap items-center gap-2"><ShieldCheck className="size-4 text-primary"/><span>{preview.redact?'默认脱敏':'未脱敏'}</span><span className="text-muted-foreground">· 预计 {bytesText(preview.estimated_bytes)}</span></div>
          <p className="text-xs text-muted-foreground">排除：{(preview.excluded_data||[]).map(item=>excludedLabels[item]||item).join('、')||'无'}</p>
          <p className="text-xs text-muted-foreground">包含章节：{(preview.included_sections||[]).join('、')||'无'}</p>
          {(preview.warnings||[]).map(warning=><p key={warning} className="text-xs text-amber-600 dark:text-amber-300">{warningLabels[warning]||warning}</p>)}
        </div>}
        {result&&<div className="space-y-2 rounded-xl border border-green-500/20 bg-green-500/5 p-3 text-sm">
          <p>已保存：<code className="break-all text-xs">{result.path}</code></p>
          <div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" className="rounded-full" onClick={()=>onOpenOutput?.()}><FolderOpen className="size-3.5"/>打开导出位置</Button><Button size="sm" variant="ghost" className="rounded-full" onClick={()=>onOpenChange(false)}>完成</Button></div>
        </div>}
        {error&&<p className="text-sm text-red-600 dark:text-red-300">{error}</p>}
      </div>
      <div className="mt-4 flex items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">保存前不会写入文件。</span>
        <div className="flex gap-2"><Button variant="outline" className="rounded-full" onClick={()=>onOpenChange(false)}>取消</Button><Button className="rounded-full" disabled={busy||!preview} onClick={()=>void save()}>{busy?<Loader size={14}/>:<Download className="size-3.5"/>}保存到导出位置</Button></div>
      </div>
    </DialogContent>
  </Dialog>
}
