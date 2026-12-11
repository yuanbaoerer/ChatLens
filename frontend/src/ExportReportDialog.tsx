import {useEffect,useRef,useState} from 'react'
import {Download,FolderOpen,Loader,ShieldCheck} from 'lucide-react'
import {Button} from '@/components/ui/button'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Dialog,DialogContent,DialogDescription,DialogTitle} from '@/components/ui/dialog'
import {PillDropdown} from '@/components/ui/pill-dropdown'
import {toast} from '@/components/ui/toast'
import type {ChatlensExportPreview,ChatlensExportResult} from '@/types/chatlens'
import {call} from './native'

type ExportFormat='png'|'html'|'json'

const formatOptions:{value:ExportFormat;label:string}[]=[
  {value:'png',label:'PNG 总结海报长图'},
  {value:'html',label:'HTML 网页报告'},
  {value:'json',label:'JSON 结构化数据'},
]

const excludedLabels:Record<string,string>={
  raw_message_text:'原始消息文本',raw_sender_ids:'原始发送者 ID',member_pseudonyms:'成员化名',
  raw_images:'原始图片路径',canonical_urls:'规范 URL',group_identity:'群名与群 ID',
}
const warningLabels:Record<string,string>={
  pseudonymization_is_not_anonymization_review_before_sharing:'化名不等同匿名化，分享前请复核',
  unredacted_export_selected:'已选择未脱敏导出',
  member_pseudonyms_included:'包含成员化名（u_xxxx）',
  raw_image_paths_included:'包含原始图片路径',
  canonical_urls_included:'包含规范 URL',
  group_identity_included:'包含群名与群 ID',
  partial_or_incomplete_report:'报告来自部分完成或未完成的运行',
}
const sectionLabels:Record<string,string>={
  coverage:'覆盖统计',media_duplicates:'图片与梗图',text_links_duplicates:'文本与转发',
  embedding_retrieval:'语义检索',activity:'活跃分布',jev:'Jev 语义判重',
  objective_roast:'总结与打趣',topics:'热门话题',
}

function bytesText(bytes:number){
  if(bytes<1024)return `${bytes} B`
  if(bytes<1024*1024)return `${(bytes/1024).toFixed(1)} KB`
  return `${(bytes/1024/1024).toFixed(1)} MB`
}

