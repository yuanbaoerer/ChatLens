import {AlertTriangle,Play,RefreshCw,ShieldCheck,Square} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Button} from '@/components/ui/button'
import {Loader} from '@/components/ui/loader'
import {Progress} from '@/components/ui/progress'
import type {ChatlensCoverage,ChatlensPreview,ChatlensRun} from '@/types/chatlens'
import {
  card,
  coverageFlags,
  dataCategories,
  isTerminal,
  metricTile,
  percent,
  pillTag,
  runLabels,
  runVariant,
  stageLabels,
  timeText,
} from './helpers'

export function CoverageView({coverage}:{coverage:ChatlensCoverage}){
  const kinds=Object.entries(coverage.by_kind||{}).filter(([,count])=>count>0)
  const media=coverage.media_totals||{}
  return <div className="space-y-3">
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <Badge variant={coverage.status==='good'?'secondary':'outline'}>{coverage.status==='good'?'覆盖良好':coverage.status==='empty'?'没有消息':'部分覆盖'}</Badge>
      <span className="text-muted-foreground">顶层消息</span><strong>{coverage.total_top_level}</strong>
      <span className="text-muted-foreground">转发子消息</span><strong>{coverage.forward_child_count}</strong>
      <span className="text-muted-foreground">媒体可读率</span><strong>{percent(coverage.media_coverage_ratio)}</strong>
    </div>
    <div className="flex flex-wrap gap-1.5">{kinds.map(([kind,count])=><span key={kind} className={pillTag}>{kind} · {count}</span>)}</div>
    {typeof media.eligible==='number'&&media.eligible>0&&<div className="grid grid-cols-3 sm:grid-cols-6 gap-2 text-xs">
      {[['eligible','总计'],['readable','可读'],['missing','缺失'],['unsupported','不支持'],['failed','失败'],['not_requested','未请求']].map(([key,label])=><div key={key} className={metricTile}><span className="block text-muted-foreground">{label}</span><strong className="text-sm">{media[key as keyof typeof media]??0}</strong></div>)}
    </div>}
    {coverage.flags?.length>0&&<div className="flex flex-wrap gap-1.5">{coverage.flags.map(flag=><span key={flag} className="inline-flex items-center gap-1 rounded-full bg-amber-500/10 text-amber-700 dark:text-amber-300 px-2.5 py-0.5 text-xs"><AlertTriangle className="size-3"/>{coverageFlags[flag]||flag}</span>)}</div>}
    <p className="text-xs text-muted-foreground">时区 {coverage.timezone} · {timeText(coverage.earliest_at)} 至 {timeText(coverage.latest_at)}</p>
  </div>
}

