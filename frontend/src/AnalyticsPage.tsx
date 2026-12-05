import {useEffect,useState} from 'react'
import {AlertTriangle,ChartColumn,Clock,Download,ListChecks,Play,Quote,ShieldCheck,Square,XCircle} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {Button} from '@/components/ui/button'
import {DateRangePicker} from '@/components/ui/date-range-picker'
import {Dialog,DialogContent,DialogDescription,DialogTitle} from '@/components/ui/dialog'
import {Loader} from '@/components/ui/loader'
import {Progress} from '@/components/ui/progress'
import type {
  ChatlensCoverage,ChatlensEvidenceRecord,ChatlensGroup,ChatlensPeriod,
  ChatlensPeriodPreview,ChatlensPreview,ChatlensQuote,ChatlensReport,ChatlensRun,
} from '@/types/chatlens'
import {call} from './native'
import {ExportReportDialog} from './ExportReportDialog'

const card='rounded-xl border border-black/[0.06] dark:border-white/[0.08] bg-black/[0.02] dark:bg-white/[0.03] p-4 space-y-3'
const runLabels:Record<string,string>={queued:'排队中',running:'分析中',succeeded:'已完成',partial:'部分完成',failed:'失败',cancelled:'已取消',interrupted:'已中断'}
const stageLabels:Record<string,string>={pending:'等待',running:'运行中',succeeded:'完成',failed:'失败',skipped:'跳过',cancelled:'取消',interrupted:'中断'}
const coverageFlags:Record<string,string>={
  no_messages:'没有消息',missing_media:'部分媒体缺失',unsupported_media:'存在不支持的媒体',
  failed_media:'部分媒体读取失败',not_requested_media:'媒体未请求（SQLite 直读模式）',snapshot_diagnostics:'快照诊断信息',
}
const dataCategories:Record<string,string>={
  message_text:'消息文本',sender_pseudonyms:'发送者化名',timestamps:'时间戳',media_metadata:'媒体元数据',link_titles:'链接标题',
}
const clusterLabels:Record<string,string>={media:'图片 / 表情',text:'文本',short_phrases:'短句',links:'链接',semantic:'语义'}

function localInput(date:Date){
  const time=[date.getHours(),date.getMinutes()].map(value=>String(value).padStart(2,'0')).join(':')
  return `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}T${time}`
}
function initialRange(){
  const end=new Date(),start=new Date(end.getTime()-29*86400000)
  return {start:localInput(start),end:localInput(end)}
}
function toIso(value:string,end=false){
  if(!value)return undefined
  const date=new Date(value)
  if(Number.isNaN(date.getTime()))return undefined
  return new Date(date.getTime()+(end?60000:0)).toISOString()
}
function percent(value:number|null|undefined){return value==null?'—':`${Math.round(value*100)}%`}
function timeText(value:string|null|undefined){
  if(!value)return '—'
  const date=new Date(value)
  return Number.isNaN(date.getTime())?'—':date.toLocaleString('zh-CN',{hour12:false})
}
function runVariant(status:string):'secondary'|'destructive'|'outline'{
  if(status==='succeeded')return 'secondary'
  if(status==='failed')return 'destructive'
  return 'outline'
}
function isTerminal(status:string){return ['succeeded','partial','failed','cancelled','interrupted'].includes(status)}
function clusterEvidence(item:Record<string,unknown>){
  const ids:string[]=[]
  const representative=item.representative_evidence_id
  if(typeof representative==='string'&&representative)ids.push(representative)
  const members=item.member_evidence_ids
  if(Array.isArray(members))for(const id of members)if(typeof id==='string'&&id&&!ids.includes(id))ids.push(id)
  return ids.slice(0,8)
}
function clusterCount(item:Record<string,unknown>){
  for(const value of [item.occurrence_count,item.reuse_frequency,item.member_evidence_ids]){
    if(typeof value==='number'&&Number.isFinite(value))return value
    if(Array.isArray(value))return value.length
  }
  return 0
}