export function ExportReportDialog({
  open,
  onOpenChange,
  runId,
  themeMode='light',
  accent='violet',
  banterKey=null,
  onOpenOutput,
}:{
  open:boolean
  onOpenChange:(open:boolean)=>void
  runId:string
  themeMode?:'light'|'dark'
  accent?:string
  banterKey?:string|null
  onOpenOutput?:()=>void
}){
  const [format,setFormat]=useState<ExportFormat>('png')
  const [redact,setRedact]=useState(true)
  const [includeMemberPseudonyms,setIncludeMemberPseudonyms]=useState(false)
  const [includeGroupIdentity,setIncludeGroupIdentity]=useState(false)
  const [preview,setPreview]=useState<ChatlensExportPreview|null>(null)
  const [result,setResult]=useState<ChatlensExportResult|null>(null)
  const [previewing,setPreviewing]=useState(false)
  const [saving,setSaving]=useState(false)
  const [error,setError]=useState('')
  const previewSeqRef=useRef(0)

  const buildOptions=()=>({
    redact,
    include_member_pseudonyms:includeMemberPseudonyms,
    include_group_identity:includeGroupIdentity,
    theme_mode:themeMode==='dark'?'dark':'light',
    accent:accent||'violet',
    ...(banterKey?{banter_key:banterKey}:{}),
  })

  useEffect(()=>{
    if(!open||!runId){
      previewSeqRef.current+=1
      setPreviewing(false)
      return
    }
    let cancelled=false
    const seq=++previewSeqRef.current
    setPreviewing(true);setError('');setResult(null);setPreview(null)
    void call('chatlens_export_preview',{run_id:runId,format,options:buildOptions()})
      .then(data=>{
        if(!cancelled&&previewSeqRef.current===seq)setPreview(data)
      })
      .catch(reason=>{
        if(!cancelled&&previewSeqRef.current===seq)setError((reason as Error).message)
      })
      .finally(()=>{
        if(!cancelled&&previewSeqRef.current===seq)setPreviewing(false)
      })
    return()=>{cancelled=true}
  },[open,runId,format,redact,includeMemberPseudonyms,includeGroupIdentity,themeMode,accent,banterKey])

  const save=async()=>{
    if(previewing||saving||!preview||!runId)return
    setSaving(true);setError('')
    try{
      const data:ChatlensExportResult=await call('chatlens_export_save',{run_id:runId,format,options:buildOptions()})
      setResult(data)
      toast.success('报告已导出',{description:data.filename})
    }catch(reason){
      const msg=(reason as Error).message
      setError(msg)
      toast.error('导出失败',{description:msg})
    }finally{setSaving(false)}
  }

  return <Dialog open={open} onOpenChange={onOpenChange}>
    <DialogContent frosted className="max-w-xl p-6">
      <DialogTitle>导出分析报告 / 海报</DialogTitle>
      <DialogDescription>先预览脱敏范围与预计体积，再保存到设置中的导出位置。所有导出均基于本地分析结果生成。</DialogDescription>
      <div className="mt-4 space-y-3.5 text-sm">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <span className="text-muted-foreground">导出格式</span>
          <PillDropdown<ExportFormat>
            frosted
            align="start"
            ariaLabel="导出格式"
            disabled={saving}
            value={format}
            onChange={setFormat}
            options={formatOptions}
          />
        </div>
        <div className="space-y-2 rounded-2xl border border-border bg-muted/25 p-3.5">
          <SelectionCheckbox
            showLabel
            label="默认脱敏文本与链接"
            disabled={saving}
            checked={redact}
            onCheckedChange={setRedact}
          />
          <SelectionCheckbox
            showLabel
            label="保留群友化名（u_xxxx）"
            disabled={saving}
            checked={includeMemberPseudonyms}
            onCheckedChange={setIncludeMemberPseudonyms}
          />
          <SelectionCheckbox
            showLabel
            label="保留群名与群 ID"
            disabled={saving}
            checked={includeGroupIdentity}
            onCheckedChange={setIncludeGroupIdentity}
          />
          <p className="text-xs text-muted-foreground">
            {format==='png'
              ? `海报将跟随当前${themeMode==='dark'?'深色':'浅色'}外观渲染，包含核心统计、总结、当前选中的打趣卡片及至多 3 条已选脱敏摘录。`
              : '关闭化名或群身份隐藏时，报告会保留对应标识，外发前建议复核。'}
          </p>
        </div>
        {previewing?<div className="flex items-center gap-2 text-muted-foreground"><Loader size={14}/>正在生成脱敏与体积预览…</div>:preview&&<div className="space-y-2 rounded-2xl border border-border bg-muted/25 p-3.5">
          <div className="flex flex-wrap items-center gap-2"><ShieldCheck className="size-4 text-primary"/><span>{preview.redact?'默认脱敏':'未脱敏'}</span><span className="text-muted-foreground">· 预计 {bytesText(preview.estimated_bytes)}</span></div>
          <p className="text-xs text-muted-foreground">排除：{(preview.excluded_data||[]).map(item=>excludedLabels[item]||item).join('、')||'无'}</p>
          <p className="text-xs text-muted-foreground">包含章节：{(preview.included_sections||[]).map(item=>sectionLabels[item]||item).join('、')||'无'}</p>
          {(preview.warnings||[]).map(warning=><p key={warning} className="text-xs text-amber-600 dark:text-amber-300">{warningLabels[warning]||warning}</p>)}
        </div>}
        {result&&<div className="space-y-2 rounded-2xl border border-green-500/20 bg-green-500/5 p-3.5 text-sm">
          <p>已保存：<code className="break-all text-xs">{result.path}</code></p>
          <div className="flex flex-wrap gap-2"><Button size="sm" variant="outline" className="rounded-full" onClick={()=>onOpenOutput?.()}><FolderOpen className="size-3.5"/>打开导出位置</Button><Button size="sm" variant="ghost" className="rounded-full" onClick={()=>onOpenChange(false)}>完成</Button></div>
        </div>}
        {error&&<p role="alert" className="text-sm text-red-600 dark:text-red-300">{error}</p>}
      </div>
      <div className="mt-5 flex items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">点击保存前不会写入磁盘。</span>
        <div className="flex gap-2"><Button variant="outline" className="rounded-full" disabled={saving} onClick={()=>onOpenChange(false)}>取消</Button><Button className="rounded-full" disabled={previewing||saving||!preview||!runId} onClick={()=>void save()}>{saving?<Loader size={14}/>:<Download className="size-3.5"/>}保存到导出位置</Button></div>
      </div>
    </DialogContent>
  </Dialog>
}