export function PreviewView({
  preview,
  consent,
  scopeLabel,
  onConsent,
  onStart,
  busy,
}:{
  preview:ChatlensPreview
  consent:boolean
  scopeLabel:string
  onConsent:(value:boolean)=>void
  onStart:()=>void
  busy:boolean
}){
  const info=preview.consent
  const destinationLabel=info.destination==='local_device'?'仅本机处理':info.destination
  const stageLabelsMap:Record<string,string>={jev:'Jev 语义判重',objective_roast:'LLM 总结与打趣',topics:'LLM 热门话题'}
  return <section className={card}>
    <div className="flex items-center justify-between gap-3"><h3 className="text-sm font-medium">覆盖预览</h3><span className="text-xs text-muted-foreground">{scopeLabel||preview.group.display_name}</span></div>
    <p className="text-xs text-muted-foreground">请求范围：{timeText(preview.time_range.start)} 至 {timeText(preview.time_range.end)}</p>
    <CoverageView coverage={preview.coverage}/>
    <div className="border-t border-border pt-3 space-y-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <ShieldCheck className="size-4 text-primary"/>
        <span>数据去向：{destinationLabel} · 网络：{info.network_required?'需要调用已配置端点':'无需联网'}</span>
      </div>
      <p className="text-xs text-muted-foreground">数据类别：{(info.data_categories||[]).map(item=>dataCategories[item]||item).join('、')||'—'}</p>
      {(info.requested_ai_stages||[]).length>0?<div className="space-y-1 text-xs text-muted-foreground">
        <p>已选 AI 阶段：{info.requested_ai_stages.map(item=>stageLabelsMap[item]||item).join('、')} · 预计调用 {info.estimated_calls} 次 · 约 {info.estimated_input_tokens} tokens</p>
        {(info.providers||[]).length>0&&<p>模型提供方：{info.providers.join('、')}</p>}
      </div>:<p className="text-xs text-muted-foreground">当前仅运行本地确定性分析与活跃统计（已配置模型时可在左侧勾选 AI 增强阶段）。</p>}
      {(info.warnings||[]).map(warning=><p key={warning} className="text-xs text-amber-600 dark:text-amber-300">{warning}</p>)}
      <div className="pt-1">
        <SelectionCheckbox
          showLabel
          label="我已确认覆盖范围、数据去向与上述类别，同意开始本次分析。"
          checked={consent}
          onCheckedChange={onConsent}
        />
      </div>
    </div>
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" className="rounded-full" disabled={!consent||busy||preview.coverage.total_top_level===0} onClick={onStart}>{busy?<Loader size={14}/>:<Play className="size-3.5"/>}开始分析</Button>
      <span className="text-xs text-muted-foreground">预览 5 分钟内有效；开始后该预览不可复用。</span>
    </div>
  </section>
}

export function RunView({
  run,
  onCancel,
  busy,
  pollStopped=false,
  pollError='',
  onRetryPoll,
}:{
  run:ChatlensRun
  onCancel:()=>void
  busy:boolean
  pollStopped?:boolean
  pollError?:string
  onRetryPoll?:()=>void
}){
  return <section className={card}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2"><h3 className="text-sm font-medium">分析进度</h3><Badge variant={runVariant(run.status)}>{runLabels[run.status]||run.status}</Badge></div>
      <div className="flex items-center gap-2">
        {!isTerminal(run.status)&&pollStopped&&onRetryPoll&&<Button size="sm" variant="outline" className="rounded-full" disabled={busy} onClick={onRetryPoll}><RefreshCw className="size-3"/>重试轮询</Button>}
        {run.can_cancel&&<Button size="sm" variant="outline" className="rounded-full" disabled={busy} onClick={onCancel}><Square className="size-3"/>取消</Button>}
      </div>
    </div>
    <Progress value={Math.round(run.progress*100)}/>
    <p className="text-xs text-muted-foreground">{Math.round(run.progress*100)}% · 当前阶段 {run.current_stage||'—'}</p>
    {!isTerminal(run.status)&&pollStopped&&<div role="alert" className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-700 dark:text-amber-300 flex flex-wrap items-center justify-between gap-2">
      <span>状态轮询连续失败，已暂停自动刷新{pollError?`：${pollError}`:'。'}</span>
    </div>}
    <div className="space-y-1.5">{run.stages.map(stage=><div key={stage.index} className="flex items-center gap-2 text-xs">
      <span className={`size-1.5 rounded-full ${stage.status==='succeeded'?'bg-green-500':stage.status==='failed'?'bg-red-500':stage.status==='running'?'bg-blue-500':'bg-muted-foreground/30'}`}/>
      <span className="font-mono">{stage.analyzer_id}</span>
      <span className="text-muted-foreground">{stageLabels[stage.status]||stage.status}</span>
      {stage.progress_message&&<span className="text-muted-foreground/70 truncate">{stage.progress_message}</span>}
    </div>)}</div>
    {run.diagnostics.length>0&&<div className="text-xs text-amber-600 dark:text-amber-300 space-y-1">{run.diagnostics.map(item=><p key={item}>{item}</p>)}</div>}
  </section>
}