function CoverageView({coverage}:{coverage:ChatlensCoverage}){
  const kinds=Object.entries(coverage.by_kind||{}).filter(([,count])=>count>0)
  const media=coverage.media_totals||{}
  return <div className="space-y-3">
    <div className="flex flex-wrap items-center gap-2 text-sm">
      <Badge variant={coverage.status==='good'?'secondary':'outline'}>{coverage.status==='good'?'覆盖良好':coverage.status==='empty'?'没有消息':'部分覆盖'}</Badge>
      <span className="text-muted-foreground">顶层消息</span><strong>{coverage.total_top_level}</strong>
      <span className="text-muted-foreground">转发子消息</span><strong>{coverage.forward_child_count}</strong>
      <span className="text-muted-foreground">媒体可读率</span><strong>{percent(coverage.media_coverage_ratio)}</strong>
    </div>
    <div className="flex flex-wrap gap-1.5">{kinds.map(([kind,count])=><span key={kind} className="rounded-full bg-black/[0.04] dark:bg-white/[0.06] px-2 py-0.5 text-xs text-muted-foreground">{kind} · {count}</span>)}</div>
    {typeof media.eligible==='number'&&media.eligible>0&&<div className="grid grid-cols-3 sm:grid-cols-6 gap-2 text-xs">
      {[['eligible','总计'],['readable','可读'],['missing','缺失'],['unsupported','不支持'],['failed','失败'],['not_requested','未请求']].map(([key,label])=><div key={key} className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] px-2 py-1.5"><span className="block text-muted-foreground">{label}</span><strong className="text-sm">{media[key as keyof typeof media]??0}</strong></div>)}
    </div>}
    {coverage.flags?.length>0&&<div className="flex flex-wrap gap-1.5">{coverage.flags.map(flag=><span key={flag} className="inline-flex items-center gap-1 rounded-full bg-amber-500/10 text-amber-700 dark:text-amber-300 px-2 py-0.5 text-xs"><AlertTriangle className="size-3"/>{coverageFlags[flag]||flag}</span>)}</div>}
    <p className="text-xs text-muted-foreground">时区 {coverage.timezone} · {timeText(coverage.earliest_at)} 至 {timeText(coverage.latest_at)}</p>
  </div>
}

function PreviewView({preview,consent,scopeLabel,onConsent,onStart,busy}:{preview:ChatlensPreview;consent:boolean;scopeLabel:string;onConsent:(value:boolean)=>void;onStart:()=>void;busy:boolean}){
  const info=preview.consent
  return <section className={card}>
    <div className="flex items-center justify-between gap-3"><h3 className="text-sm font-medium">覆盖预览</h3><span className="text-xs text-muted-foreground">{scopeLabel||preview.group.display_name}</span></div>
    <p className="text-xs text-muted-foreground">请求范围：{timeText(preview.time_range.start)} 至 {timeText(preview.time_range.end)}</p>
    <CoverageView coverage={preview.coverage}/>
    <div className="border-t border-black/[0.06] dark:border-white/[0.08] pt-3 space-y-2 text-sm">
      <div className="flex items-center gap-2"><ShieldCheck className="size-4 text-primary"/><span>数据去向：仅本机 · 网络：{info.network_required?'需要':'不需要'}</span></div>
      <p className="text-xs text-muted-foreground">数据类别：{(info.data_categories||[]).map(item=>dataCategories[item]||item).join('、')||'—'}</p>
      {(info.providers||[]).length>0&&<p className="text-xs text-muted-foreground">模型提供方：{info.providers.join('、')}</p>}
      {(info.warnings||[]).map(warning=><p key={warning} className="text-xs text-amber-600 dark:text-amber-300">{warning}</p>)}
      <p className="text-xs text-muted-foreground">AI 阶段本版本未配置，仅运行本地确定性分析。</p>
      <label className="flex items-start gap-2 pt-1 text-sm cursor-pointer">
        <input type="checkbox" className="mt-0.5 size-4" checked={consent} onChange={event=>onConsent(event.target.checked)}/>
        <span>我已确认覆盖范围和以上数据类别，同意在这台电脑上开始分析。</span>
      </label>
    </div>
    <div className="flex items-center gap-2">
      <Button size="sm" className="rounded-full" disabled={!consent||busy||preview.coverage.total_top_level===0} onClick={onStart}>{busy?<Loader size={14}/>:<Play className="size-3.5"/>}开始分析</Button>
      <span className="text-xs text-muted-foreground">预览 5 分钟内有效；开始后该预览不可复用。</span>
    </div>
  </section>
}

function RunView({run,onCancel,busy}:{run:ChatlensRun;onCancel:()=>void;busy:boolean}){
  return <section className={card}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2"><h3 className="text-sm font-medium">分析进度</h3><Badge variant={runVariant(run.status)}>{runLabels[run.status]||run.status}</Badge></div>
      {run.can_cancel&&<Button size="sm" variant="outline" className="rounded-full" disabled={busy} onClick={onCancel}><Square className="size-3"/>取消</Button>}
    </div>
    <Progress value={Math.round(run.progress*100)}/>
    <p className="text-xs text-muted-foreground">{Math.round(run.progress*100)}% · 当前阶段 {run.current_stage||'—'}</p>
    <div className="space-y-1.5">{run.stages.map(stage=><div key={stage.index} className="flex items-center gap-2 text-xs">
      <span className={`size-1.5 rounded-full ${stage.status==='succeeded'?'bg-green-500':stage.status==='failed'?'bg-red-500':stage.status==='running'?'bg-blue-500':'bg-muted-foreground/30'}`}/>
      <span className="font-mono">{stage.analyzer_id}</span>
      <span className="text-muted-foreground">{stageLabels[stage.status]||stage.status}</span>
      {stage.progress_message&&<span className="text-muted-foreground/70 truncate">{stage.progress_message}</span>}
    </div>)}</div>
    {run.diagnostics.length>0&&<div className="text-xs text-amber-600 dark:text-amber-300 space-y-1">{run.diagnostics.map(item=><p key={item}>{item}</p>)}</div>}
  </section>
}

function ReportView({report,onEvidence,onQuotes,onExport}:{report:ChatlensReport;onEvidence:(ids:string[])=>void;onQuotes:()=>void;onExport:()=>void}){
  const repetition=report.repetition
  const activity=report.activity
  return <div className="space-y-4">
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div><h3 className="text-sm font-medium">{report.group_name||report.group_id}</h3><p className="text-xs text-muted-foreground mt-1">{timeText(report.time_range.start)} 至 {timeText(report.time_range.end)} · 生成于 {timeText(report.generated_at)}</p></div>
        <div className="flex items-center gap-2"><Badge variant={runVariant(report.run_status)}>{runLabels[report.run_status]||report.run_status}</Badge><Button size="sm" variant="outline" className="rounded-full" onClick={onExport}><Download className="size-3.5"/>导出</Button></div>
      </div>
      <CoverageView coverage={report.coverage}/>
    </section>

    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div><h3 className="text-sm font-medium">引用摘录</h3><p className="text-xs text-muted-foreground mt-1">从本地快照复制的连续原文，不由模型改写；分享导出时按脱敏策略处理。</p></div>
        <Button size="sm" variant="outline" className="rounded-full" onClick={onQuotes}><Quote className="size-3.5"/>选择引用</Button>
      </div>
      {report.selected_quotes.length===0?<p className="text-sm text-muted-foreground">尚未选择引用摘录。可从文本消息中挑选原文，保存后会出现在报告和导出中。</p>:<div className="space-y-2">
        {report.selected_quotes.map(quote=><blockquote key={quote.evidence_id} className="rounded-lg border-l-2 border-primary/50 bg-black/[0.02] dark:bg-white/[0.03] px-3 py-2 space-y-1">
          <p className="text-sm whitespace-pre-wrap">{quote.text}</p>
          <footer className="text-xs text-muted-foreground">{quote.sender_pseudonym} · {timeText(quote.sent_at)}{quote.truncated?' · 已截断':''}</footer>
        </blockquote>)}
      </div>}
    </section>

    <section className={card}>
      <h3 className="text-sm font-medium">重复与分母</h3>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">可分析顶层消息</span><strong className="text-base">{repetition.overall.analyzed_messages??'—'}</strong></div>
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">覆盖率</span><strong className="text-base">{percent(repetition.overall.coverage_ratio)}</strong></div>
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">确认重复消息</span><strong className="text-base">{repetition.overall.confirmed_duplicate_messages??0}</strong></div>
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">重复率</span><strong className="text-base">{percent(repetition.overall.duplicate_rate)}</strong></div>
      </div>
      <div className="overflow-x-auto"><table className="w-full text-xs">
        <thead className="text-muted-foreground"><tr className="border-b border-black/[0.06] dark:border-white/[0.08]"><th className="text-left py-1.5 font-medium">类型</th><th className="text-right py-1.5 font-medium">可分析</th><th className="text-right py-1.5 font-medium">已分析</th><th className="text-right py-1.5 font-medium">覆盖</th><th className="text-right py-1.5 font-medium">重复出现</th><th className="text-right py-1.5 font-medium">重复率</th></tr></thead>
        <tbody>{Object.values(repetition.by_type).map(metric=><tr key={metric.kind} className="border-b border-black/[0.04] dark:border-white/[0.04] last:border-0">
          <td className="py-1.5">{metric.kind}</td><td className="text-right">{metric.eligible}</td><td className="text-right">{metric.analyzed}</td><td className="text-right">{percent(metric.coverage_ratio)}</td><td className="text-right">{metric.confirmed_duplicate_occurrences}</td><td className="text-right">{percent(metric.duplicate_rate)}</td>
        </tr>)}</tbody>
      </table></div>
      <div className="flex flex-wrap gap-1.5">{Object.entries(repetition.separate_counts).filter(([,value])=>value>0).map(([key,value])=><span key={key} className="rounded-full bg-black/[0.04] dark:bg-white/[0.06] px-2 py-0.5 text-xs text-muted-foreground">{key} · {value}</span>)}</div>
    </section>

    {Object.entries(report.duplicate_clusters).some(([,items])=>items.length>0)&&<section className={card}>
      <h3 className="text-sm font-medium">重复聚类</h3>
      {Object.entries(report.duplicate_clusters).map(([key,items])=>items.length>0&&<div key={key} className="space-y-2">
        <h4 className="text-xs font-medium text-muted-foreground">{clusterLabels[key]||key} · {items.length} 组</h4>
        {items.map((item,index)=>{const ids=clusterEvidence(item);return <div key={`${key}-${index}`} className="rounded-lg border border-black/[0.05] dark:border-white/[0.07] p-2.5 text-xs space-y-1">
          <div className="flex flex-wrap items-center gap-2"><span className="font-mono text-muted-foreground">{String(item.cluster_id||'')}</span><span>{String(item.relation||item.content_kind||'')}</span><strong>{clusterCount(item)} 次</strong>{typeof item.unique_sender_count==='number'&&<span className="text-muted-foreground">{item.unique_sender_count} 位发送者</span>}</div>
          {typeof item.first_seen==='string'&&<p className="text-muted-foreground">{timeText(item.first_seen)} 至 {timeText(typeof item.last_seen==='string'?item.last_seen:null)}</p>}
          {ids.length>0&&<button type="button" className="text-primary underline underline-offset-2" onClick={()=>onEvidence(ids)}>查看 {ids.length} 条原始证据</button>}
        </div>})}
      </div>)}
    </section>}

    {activity&&<section className={card}>
      <h3 className="text-sm font-medium">活跃度</h3>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">活跃天数</span><strong className="text-base">{activity.active_days}</strong></div>
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">最忙日期</span><strong className="text-base">{activity.busiest_date?`${activity.busiest_date.date} · ${activity.busiest_date.count}`:'—'}</strong></div>
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">最忙小时</span><strong className="text-base">{activity.busiest_hour?`${activity.busiest_hour.hour}:00 · ${activity.busiest_hour.count}`:'—'}</strong></div>
        <div className="rounded-lg bg-black/[0.03] dark:bg-white/[0.04] p-2"><span className="block text-muted-foreground">分析消息</span><strong className="text-base">{activity.messages_analyzed}</strong></div>
      </div>
      {activity.top_senders?.length>0&&<div className="flex flex-wrap gap-1.5">{activity.top_senders.slice(0,6).map(sender=><span key={sender.sender} className="rounded-full bg-black/[0.04] dark:bg-white/[0.06] px-2 py-0.5 text-xs text-muted-foreground">{sender.sender} · {sender.count}</span>)}</div>}
      <p className="text-xs text-muted-foreground">媒体消息 {activity.media_messages} · 链接 {activity.link_messages} · 引用 {activity.reply_messages} · 转发 {activity.forward_messages}（子消息 {activity.forward_child_messages}）</p>
    </section>}

    {(report.limitations.length>0||report.diagnostics.length>0)&&<section className={card}>
      <h3 className="text-sm font-medium">限制与诊断</h3>
      {report.limitations.map(item=><p key={item} className="text-xs text-muted-foreground">· {item}</p>)}
      {report.diagnostics.map(item=><p key={item} className="text-xs text-amber-600 dark:text-amber-300">· {item}</p>)}
    </section>}
  </div>
}

export function AnalyticsPage({library,onConnect,onImport,onOpenOutput}:{library:any;onConnect:()=>void;onImport:()=>void;onOpenOutput?:()=>void}){
  const [groups,setGroups]=useState<ChatlensGroup[]>([])
  const [group,setGroup]=useState('')
  const [range,setRange]=useState(initialRange)
  const [forward,setForward]=useState(false)
  const [preview,setPreview]=useState<ChatlensPreview|null>(null)
  const [consent,setConsent]=useState(false)
  const [run,setRun]=useState<ChatlensRun|null>(null)
  const [report,setReport]=useState<ChatlensReport|null>(null)
  const [runs,setRuns]=useState<ChatlensRun[]>([])
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [evidence,setEvidence]=useState<ChatlensEvidenceRecord[]|null>(null)
  const [scopeMode,setScopeMode]=useState<'range'|'week'|'month'>('range')
  const [periods,setPeriods]=useState<ChatlensPeriod[]>([])
  const [periodKey,setPeriodKey]=useState('')
  const [scopeLabel,setScopeLabel]=useState('')
  const [quoteOpen,setQuoteOpen]=useState(false)
  const [exportOpen,setExportOpen]=useState(false)
  const [quoteCandidates,setQuoteCandidates]=useState<ChatlensQuote[]>([])
  const [quoteSelection,setQuoteSelection]=useState<Set<string>>(new Set())
  const [quoteBusy,setQuoteBusy]=useState(false)
  const [quoteError,setQuoteError]=useState('')

  useEffect(()=>{
    let cancelled=false
    setGroups([]);setGroup('');setPreview(null);setConsent(false);setRun(null);setReport(null);setRuns([]);setError('')
    setEvidence(null);setQuoteOpen(false);setQuoteCandidates([]);setQuoteSelection(new Set());setQuoteError('');setExportOpen(false)
    if(!library||library.demo)return
    void (async()=>{
      try{
        const [groupData,runData]=await Promise.all([call('chatlens_groups'),call('chatlens_runs',{limit:10})])
        if(cancelled)return
        const list:ChatlensGroup[]=groupData.groups||[]
        setGroups(list);setGroup(list[0]?.group_id||'');setRuns(runData.runs||[])
      }catch(reason){if(!cancelled)setError((reason as Error).message)}
    })()
    return()=>{cancelled=true}
  },[library?.root,library?.wxid,library?.demo])

  useEffect(()=>{
    setPeriods([]);setPeriodKey('')
    if(scopeMode==='range'||!library||library.demo)return
    let cancelled=false
    const end=new Date(Date.now()+86400000),start=new Date(end.getTime()-180*86400000)
    const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone||'Asia/Shanghai'
    void call('chatlens_periods',{
      kind:scopeMode,start:start.toISOString(),end:end.toISOString(),
      timezone_name:timezone,utc_offset_minutes:-new Date().getTimezoneOffset(),limit:40,
    }).then(data=>{
      if(cancelled)return
      const list:ChatlensPeriod[]=[...(data.periods||[])].reverse()
      setPeriods(list);setPeriodKey(list[0]?.key||'')
    }).catch(reason=>{if(!cancelled)setError((reason as Error).message)})
    return()=>{cancelled=true}
  },[scopeMode,library?.root,library?.demo])

  useEffect(()=>{
    if(!run||isTerminal(run.status))return
    const activeRun=run.run_id
    let cancelled=false,failures=0,timer=0
    const tick=async()=>{
      try{
        const next:ChatlensRun=await call('chatlens_status',{run_id:activeRun})
        if(cancelled||next.run_id!==activeRun)return
        failures=0
        setRun(next)
        if(isTerminal(next.status))window.clearInterval(timer)
      }catch(reason){
        if(cancelled)return
        failures+=1
        setError((reason as Error).message)
        if(failures>=5)window.clearInterval(timer)
      }
    }
    timer=window.setInterval(()=>void tick(),1200)
    void tick()
    return()=>{cancelled=true;window.clearInterval(timer)}
  },[run?.run_id])

  useEffect(()=>{
    if(!run||!isTerminal(run.status))return
    setRuns(previous=>[run,...previous.filter(item=>item.run_id!==run.run_id)].slice(0,10))
  },[run?.run_id,run?.status])

  useEffect(()=>{
    if(!run||(run.status!=='succeeded'&&run.status!=='partial'))return
    if(report?.run_id===run.run_id)return
    let cancelled=false
    void call('chatlens_report',{run_id:run.run_id}).then(data=>{if(!cancelled)setReport(data)}).catch(reason=>{if(!cancelled)setError((reason as Error).message)})
    return()=>{cancelled=true}
  },[run?.run_id,run?.status,report?.run_id])

  const resetPreview=()=>{setPreview(null);setConsent(false)}
  const requestPreview=async()=>{
    if(!group)return
    if(scopeMode==='range'&&(!range.start||!range.end))return
    if(scopeMode!=='range'&&!periodKey)return
    setBusy(true);setError('');resetPreview();setRun(null);setReport(null)
    try{
      const options={consent:false,include_forward_children:forward,ai_stages:[]}
      if(scopeMode==='range'){
        const data:ChatlensPreview=await call('chatlens_preview',{
          group_id:group,start:toIso(range.start),end:toIso(range.end,true),options,
        })
        setPreview(data);setScopeLabel('')
      }else{
        const period=periods.find(item=>item.key===periodKey)
        if(!period||period.kind!==scopeMode)throw new Error('请选择报告周期')
        const data:ChatlensPeriodPreview=await call('chatlens_period_preview',{
          group_id:group,kind:scopeMode,anchor:period.start,
          timezone_name:period.timezone,utc_offset_minutes:period.utc_offset_minutes,options,
        })
        setPreview(data.preview)
        setScopeLabel(`${data.period.label} · ${timeText(data.period.start)} 至 ${timeText(data.period.end)}`)
      }
    }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }
  const start=async()=>{
    if(!preview||!consent)return
    setBusy(true);setError('')
    try{
      const result=await call('chatlens_start',{
        preview_id:preview.preview_id,
        options:{consent:true,include_forward_children:forward,ai_stages:[]},
      })
      setPreview(null);setConsent(false);setReport(null)
      setRun(await call('chatlens_status',{run_id:result.run_id}))
    }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }
  const cancel=async()=>{
    if(!run)return
    setBusy(true)
    try{await call('chatlens_cancel',{run_id:run.run_id})}catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }
  const openRun=(item:ChatlensRun)=>{
    setRun(item);setReport(null);setPreview(null);setConsent(false);setError('');setQuoteOpen(false);setExportOpen(false)
  }
  const openQuotes=async()=>{
    if(!run)return
    setQuoteBusy(true);setQuoteError('')
    try{
      const data=await call('chatlens_quote_candidates',{run_id:run.run_id,limit:50})
      const merged:ChatlensQuote[]=[...(data.selected_quotes||[]),...(data.quotes||[])]
      setQuoteCandidates(merged.filter((item,index,list)=>list.findIndex(entry=>entry.evidence_id===item.evidence_id)===index))
      setQuoteSelection(new Set(data.selected_evidence_ids||[]))
      setQuoteOpen(true)
    }catch(reason){setError((reason as Error).message)}finally{setQuoteBusy(false)}
  }
  const saveQuotes=async(evidenceIds:string[])=>{
    if(!run)return
    if(evidenceIds.length>50){setQuoteError('最多选择 50 条引用');return}
    setQuoteBusy(true);setQuoteError('')
    try{
      const data=await call('chatlens_quote_save',{run_id:run.run_id,evidence_ids:evidenceIds})
      setReport(previous=>previous?{...previous,selected_quotes:data.quotes||[]}:previous)
      setQuoteOpen(false)
    }catch(reason){setQuoteError((reason as Error).message)}finally{setQuoteBusy(false)}
  }
  const toggleQuote=(evidenceId:string)=>setQuoteSelection(previous=>{
    const next=new Set(previous)
    if(next.has(evidenceId))next.delete(evidenceId)
    else if(next.size<50)next.add(evidenceId)
    return next
  })
  const openEvidence=async(ids:string[])=>{
    if(!run)return
    try{
      const data=await call('chatlens_evidence',{run_id:run.run_id,evidence_ids:ids,context_window:1,redact:true,max_items:20})
      setEvidence(data.records||[])
    }catch(reason){setError((reason as Error).message)}
  }

  if(!library)return <div className="page-shell"><header className="page-heading"><h2>群聊分析</h2></header><section className={card}><h3 className="text-sm font-medium">尚未连接微信归档</h3><p className="text-sm text-muted-foreground">分析只读取已连接的本地归档，不上传聊天记录。请先连接微信或打开已有备份。</p><div className="flex gap-2"><Button className="rounded-full" onClick={onConnect}>连接微信</Button><Button variant="outline" className="rounded-full" onClick={onImport}>打开备份</Button></div></section></div>
  if(library.demo)return <div className="page-shell"><header className="page-heading"><h2>群聊分析</h2></header><section className={card}><h3 className="text-sm font-medium">演示归档暂不支持群聊分析</h3><p className="text-sm text-muted-foreground">演示数据只用于浏览界面。连接微信或打开已有备份后，可选择群聊和日期范围进行本地分析。</p><div className="flex gap-2"><Button className="rounded-full" onClick={onConnect}>连接微信</Button><Button variant="outline" className="rounded-full" onClick={onImport}>打开备份</Button></div></section></div>

  return <div className="page-shell space-y-4">
    <header className="page-heading"><div><h2>群聊分析</h2><p className="text-sm text-muted-foreground mt-1">本地只读分析：先预览覆盖范围与数据去向，再开始。聊天内容不会上传。</p></div></header>
    {error&&<div className="rounded-xl border border-red-500/20 bg-red-500/5 px-4 py-3 text-sm text-red-600 dark:text-red-300">{error}</div>}
    <div className="grid gap-4 xl:grid-cols-[340px_minmax(0,1fr)] items-start">
      <div className="space-y-4">
        <section className={card}>
          <div className="flex items-center gap-2"><ChartColumn className="size-4 text-primary"/><h3 className="text-sm font-medium">分析范围</h3></div>
          <label className="block space-y-1 text-xs text-muted-foreground"><span>群聊</span><select className="h-9 w-full rounded-lg border border-black/[0.06] dark:border-white/[0.08] bg-transparent px-2 text-sm text-foreground" value={group} onChange={event=>{setGroup(event.target.value);resetPreview();setScopeLabel('')}}>{groups.length===0&&<option value="">暂无可分析群聊</option>}{groups.map(item=><option key={item.group_id} value={item.group_id}>{item.display_name}</option>)}</select></label>
          <div className="space-y-1">
            <span className="text-xs text-muted-foreground">时间范围</span>
            <div className="grid grid-cols-3 gap-1">{([['range','自定义'],['week','按周'],['month','按月']] as const).map(([id,label])=><Button key={id} size="sm" variant={scopeMode===id?'default':'ghost'} className="rounded-full px-1 text-xs" onClick={()=>{setScopeMode(id);resetPreview();setScopeLabel('')}}>{label}</Button>)}</div>
          </div>
          {scopeMode==='range'?<div className="space-y-1 text-xs text-muted-foreground"><span>日期范围</span><DateRangePicker startTime={range.start} endTime={range.end} onChange={(start,end)=>{setRange({start,end});resetPreview();setScopeLabel('')}}/></div>:<label className="block space-y-1 text-xs text-muted-foreground"><span>报告周期</span><select className="h-9 w-full rounded-lg border border-black/[0.06] dark:border-white/[0.08] bg-transparent px-2 text-sm text-foreground" value={periodKey} onChange={event=>{setPeriodKey(event.target.value);resetPreview();setScopeLabel('')}}>{periods.length===0&&<option value="">加载周期…</option>}{periods.map(item=><option key={item.key} value={item.key}>{item.label}（{timeText(item.start)} 至 {timeText(item.end)}）</option>)}</select></label>}
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" className="size-4" checked={forward} onChange={event=>{setForward(event.target.checked);resetPreview()}}/>包含转发子消息</label>
          <Button className="rounded-full w-full" disabled={busy||!group||(scopeMode==='range'?!range.start||!range.end:!periodKey)} onClick={()=>void requestPreview()}>{busy?<Loader size={14}/>:<ListChecks className="size-4"/>}预览覆盖范围</Button>
          <p className="text-xs text-muted-foreground">媒体缺失或未请求会显式计入覆盖，不会被当作不重复。</p>
        </section>
        <section className={card}>
          <div className="flex items-center gap-2"><Clock className="size-4 text-muted-foreground"/><h3 className="text-sm font-medium">最近分析</h3></div>
          {runs.length===0?<p className="text-xs text-muted-foreground">暂无分析记录</p>:<div className="space-y-1">{runs.map(item=><button key={item.run_id} type="button" className="w-full rounded-lg px-2 py-1.5 text-left text-xs hover:bg-black/[0.04] dark:hover:bg-white/[0.06]" onClick={()=>openRun(item)}>
            <span className="flex items-center justify-between gap-2"><span className="truncate">{groups.find(entry=>entry.group_id===item.group_id)?.display_name||item.group_id}</span><Badge variant={runVariant(item.status)}>{runLabels[item.status]||item.status}</Badge></span>
            <span className="text-muted-foreground">{timeText(item.created_at)}</span>
          </button>)}</div>}
        </section>
      </div>
      <div className="space-y-4 min-w-0">
        {preview&&<PreviewView preview={preview} consent={consent} scopeLabel={scopeLabel} onConsent={setConsent} onStart={()=>void start()} busy={busy}/>}
        {run&&<RunView run={run} onCancel={()=>void cancel()} busy={busy}/>}
        {report&&<ReportView report={report} onEvidence={ids=>void openEvidence(ids)} onQuotes={()=>void openQuotes()} onExport={()=>setExportOpen(true)}/>}
        {!preview&&!run&&!report&&<section className={card}><h3 className="text-sm font-medium">选择群聊和日期范围</h3><p className="text-sm text-muted-foreground">预览会显示消息与媒体覆盖、数据类别和本机去向；确认后才开始分析。结果包含分母、部分覆盖和证据回溯。</p></section>}
        {!run&&!report&&!preview&&groups.length===0&&<section className={card}><div className="flex items-center gap-2 text-sm"><XCircle className="size-4 text-amber-500"/><span>当前归档没有可分析的群聊。</span></div></section>}
      </div>
    </div>
    <Dialog open={!!evidence} onOpenChange={open=>{if(!open)setEvidence(null)}}>
      <DialogContent className="max-w-2xl">
        <DialogTitle>原始证据</DialogTitle>
        <DialogDescription>来自本地快照的只读上下文；当前为脱敏视图，未上传任何内容。</DialogDescription>
        <div className="mt-4 max-h-[60vh] space-y-3 overflow-auto">
          {evidence?.map(record=><div key={record.evidence_id} className="rounded-lg border border-black/[0.06] dark:border-white/[0.08] p-3 text-sm space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"><span>{record.sender_pseudonym||'未知发送者'} · {record.kind}</span><span>{timeText(record.sent_at)}</span></div>
            {record.context_before.map(item=><p key={item.evidence_id} className="text-xs text-muted-foreground">{item.sender_pseudonym||'—'}：{item.text||'[无文本]'}</p>)}
            <p className={record.found?'':'italic text-muted-foreground'}>{record.text||'[无文本内容]'}</p>
            {record.context_after.map(item=><p key={item.evidence_id} className="text-xs text-muted-foreground">{item.sender_pseudonym||'—'}：{item.text||'[无文本]'}</p>)}
            {record.media_refs.length>0&&<p className="text-xs text-muted-foreground">媒体：{record.media_refs.map(ref=>String(ref.status||ref.kind||'')).join('、')}</p>}
          </div>)}
        </div>
      </DialogContent>
    </Dialog>
    <Dialog open={quoteOpen} onOpenChange={open=>{if(!open)setQuoteOpen(false)}}>
      <DialogContent className="max-w-2xl">
        <DialogTitle>选择原文引用</DialogTitle>
        <DialogDescription>仅从本地快照复制连续原文，不由模型改写；最多 50 条，导出默认脱敏。</DialogDescription>
        {quoteError&&<p className="mt-3 text-sm text-red-600 dark:text-red-300">{quoteError}</p>}
        <div className="mt-4 max-h-[55vh] space-y-2 overflow-auto">
          {quoteCandidates.length===0?<p className="text-sm text-muted-foreground">当前分析没有可用的文本引用。</p>:quoteCandidates.map(quote=><label key={quote.evidence_id} className="flex items-start gap-2 rounded-lg border border-black/[0.06] dark:border-white/[0.08] p-2.5 cursor-pointer">
            <input type="checkbox" className="mt-1 size-4" checked={quoteSelection.has(quote.evidence_id)} onChange={()=>toggleQuote(quote.evidence_id)}/>
            <span className="block min-w-0 space-y-1"><span className="block text-sm whitespace-pre-wrap">{quote.text}</span><span className="block text-xs text-muted-foreground">{quote.sender_pseudonym} · {timeText(quote.sent_at)}{quote.truncated?' · 已截断':''}</span></span>
          </label>)}
        </div>
        <div className="mt-4 flex items-center justify-between gap-2">
          <Button variant="ghost" className="rounded-full" disabled={quoteBusy} onClick={()=>void saveQuotes([])}>清空</Button>
          <div className="flex gap-2"><Button variant="outline" className="rounded-full" onClick={()=>setQuoteOpen(false)}>取消</Button><Button className="rounded-full" disabled={quoteBusy} onClick={()=>void saveQuotes([...quoteSelection])}>{quoteBusy&&<Loader size={14}/>}保存 {quoteSelection.size} 条</Button></div>
        </div>
      </DialogContent>
    </Dialog>
    <ExportReportDialog open={exportOpen} onOpenChange={setExportOpen} runId={report?.run_id||run?.run_id||''} onOpenOutput={onOpenOutput}/>
  </div>
}
