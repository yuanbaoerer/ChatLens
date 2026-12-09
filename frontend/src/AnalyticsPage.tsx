import {type RefObject,useEffect,useMemo,useRef,useState} from 'react'
import {
  AlertTriangle,ChartColumn,Clock,Download,Flame,Hash,Image as ImageIcon,
  ListChecks,Play,Quote,RefreshCw,Search,ShieldCheck,Sparkles,Square,Users,Wand2,X,XCircle,
} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Button} from '@/components/ui/button'
import {DateRangePicker} from '@/components/ui/date-range-picker'
import {Dialog,DialogContent,DialogDescription,DialogTitle} from '@/components/ui/dialog'
import {Input} from '@/components/ui/input'
import {Loader} from '@/components/ui/loader'
import {PillDropdown} from '@/components/ui/pill-dropdown'
import {Progress} from '@/components/ui/progress'
import {toast} from '@/components/ui/toast'
import type {
  ChatlensActivity,ChatlensBanterStyle,ChatlensCoverage,ChatlensEvidenceRecord,
  ChatlensGroup,ChatlensGroupMember,ChatlensMeme,ChatlensPeriod,ChatlensPeriodPreview,
  ChatlensPreview,ChatlensProvidersStatus,ChatlensQuote,ChatlensRepeater,ChatlensReport,
  ChatlensRun,
} from '@/types/chatlens'
import {call} from './native'
import {ExportReportDialog} from './ExportReportDialog'
import {SearchableSelect} from './SearchableSelect'

const card='rounded-2xl border border-border bg-card p-5 space-y-4'
const subCard='rounded-xl border border-border bg-muted/25 p-3 space-y-1.5'
const metricTile='rounded-xl bg-muted/35 px-3 py-2.5'
const pillTag='rounded-full bg-muted px-2.5 py-0.5 text-xs text-muted-foreground'

const runLabels:Record<string,string>={queued:'排队中',running:'分析中',succeeded:'已完成',partial:'部分完成',failed:'失败',cancelled:'已取消',interrupted:'已中断'}
const stageLabels:Record<string,string>={pending:'等待',running:'运行中',succeeded:'完成',failed:'失败',skipped:'跳过',cancelled:'取消',interrupted:'中断'}
const coverageFlags:Record<string,string>={
  no_messages:'没有消息',missing_media:'部分媒体缺失',unsupported_media:'存在不支持的媒体',
  failed_media:'部分媒体读取失败',not_requested_media:'媒体未请求（SQLite 直读模式）',snapshot_diagnostics:'快照诊断信息',
  run_diagnostics:'存在运行诊断',
}
const dataCategories:Record<string,string>={
  message_text:'消息文本',sender_pseudonyms:'发送者化名',timestamps:'时间戳',media_metadata:'媒体元数据',link_titles:'链接标题',
}
const clusterLabels:Record<string,string>={
  media:'图片 / 表情',forwards:'合并转发记录',text:'文本',short_phrases:'短句',links:'链接',semantic:'语义',
}
const typeKindLabels:Record<string,string>={
  media:'图片 / 表情',forward:'合并转发记录',text:'文本消息',link:'链接分享',semantic:'语义近似',
}
const separateCountLabels:Record<string,string>={
  short_phrase_duplicate_occurrences:'队形短句复读',
  meme_template_clusters:'同模板改字组',
  meme_template_occurrences:'同模板改字次',
  near_duplicate_candidates:'近似图片候选',
  same_event_update_count:'同事件进展更新',
  contradictory_count:'前后信息矛盾',
  uncertain_count:'待定候选',
  review_required_duplicate_occurrences:'需复核聚类',
}
const aiStageOptions=[
  {id:'jev',label:'Jev 语义判重与事件演进',desc:'识别同义复述、同事件进展与前后矛盾'},
  {id:'objective_roast',label:'LLM 客观总结与多风格打趣',desc:'生成客观概要并解锁 4 种群友打趣风'},
  {id:'topics',label:'LLM 热门话题归纳',desc:'按时段提炼群内主要讨论议题'},
] as const
const fallbackBanterStyles:ChatlensBanterStyle[]=[
  {id:'playful',label:'温和调侃'},
  {id:'mars_rescue',label:'火星救援播报'},
  {id:'award_ceremony',label:'群聊颁奖词'},
  {id:'luxun',label:'鲁迅文风'},
]
const sectionStatusLabels:Record<string,string>={
  available:'已生成',partial:'部分覆盖',unavailable:'未生成',disabled:'未启用',failed:'执行失败',
}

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
  for(const key of ['representative_evidence_id','left_evidence_id','right_evidence_id']){
    const val=item[key]
    if(typeof val==='string'&&val&&!ids.includes(val))ids.push(val)
  }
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
function banterEntryKey(target:string,style:string){
  return target==='__group__'?`group:${style}`:`member:${target}:${style}`
}
function shortDateText(unixSeconds:number|null|undefined){
  if(typeof unixSeconds!=='number'||!Number.isFinite(unixSeconds)||unixSeconds<=0)return ''
  const date=new Date(unixSeconds*1000)
  if(Number.isNaN(date.getTime()))return ''
  const mm=String(date.getMonth()+1).padStart(2,'0')
  const dd=String(date.getDate()).padStart(2,'0')
  if(date.getFullYear()===new Date().getFullYear())return `${mm}/${dd}`
  return `${String(date.getFullYear()).slice(-2)}/${mm}/${dd}`
}
function senderName(pseudo:string|null|undefined,labels:Record<string,string>){
  if(!pseudo)return '未知发送者'
  return labels[pseudo]||pseudo
}

function MemberPicker({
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
          onClick={()=>toggle(member.sender_pseudonym)}
          className="flex items-center justify-between gap-2 rounded-lg px-1.5 py-1 text-xs cursor-pointer hover:bg-accent/70 transition-colors"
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
    <div className="flex flex-wrap gap-1.5">{kinds.map(([kind,count])=><span key={kind} className={pillTag}>{kind} · {count}</span>)}</div>
    {typeof media.eligible==='number'&&media.eligible>0&&<div className="grid grid-cols-3 sm:grid-cols-6 gap-2 text-xs">
      {[['eligible','总计'],['readable','可读'],['missing','缺失'],['unsupported','不支持'],['failed','失败'],['not_requested','未请求']].map(([key,label])=><div key={key} className={metricTile}><span className="block text-muted-foreground">{label}</span><strong className="text-sm">{media[key as keyof typeof media]??0}</strong></div>)}
    </div>}
    {coverage.flags?.length>0&&<div className="flex flex-wrap gap-1.5">{coverage.flags.map(flag=><span key={flag} className="inline-flex items-center gap-1 rounded-full bg-amber-500/10 text-amber-700 dark:text-amber-300 px-2.5 py-0.5 text-xs"><AlertTriangle className="size-3"/>{coverageFlags[flag]||flag}</span>)}</div>}
    <p className="text-xs text-muted-foreground">时区 {coverage.timezone} · {timeText(coverage.earliest_at)} 至 {timeText(coverage.latest_at)}</p>
  </div>
}

function PreviewView({preview,consent,scopeLabel,onConsent,onStart,busy}:{preview:ChatlensPreview;consent:boolean;scopeLabel:string;onConsent:(value:boolean)=>void;onStart:()=>void;busy:boolean}){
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

function RepeatersSection({
  repeaters,
  memberLabels,
  onEvidence,
  onPickBanter,
}:{
  repeaters:ChatlensRepeater[]
  memberLabels:Record<string,string>
  onEvidence:(ids:string[])=>void
  onPickBanter:(sender:string)=>void
}){
  if(repeaters.length===0)return null
  const topCount=Math.max(1,...repeaters.map(item=>item.repeat_count))
  return <section className={card}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2"><Flame className="size-4 text-primary"/><h3 className="text-sm font-medium">高频复读 / 火星群友榜</h3></div>
      <span className="text-xs text-muted-foreground">按图片、整包转发、链接、文本及语义确认重复累计，短句复读单独统计</span>
    </div>
    <div className="space-y-2.5">{repeaters.map(item=>{
      const ratio=Math.max(8,Math.round((item.repeat_count/topCount)*100))
      const display=senderName(item.sender_pseudonym,memberLabels)
      const breakdown=[
        ['梗图',item.by_kind.media],
        ['转发',item.by_kind.forward],
        ['链接',item.by_kind.link],
        ['文本',item.by_kind.text],
        ['语义',item.by_kind.semantic],
      ].filter(([,count])=>Number(count)>0)
      return <div key={item.sender_pseudonym} className={subCard}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={item.rank===1?'secondary':'outline'}>#{item.rank}</Badge>
            <span className="text-xs font-medium text-foreground">{display}</span>
            {display!==item.sender_pseudonym&&<code className="text-[11px] text-muted-foreground">{item.sender_pseudonym}</code>}
            <span className="text-xs font-medium text-primary">复读 {item.repeat_count} 次</span>
            {item.total_messages!=null&&<span className="text-xs text-muted-foreground">/ 发言 {item.total_messages} 条</span>}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {item.sample_evidence_ids.length>0&&<Button size="sm" variant="ghost" className="h-7 rounded-full px-2.5 text-xs" onClick={()=>onEvidence(item.sample_evidence_ids)}>查看证据</Button>}
            <Button size="sm" variant="outline" className="h-7 rounded-full px-2.5 text-xs" onClick={()=>onPickBanter(item.sender_pseudonym)}><Wand2 className="size-3"/>选 TA 打趣</Button>
          </div>
        </div>
        <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary/80 transition-all" style={{width:`${ratio}%`}}/></div>
        <div className="flex flex-wrap gap-1.5 pt-0.5">
          {breakdown.map(([label,count])=><span key={String(label)} className={pillTag}>{label} · {count}</span>)}
          {item.short_phrase_repeats>0&&<span className="rounded-full bg-muted/70 px-2.5 py-0.5 text-xs text-muted-foreground">队形短句 · {item.short_phrase_repeats}</span>}
        </div>
      </div>
    })}</div>
  </section>
}

function MemesSection({memes,onEvidence}:{memes:ChatlensMeme[];onEvidence:(ids:string[])=>void}){
  if(memes.length===0)return null
  return <section className={card}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2"><ImageIcon className="size-4 text-primary"/><h3 className="text-sm font-medium">高频梗图与模板变体</h3></div>
      <span className="text-xs text-muted-foreground">{memes.length} 组</span>
    </div>
    <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">{memes.slice(0,12).map(item=>{
      const ids=clusterEvidence(item as unknown as Record<string,unknown>)
      const isTemplate=item.relation==='same_meme_template'
      return <div key={item.cluster_id} className={subCard}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <Badge variant={isTemplate?'outline':'secondary'}>{isTemplate?'同模板改字梗图':'完全相同梗图'}</Badge>
          <span className="text-xs font-medium">{item.reuse_frequency} 次 · {item.unique_sender_count} 位群友</span>
        </div>
        <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
          <span>类型：{item.media_kinds.join(' / ')||'图片'}</span>
          {item.caption_variant_count>1&&<span>· {item.caption_variant_count} 种配文</span>}
        </div>
        {item.first_seen&&<p className="text-xs text-muted-foreground">{timeText(item.first_seen)} 至 {timeText(item.last_seen)}</p>}
        {ids.length>0&&<button type="button" className="text-xs text-primary underline underline-offset-2" onClick={()=>onEvidence(ids)}>查看 {ids.length} 条原始证据</button>}
      </div>
    })}</div>
  </section>
}

function MemberFocusSection({
  report,
  members,
  membersBusy,
  memberLabels,
  focusBusy,
  focusError,
  onUpdateFocus,
  onEvidence,
  onPickBanter,
}:{
  report:ChatlensReport
  members:ChatlensGroupMember[]
  membersBusy:boolean
  memberLabels:Record<string,string>
  focusBusy:boolean
  focusError:string
  onUpdateFocus:(senders:string[])=>Promise<boolean>
  onEvidence:(ids:string[])=>void
  onPickBanter:(sender:string)=>void
}){
  const focus=report.member_focus||null
  const [editing,setEditing]=useState(false)
  const [draft,setDraft]=useState<string[]>([])

  useEffect(()=>{
    setEditing(false)
    setDraft(report.member_focus?.selected_senders||[])
  },[report.run_id])

  const openEditor=()=>{
    setDraft(focus?.selected_senders||[])
    setEditing(true)
  }
  const applyDraft=async(senders:string[])=>{
    const ok=await onUpdateFocus(senders)
    if(ok)setEditing(false)
  }

  const repeaterSet=useMemo(
    ()=>new Set(report.repeaters.map(item=>item.sender_pseudonym)),
    [report.repeaters],
  )

  if(!focus&&!editing){
    return <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Users className="size-4 text-primary"/>
          <h3 className="text-sm font-medium">指定成员重复度聚焦（全群对照）</h3>
        </div>
        <Button size="sm" variant="outline" className="rounded-full text-xs" onClick={openEditor}>
          选择群友聚焦分析
        </Button>
      </div>
      <p className="text-xs text-muted-foreground">
        可在不重跑分析的前提下挑选 1 位或多位群成员，立即基于全群上下文测算各自的复读率、火星来源及所选成员之间的撞车重合度。
      </p>
    </section>
  }

  const maxMemberRepeats=Math.max(1,...(focus?.members||[]).map(item=>item.group_repeat_count))
  const kindLabels:[string,string][]=[['media','梗图'],['forward','转发'],['link','链接'],['text','文本'],['semantic','语义']]

  return <section className={card}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <Users className="size-4 text-primary"/>
        <h3 className="text-sm font-medium">指定成员重复度分析（全群对照）</h3>
        {focus&&<Badge variant="secondary">{focus.summary.selected_member_count} 位成员</Badge>}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" variant="outline" className="h-7 rounded-full px-3 text-xs" disabled={focusBusy} onClick={()=>editing?setEditing(false):openEditor()}>
          {editing?'收起编辑':'调整成员'}
        </Button>
        {focus&&<Button size="sm" variant="ghost" className="h-7 rounded-full px-2.5 text-xs" disabled={focusBusy} onClick={()=>void applyDraft([])}>
          取消聚焦
        </Button>}
      </div>
    </div>

    {editing&&<div className="space-y-2.5 pt-1">
      <MemberPicker members={members} selected={draft} busy={membersBusy} onChange={setDraft}/>
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" className="rounded-full text-xs" disabled={focusBusy} onClick={()=>void applyDraft(draft)}>
          {focusBusy?<Loader size={13}/>:null}应用成员筛选（{draft.length}）
        </Button>
        <Button size="sm" variant="ghost" className="rounded-full text-xs" disabled={focusBusy} onClick={()=>setEditing(false)}>
          取消
        </Button>
      </div>
    </div>}

    {focusError&&<p className="text-xs text-red-600 dark:text-red-300">{focusError}</p>}

    {focus&&<div className="space-y-3">
      <p className="text-xs text-muted-foreground">
        基于全群消息语境判定重复；群友昵称仅用于本机界面展示，导出与云端总结仍使用化名。
      </p>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div className={metricTile}>
          <span className="block text-muted-foreground">所选已分析消息</span>
          <strong className="text-base">{focus.summary.selected_analyzed_messages}</strong>
          <span className="block text-[11px] text-muted-foreground">顶层共 {focus.summary.selected_top_level_messages} 条</span>
        </div>
        <div className={metricTile}>
          <span className="block text-muted-foreground">相对全群重复率</span>
          <strong className="text-base">{percent(focus.summary.group_duplicate_rate)}</strong>
          <span className="block text-[11px] text-muted-foreground">复读 {focus.summary.group_repeat_messages} 次</span>
        </div>
        <div className={metricTile}>
          <span className="block text-muted-foreground">所选成员内部重复</span>
          <strong className="text-base">{focus.summary.selected_member_count>1?percent(focus.summary.internal_duplicate_rate):'单人自复读'}</strong>
          <span className="block text-[11px] text-muted-foreground">内部 {focus.summary.internal_duplicate_messages} 次 · {focus.summary.shared_clusters} 组</span>
        </div>
        <div className={metricTile}>
          <span className="block text-muted-foreground">火星来源拆分</span>
          <strong className="text-sm leading-6">复读他人 {focus.summary.repeated_others_messages} · 内部 {focus.summary.repeated_within_selected_messages}</strong>
          {focus.summary.short_phrase_repeats>0&&<span className="block text-[11px] text-muted-foreground">队形短句 {focus.summary.short_phrase_repeats} 次（另计）</span>}
        </div>
      </div>

      <div className="space-y-2">{focus.members.map(item=>{
        const display=senderName(item.sender_pseudonym,memberLabels)
        const ratio=item.group_repeat_count>0?Math.max(8,Math.round((item.group_repeat_count/maxMemberRepeats)*100)):0
        const breakdown=kindLabels
          .map(([key,label])=>[label,item.by_kind[key]||0] as const)
          .filter(([,count])=>count>0)
        return <div key={item.sender_pseudonym} className={subCard}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs font-medium text-foreground">{display}</span>
              {display!==item.sender_pseudonym&&<code className="text-[11px] text-muted-foreground">{item.sender_pseudonym}</code>}
              <span className="text-xs font-medium text-primary">重复 {item.group_repeat_count} 次</span>
              <span className="text-xs text-muted-foreground">重复率 {percent(item.group_duplicate_rate)} · 发言 {item.total_messages} 条</span>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              {item.sample_evidence_ids.length>0&&<Button size="sm" variant="ghost" className="h-7 rounded-full px-2.5 text-xs" onClick={()=>onEvidence(item.sample_evidence_ids)}>查看证据</Button>}
              {repeaterSet.has(item.sender_pseudonym)&&<Button size="sm" variant="outline" className="h-7 rounded-full px-2.5 text-xs" onClick={()=>onPickBanter(item.sender_pseudonym)}><Wand2 className="size-3"/>选 TA 打趣</Button>}
            </div>
          </div>
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted"><div className="h-full rounded-full bg-primary/80 transition-all" style={{width:`${ratio}%`}}/></div>
          <div className="flex flex-wrap gap-1.5 pt-0.5">
            {item.against_others_repeat_count>0&&<span className={pillTag}>复读群内他人 · {item.against_others_repeat_count}</span>}
            {item.self_repeat_count>0&&<span className={pillTag}>自复读 · {item.self_repeat_count}</span>}
            {focus.summary.selected_member_count>1&&item.with_selected_repeat_count>0&&<span className={pillTag}>撞车所选成员 · {item.with_selected_repeat_count}</span>}
            {breakdown.map(([label,count])=><span key={label} className={pillTag}>{label} · {count}</span>)}
            {item.short_phrase_repeats>0&&<span className="rounded-full bg-muted/70 px-2.5 py-0.5 text-xs text-muted-foreground">队形短句 · {item.short_phrase_repeats}</span>}
          </div>
        </div>
      })}</div>

      {focus.summary.pairwise_skipped&&<p className="text-xs text-muted-foreground">选中成员超过 10 位，暂不计算两两撞车重合。</p>}
      {focus.pairwise_overlap.length>0&&<div className="space-y-2">
        <h4 className="text-xs font-medium text-muted-foreground">选中成员两两撞车重合</h4>
        {focus.summary.pairwise_truncated&&<p className="text-[11px] text-muted-foreground">仅显示前 30 组两两重合。</p>}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-2">{focus.pairwise_overlap.map(pair=>{
          const pairBreakdown=kindLabels
            .map(([key,label])=>[label,pair.by_kind[key]||0] as const)
            .filter(([,count])=>count>0)
          return <div key={`${pair.left_sender}-${pair.right_sender}`} className={subCard}>
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-medium text-foreground">
                {senderName(pair.left_sender,memberLabels)} ↔ {senderName(pair.right_sender,memberLabels)}
              </span>
              <span className="text-primary font-medium">{pair.shared_clusters} 组 · {pair.shared_occurrences} 条</span>
            </div>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap gap-1">{pairBreakdown.map(([label,count])=><span key={label} className={pillTag}>{label} · {count}</span>)}</div>
              {pair.sample_evidence_ids.length>0&&<button type="button" className="text-xs text-primary underline underline-offset-2" onClick={()=>onEvidence(pair.sample_evidence_ids)}>查看证据</button>}
            </div>
          </div>
        })}</div>
      </div>}

      {focus.clusters.length>0&&<div className="space-y-2">
        <h4 className="text-xs font-medium text-muted-foreground">关联重复明细（前 {focus.clusters.length} 组）</h4>
        {focus.summary.clusters_truncated&&<p className="text-[11px] text-muted-foreground">仅显示前 {focus.clusters.length} 组关联重复。</p>}
        <div className="space-y-2">{focus.clusters.map(item=><div key={`${item.kind}-${item.cluster_id}`} className={subCard}>
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge variant={item.scope==='within_selected'?'secondary':'outline'}>
                {item.scope==='within_selected'?'成员内撞车':'复读群内消息'}
              </Badge>
              <span>{typeKindLabels[item.kind]||item.kind}</span>
              <strong>所选 {item.selected_occurrence_count} / 总 {item.occurrence_count} 次</strong>
            </div>
            {item.sample_evidence_ids.length>0&&<button type="button" className="text-xs text-primary underline underline-offset-2" onClick={()=>onEvidence(item.sample_evidence_ids)}>查看证据</button>}
          </div>
          <p className="text-xs text-muted-foreground">
            涉及成员：{item.selected_senders.map(sender=>senderName(sender,memberLabels)).join('、')||'—'}
          </p>
          {item.extra_label&&<p className="text-xs text-muted-foreground break-all">{item.extra_label}</p>}
        </div>)}</div>
      </div>}
    </div>}
  </section>
}

function ReportView({
  report,
  members,
  membersBusy,
  memberLabels,
  focusBusy,
  focusError,
  onUpdateFocus,
  providerReady,
  providerHost,
  banterTab,
  onBanterTabChange,
  banterTarget,
  onBanterTargetChange,
  banterStyle,
  onBanterStyleChange,
  banterBusy,
  banterError,
  banterSectionRef,
  onGenerateBanter,
  onSelectTargetAndBanter,
  onOpenSettings,
  onEvidence,
  onQuotes,
  onExport,
}:{
  report:ChatlensReport
  members:ChatlensGroupMember[]
  membersBusy:boolean
  memberLabels:Record<string,string>
  focusBusy:boolean
  focusError:string
  onUpdateFocus:(senders:string[])=>Promise<boolean>
  providerReady:boolean
  providerHost?:string|null
  banterTab:'objective'|'banter'
  onBanterTabChange:(tab:'objective'|'banter')=>void
  banterTarget:string
  onBanterTargetChange:(target:string)=>void
  banterStyle:string
  onBanterStyleChange:(style:string)=>void
  banterBusy:boolean
  banterError:string
  banterSectionRef:RefObject<HTMLElement|null>
  onGenerateBanter:(style:string,target:string,force:boolean)=>void
  onSelectTargetAndBanter:(sender:string)=>void
  onOpenSettings?:()=>void
  onEvidence:(ids:string[])=>void
  onQuotes:()=>void
  onExport:()=>void
}){
  const repetition=report.repetition
  const rawActivity=report.activity as unknown as {activity?:ChatlensActivity}|ChatlensActivity|null
  const activity=rawActivity&&'activity' in rawActivity&&rawActivity.activity?rawActivity.activity:(rawActivity as ChatlensActivity|null)
  const narrative=report.narrative
  const narrativeStatus=report.sections?.objective_roast
  const styles=report.banter?.styles?.length?report.banter.styles:fallbackBanterStyles
  const targetOptions=[
    {value:'__group__',label:'群整体氛围'},
    ...report.repeaters.map(item=>({
      value:item.sender_pseudonym,
      label:`#${item.rank} ${senderName(item.sender_pseudonym,memberLabels)}（复读 ${item.repeat_count} 次）`,
    })),
  ]
  const currentEntryKey=banterEntryKey(banterTarget,banterStyle)
  const currentEntry=report.banter?.entries?.[currentEntryKey]
  const topics=report.topics?.topics?.length?report.topics.topics:(narrative?.topics||[])
  const semanticItems=[
    ...report.semantic_updates.map(item=>({kind:'update' as const,item})),
    ...report.semantic_conflicts.map(item=>({kind:'conflict' as const,item})),
  ]

  return <div className="space-y-4">
    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div><h3 className="text-sm font-medium">{report.group_name||report.group_id}</h3><p className="text-xs text-muted-foreground mt-1">{timeText(report.time_range.start)} 至 {timeText(report.time_range.end)} · 生成于 {timeText(report.generated_at)}</p></div>
        <div className="flex items-center gap-2"><Badge variant={runVariant(report.run_status)}>{runLabels[report.run_status]||report.run_status}</Badge><Button size="sm" variant="outline" className="rounded-full" onClick={onExport}><Download className="size-3.5"/>导出报告 / 海报</Button></div>
      </div>
      <CoverageView coverage={report.coverage}/>
    </section>

    <section ref={banterSectionRef} className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <Sparkles className="size-4 text-primary"/>
          <h3 className="text-sm font-medium">群聊总结与多风格打趣</h3>
          {narrativeStatus&&<Badge variant="outline" className="text-[11px]">{sectionStatusLabels[narrativeStatus.status]||narrativeStatus.status}</Badge>}
        </div>
        <div className="flex items-center gap-1 rounded-full bg-muted p-1">
          <Button size="sm" variant={banterTab==='objective'?'default':'ghost'} className="h-7 rounded-full px-3 text-xs" onClick={()=>onBanterTabChange('objective')}>客观总结</Button>
          <Button size="sm" variant={banterTab==='banter'?'default':'ghost'} className="h-7 rounded-full px-3 text-xs" onClick={()=>onBanterTabChange('banter')}>趣味打趣</Button>
        </div>
      </div>

      {banterTab==='objective'?<div className="space-y-3">
        {narrative?.objective?<p className="text-sm leading-relaxed text-foreground whitespace-pre-wrap">{narrative.objective}</p>:<div className={subCard}>
          <p className="text-xs text-muted-foreground">
            {narrativeStatus?.status==='disabled'
              ? '本次运行未勾选 LLM 总结阶段。请在“设置”配置 LLM 模型并于分析前勾选“LLM 客观总结与多风格打趣”。'
              : `客观总结当前不可用：${narrativeStatus?.error_type||narrativeStatus?.reason||'无可用内容'}`}
          </p>
          {!providerReady&&onOpenSettings&&<Button size="sm" variant="outline" className="rounded-full text-xs" onClick={onOpenSettings}>前往设置配置 LLM</Button>}
        </div>}
        {narrative?.claims&&narrative.claims.length>0&&<div className="space-y-2">
          <h4 className="text-xs font-medium text-muted-foreground">可核验论断</h4>
          {narrative.claims.map((claim,index)=><div key={`${index}-${claim.fact_ids.join(',')}`} className={subCard}>
            <p className="text-sm leading-relaxed">{claim.text}</p>
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              {claim.fact_ids.length>0&&<span>指标：{claim.fact_ids.join(', ')}</span>}
              {claim.evidence_ids.length>0&&<button type="button" className="text-primary underline underline-offset-2" onClick={()=>onEvidence(claim.evidence_ids)}>查看 {claim.evidence_ids.length} 条证据</button>}
            </div>
          </div>)}
        </div>}
      </div>:<div className="space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs text-muted-foreground">打趣对象</span>
          <PillDropdown
            frosted
            align="end"
            ariaLabel="打趣对象"
            menuClassName="max-w-[300px]"
            value={banterTarget}
            onChange={onBanterTargetChange}
            options={targetOptions}
          />
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
          {styles.map(item=><button
            key={item.id}
            type="button"
            aria-pressed={banterStyle===item.id}
            className="accent-choice"
            onClick={()=>onBanterStyleChange(item.id)}
          ><span>{item.label}</span></button>)}
        </div>
        {currentEntry?.text?<div className="rounded-2xl border border-primary/20 bg-primary/[0.04] p-4 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
            <span>{currentEntry.target_type==='member'&&currentEntry.target_sender?`针对 ${senderName(currentEntry.target_sender,memberLabels)}`:'群聊整体'} · {currentEntry.style_label}</span>
            {currentEntry.model_id&&<span className="font-mono">{currentEntry.model_id}</span>}
          </div>
          <p className="text-sm leading-relaxed whitespace-pre-wrap text-foreground">{currentEntry.text}</p>
          <p className="text-[11px] text-muted-foreground">当前展示的打趣内容会在导出 PNG 总结海报与 HTML 报告时一并写入。</p>
        </div>:<div className={subCard}>
          <p className="text-xs text-muted-foreground">
            {providerReady
              ? '该对象与风格尚未生成打趣。点击下方按钮基于当前分析事实按需生成并缓存在本地。'
              : '尚未配置或未启用 LLM 模型，无法即时生成新风格打趣。请先在“设置 → AI 模型与语义引擎”中配置。'}
          </p>
          {!providerReady&&onOpenSettings&&<Button size="sm" variant="outline" className="rounded-full text-xs" onClick={onOpenSettings}>前往设置配置模型</Button>}
        </div>}
        {banterError&&<p className="text-xs text-red-600 dark:text-red-300">{banterError}</p>}
        <div className="flex flex-wrap items-center gap-2">
          <Button
            size="sm"
            className="rounded-full"
            disabled={banterBusy}
            onClick={()=>void onGenerateBanter(banterStyle,banterTarget,!!currentEntry?.text)}
          >
            {banterBusy?<Loader size={14}/>:currentEntry?.text?<RefreshCw className="size-3.5"/>:<Wand2 className="size-3.5"/>}
            {currentEntry?.text?'换一句重写':'生成此风格打趣'}
          </Button>
          {providerReady&&<span className="text-xs text-muted-foreground">点击将向 {providerHost||'已配置端点'} 发送脱敏统计与概要，不上传原始聊天记录。</span>}
        </div>
      </div>}
    </section>

    <MemberFocusSection
      report={report}
      members={members}
      membersBusy={membersBusy}
      memberLabels={memberLabels}
      focusBusy={focusBusy}
      focusError={focusError}
      onUpdateFocus={onUpdateFocus}
      onEvidence={onEvidence}
      onPickBanter={onSelectTargetAndBanter}
    />

    <RepeatersSection repeaters={report.repeaters} memberLabels={memberLabels} onEvidence={onEvidence} onPickBanter={onSelectTargetAndBanter}/>

    {topics.length>0&&<section className={card}>
      <div className="flex items-center gap-2"><Hash className="size-4 text-primary"/><h3 className="text-sm font-medium">热门话题</h3></div>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">{topics.map((topic,index)=><div key={`${index}-${topic.label}`} className={subCard}>
        <div className="flex items-center justify-between gap-2">
          <span className="text-sm font-medium">{topic.label}</span>
          {'count' in topic&&typeof topic.count==='number'&&<Badge variant="secondary">{topic.count} 条</Badge>}
        </div>
        {topic.evidence_ids?.length>0&&<button type="button" className="text-xs text-primary underline underline-offset-2" onClick={()=>onEvidence(topic.evidence_ids.slice(0,8))}>查看 {topic.evidence_ids.length} 条原始证据</button>}
      </div>)}</div>
    </section>}

    <MemesSection memes={report.memes} onEvidence={onEvidence}/>

    {semanticItems.length>0&&<section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-medium">Jev 语义事件更新与矛盾</h3>
        <span className="text-xs text-muted-foreground">已自动排除于纯复读率之外</span>
      </div>
      <div className="space-y-2">{semanticItems.slice(0,20).map((entry,index)=>{
        const ids=clusterEvidence(entry.item)
        const isConflict=entry.kind==='conflict'
        const reasonText=typeof entry.item.reason==='string'&&entry.item.reason?entry.item.reason:''
        return <div key={`${entry.kind}-${index}`} className={subCard}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <Badge variant={isConflict?'destructive':'secondary'}>{isConflict?'前后信息矛盾':'同事件进展更新'}</Badge>
            {typeof entry.item.similarity==='number'&&<span className="text-xs text-muted-foreground">检索相似度 {entry.item.similarity.toFixed(2)}</span>}
          </div>
          {reasonText&&<p className="text-xs text-muted-foreground">{reasonText}</p>}
          {ids.length>0&&<button type="button" className="text-xs text-primary underline underline-offset-2" onClick={()=>onEvidence(ids)}>查看对比证据（{ids.length} 条）</button>}
        </div>
      })}</div>
    </section>}

    <section className={card}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div><h3 className="text-sm font-medium">引用摘录</h3><p className="text-xs text-muted-foreground mt-1">从本地快照复制的连续原文，不由模型改写；分享导出时按脱敏策略处理。</p></div>
        <Button size="sm" variant="outline" className="rounded-full" onClick={onQuotes}><Quote className="size-3.5"/>选择引用</Button>
      </div>
      {report.selected_quotes.length===0?<p className="text-sm text-muted-foreground">尚未选择引用摘录。可从文本消息中挑选原文，保存后会出现在报告、PNG 海报及 HTML/JSON 导出中。</p>:<div className="space-y-2">
        {report.selected_quotes.map(quote=><blockquote key={quote.evidence_id} className="rounded-xl border-l-2 border-primary/50 bg-muted/25 px-3.5 py-2.5 space-y-1">
          <p className="text-sm whitespace-pre-wrap">{quote.text}</p>
          <footer className="text-xs text-muted-foreground">{senderName(quote.sender_pseudonym,memberLabels)} · {timeText(quote.sent_at)}{quote.truncated?' · 已截断':''}</footer>
        </blockquote>)}
      </div>}
    </section>

    <section className={card}>
      <h3 className="text-sm font-medium">重复与分母</h3>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div className={metricTile}><span className="block text-muted-foreground">可分析顶层消息</span><strong className="text-base">{repetition.overall.analyzed_messages??'—'}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">覆盖率</span><strong className="text-base">{percent(repetition.overall.coverage_ratio)}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">确认重复消息</span><strong className="text-base">{repetition.overall.confirmed_duplicate_messages??0}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">重复率</span><strong className="text-base">{percent(repetition.overall.duplicate_rate)}</strong></div>
      </div>
      <div className="overflow-x-auto"><table className="w-full text-xs">
        <thead className="text-muted-foreground"><tr className="border-b border-border"><th className="text-left py-1.5 font-medium">类型</th><th className="text-right py-1.5 font-medium">可分析</th><th className="text-right py-1.5 font-medium">已分析</th><th className="text-right py-1.5 font-medium">覆盖</th><th className="text-right py-1.5 font-medium">重复出现</th><th className="text-right py-1.5 font-medium">重复率</th></tr></thead>
        <tbody>{Object.values(repetition.by_type).map(metric=><tr key={metric.kind} className="border-b border-border/50 last:border-0">
          <td className="py-1.5">{typeKindLabels[metric.kind]||metric.kind}</td><td className="text-right">{metric.eligible}</td><td className="text-right">{metric.analyzed}</td><td className="text-right">{percent(metric.coverage_ratio)}</td><td className="text-right">{metric.confirmed_duplicate_occurrences}</td><td className="text-right">{percent(metric.duplicate_rate)}</td>
        </tr>)}</tbody>
      </table></div>
      <div className="flex flex-wrap gap-1.5">{Object.entries(repetition.separate_counts).filter(([,value])=>value>0).map(([key,value])=><span key={key} className={pillTag}>{separateCountLabels[key]||key} · {value}</span>)}</div>
    </section>

    {Object.entries(report.duplicate_clusters).some(([,items])=>items.length>0)&&<section className={card}>
      <h3 className="text-sm font-medium">重复聚类明细</h3>
      {Object.entries(report.duplicate_clusters).map(([key,items])=>items.length>0&&<div key={key} className="space-y-2">
        <h4 className="text-xs font-medium text-muted-foreground">{clusterLabels[key]||key} · {items.length} 组</h4>
        {items.map((item,index)=>{
          const ids=clusterEvidence(item)
          const extraLabel=typeof item.canonical_url==='string'&&item.canonical_url
            ? item.canonical_url
            : typeof item.item_count==='number'
              ? `整包含 ${item.item_count} 条转发项`
              : ''
          return <div key={`${key}-${index}`} className={subCard}>
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <span className="font-mono text-muted-foreground">{String(item.cluster_id||'')}</span>
              <span>{String(item.relation||item.content_kind||'')}</span>
              <strong>{clusterCount(item)} 次</strong>
              {typeof item.unique_sender_count==='number'&&<span className="text-muted-foreground">{item.unique_sender_count} 位发送者</span>}
            </div>
            {extraLabel&&<p className="text-xs text-muted-foreground break-all">{extraLabel}</p>}
            {typeof item.first_seen==='string'&&<p className="text-xs text-muted-foreground">{timeText(item.first_seen)} 至 {timeText(typeof item.last_seen==='string'?item.last_seen:null)}</p>}
            {ids.length>0&&<button type="button" className="text-xs text-primary underline underline-offset-2" onClick={()=>onEvidence(ids)}>查看 {ids.length} 条原始证据</button>}
          </div>
        })}
      </div>)}
    </section>}

    {activity&&<section className={card}>
      <h3 className="text-sm font-medium">活跃度</h3>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div className={metricTile}><span className="block text-muted-foreground">活跃天数</span><strong className="text-base">{activity.active_days}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">最忙日期</span><strong className="text-base">{activity.busiest_date?`${activity.busiest_date.date} · ${activity.busiest_date.count}`:'—'}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">最忙小时</span><strong className="text-base">{activity.busiest_hour?`${activity.busiest_hour.hour}:00 · ${activity.busiest_hour.count}`:'—'}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">分析消息</span><strong className="text-base">{activity.messages_analyzed}</strong></div>
      </div>
      {activity.top_senders?.length>0&&<div className="flex flex-wrap gap-1.5">{activity.top_senders.slice(0,6).map(sender=><span key={sender.sender} className={pillTag}>{senderName(sender.sender,memberLabels)} · {sender.count}</span>)}</div>}
      <p className="text-xs text-muted-foreground">媒体消息 {activity.media_messages} · 链接 {activity.link_messages} · 引用 {activity.reply_messages} · 转发 {activity.forward_messages}（子消息 {activity.forward_child_messages}）</p>
    </section>}

    {(report.limitations.length>0||report.diagnostics.length>0)&&<section className={card}>
      <h3 className="text-sm font-medium">限制与诊断</h3>
      {report.limitations.map(item=><p key={item} className="text-xs text-muted-foreground">· {item}</p>)}
      {report.diagnostics.map(item=><p key={item} className="text-xs text-amber-600 dark:text-amber-300">· {item}</p>)}
    </section>}
  </div>
}

export function AnalyticsPage({
  library,
  themeMode='light',
  accent='violet',
  onConnect,
  onImport,
  onOpenOutput,
  onOpenSettings,
  onOverlayChange,
}:{
  library:any
  themeMode?:'light'|'dark'
  accent?:string
  onConnect:()=>void
  onImport:()=>void
  onOpenOutput?:()=>void
  onOpenSettings?:()=>void
  onOverlayChange?:(open:boolean)=>void
}){
  const [groups,setGroups]=useState<ChatlensGroup[]>([])
  const [group,setGroup]=useState('')
  const [members,setMembers]=useState<ChatlensGroupMember[]>([])
  const [membersBusy,setMembersBusy]=useState(false)
  const [focusSenders,setFocusSenders]=useState<string[]>([])
  const [reportMembers,setReportMembers]=useState<ChatlensGroupMember[]>([])
  const [reportMembersBusy,setReportMembersBusy]=useState(false)
  const [focusBusy,setFocusBusy]=useState(false)
  const [focusError,setFocusError]=useState('')
  const [range,setRange]=useState(initialRange)
  const [forward,setForward]=useState(false)
  const [providerStatus,setProviderStatus]=useState<ChatlensProvidersStatus|null>(null)
  const [aiStages,setAiStages]=useState<string[]>([])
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

  const [banterTab,setBanterTab]=useState<'objective'|'banter'>('objective')
  const [banterTarget,setBanterTarget]=useState('__group__')
  const [banterStyle,setBanterStyle]=useState('playful')
  const [banterBusy,setBanterBusy]=useState(false)
  const [banterError,setBanterError]=useState('')
  const banterSectionRef=useRef<HTMLElement|null>(null)

  useEffect(()=>{
    onOverlayChange?.(!!evidence||quoteOpen||exportOpen)
  },[evidence,quoteOpen,exportOpen,onOverlayChange])

  useEffect(()=>()=>{onOverlayChange?.(false)},[onOverlayChange])

  useEffect(()=>{
    let cancelled=false
    setGroups([]);setGroup('');setMembers([]);setFocusSenders([]);setReportMembers([]);setFocusError('')
    setPreview(null);setConsent(false);setRun(null);setReport(null);setRuns([]);setError('')
    setProviderStatus(null);setAiStages([]);setEvidence(null);setQuoteOpen(false);setQuoteCandidates([])
    setQuoteSelection(new Set());setQuoteError('');setExportOpen(false);setBanterError('')
    if(!library||library.demo)return
    void (async()=>{
      try{
        const [groupData,runData,provData]=await Promise.all([
          call('chatlens_groups'),
          call('chatlens_runs',{limit:10}),
          call('chatlens_providers_status').catch(()=>null),
        ])
        if(cancelled)return
        const list:ChatlensGroup[]=groupData.groups||[]
        setGroups(list);setGroup(list[0]?.group_id||'');setRuns(runData.runs||[])
        if(provData){
          setProviderStatus(provData)
          const avail:string[]=provData.available_ai_stages||[]
          setAiStages(prev=>prev.filter(item=>avail.includes(item)))
        }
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
    if(!library||library.demo||!group){
      setMembers([]);setMembersBusy(false)
      return
    }
    let startIso:string|undefined
    let endIso:string|undefined
    if(scopeMode==='range'){
      startIso=toIso(range.start)
      endIso=toIso(range.end,true)
      if(!startIso||!endIso){setMembers([]);setMembersBusy(false);return}
    }else{
      const period=periods.find(item=>item.key===periodKey)
      if(!period){setMembers([]);setMembersBusy(false);return}
      startIso=period.start
      endIso=period.end
    }
    let cancelled=false
    const timer=window.setTimeout(()=>{
      setMembersBusy(true)
      void call('chatlens_group_members',{group_id:group,start:startIso,end:endIso})
        .then(data=>{if(!cancelled)setMembers(data.members||[])})
        .catch(()=>{if(!cancelled)setMembers([])})
        .finally(()=>{if(!cancelled)setMembersBusy(false)})
    },120)
    return()=>{cancelled=true;window.clearTimeout(timer)}
  },[library?.root,library?.wxid,library?.demo,group,scopeMode,range.start,range.end,periods,periodKey])

  useEffect(()=>{
    if(!library||library.demo||!report?.group_id){
      setReportMembers([]);setReportMembersBusy(false)
      return
    }
    let cancelled=false
    setReportMembersBusy(true)
    void call('chatlens_group_members',{
      group_id:report.group_id,
      start:report.time_range?.start||undefined,
      end:report.time_range?.end||undefined,
    })
      .then(data=>{if(!cancelled)setReportMembers(data.members||[])})
      .catch(()=>{if(!cancelled)setReportMembers([])})
      .finally(()=>{if(!cancelled)setReportMembersBusy(false)})
    return()=>{cancelled=true}
  },[library?.root,library?.wxid,library?.demo,report?.run_id,report?.group_id,report?.time_range?.start,report?.time_range?.end])

  const memberLabels=useMemo(()=>{
    const map:Record<string,string>={}
    for(const item of [...members,...reportMembers]){
      if(item.sender_pseudonym&&item.display_name&&!map[item.sender_pseudonym]){
        map[item.sender_pseudonym]=item.display_name
      }
    }
    return map
  },[members,reportMembers])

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
    void call('chatlens_report',{run_id:run.run_id}).then((data:ChatlensReport)=>{
      if(cancelled)return
      setReport(data)
      setFocusError('')
      setBanterError('')
      const activeKey=data.banter?.active_key
      const activeEntry=activeKey?data.banter?.entries?.[activeKey]:null
      if(activeEntry){
        setBanterTarget(activeEntry.target_type==='member'&&activeEntry.target_sender?activeEntry.target_sender:'__group__')
        setBanterStyle(activeEntry.style||'playful')
        setBanterTab('banter')
      }else{
        setBanterTarget('__group__')
        setBanterStyle('playful')
        setBanterTab(data.narrative?.objective?'objective':'banter')
      }
    }).catch(reason=>{if(!cancelled)setError((reason as Error).message)})
    return()=>{cancelled=true}
  },[run?.run_id,run?.status,report?.run_id])

  const availableStages=providerStatus?.available_ai_stages||[]
  const activeAiStages=aiStages.filter(stage=>availableStages.includes(stage))

  const resetPreview=()=>{setPreview(null);setConsent(false)}
  const toggleAiStage=(stageId:string,checked:boolean)=>{
    setAiStages(previous=>checked?(previous.includes(stageId)?previous:[...previous,stageId]):previous.filter(item=>item!==stageId))
    resetPreview()
  }

  const requestPreview=async()=>{
    if(!group)return
    if(scopeMode==='range'&&(!range.start||!range.end))return
    if(scopeMode!=='range'&&!periodKey)return
    setBusy(true);setError('');resetPreview();setRun(null);setReport(null)
    try{
      const options={
        consent:false,
        include_forward_children:forward,
        ai_stages:activeAiStages,
        focus_senders:focusSenders,
      }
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
        options:{
          consent:true,
          include_forward_children:forward,
          ai_stages:preview.consent.requested_ai_stages,
          focus_senders:focusSenders,
        },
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
  const updateReportFocus=async(nextSenders:string[]):Promise<boolean>=>{
    if(!report)return false
    const targetRunId=report.run_id
    setFocusBusy(true);setFocusError('')
    try{
      const data=await call('chatlens_member_focus',{run_id:targetRunId,focus_senders:nextSenders})
      setReport(previous=>previous&&previous.run_id===targetRunId
        ? {...previous,member_focus:data.member_focus||null}
        : previous)
      toast.success(nextSenders.length>0?`已聚焦 ${nextSenders.length} 位成员`:'已取消成员聚焦')
      return true
    }catch(reason){
      const msg=(reason as Error).message
      setFocusError(msg)
      toast.error('更新成员聚焦失败',{description:msg})
      return false
    }finally{setFocusBusy(false)}
  }
  const openRun=(item:ChatlensRun)=>{
    setRun(item);setReport(null);setPreview(null);setConsent(false);setError('');setQuoteOpen(false);setExportOpen(false);setBanterError('');setFocusError('')
  }
  const generateBanter=async(style:string,target:string,force:boolean)=>{
    if(!report)return
    const targetRunId=report.run_id
    setBanterBusy(true);setBanterError('')
    try{
      const data=await call('chatlens_banter_generate',{
        run_id:targetRunId,
        style,
        target_sender:target==='__group__'?null:target,
        force,
      })
      if(data?.banter){
        setReport(previous=>previous&&previous.run_id===targetRunId?{...previous,banter:data.banter}:previous)
      }
      if(!data?.cached){
        toast.success('已生成群聊打趣')
      }
    }catch(reason){
      const msg=(reason as Error).message
      setBanterError(msg)
      toast.error('打趣生成失败',{description:msg})
    }finally{setBanterBusy(false)}
  }
  const selectTargetAndBanter=(sender:string)=>{
    setBanterTab('banter')
    setBanterTarget(sender)
    banterSectionRef.current?.scrollIntoView({behavior:'smooth',block:'nearest'})
    const key=banterEntryKey(sender,banterStyle)
    if(!report?.banter?.entries?.[key]&&providerStatus?.generation?.ready){
      void generateBanter(banterStyle,sender,false)
    }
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
    const targetRunId=run.run_id
    setQuoteBusy(true);setQuoteError('')
    try{
      const data=await call('chatlens_quote_save',{run_id:targetRunId,evidence_ids:evidenceIds})
      setReport(previous=>previous&&previous.run_id===targetRunId?{...previous,selected_quotes:data.quotes||[]}:previous)
      setQuoteOpen(false)
      toast.success('已保存引用摘录')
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

  const groupOptions=groups.length===0
    ? [{value:'',label:'暂无可分析群聊'}]
    : groups.map(item=>({
      value:item.group_id,
      label:item.display_name,
      meta:shortDateText(item.last_active_at),
      keywords:item.group_id,
    }))
  const periodOptions=periods.length===0
    ? [{value:'',label:'加载周期…'}]
    : periods.map(item=>({value:item.key,label:`${item.label}（${timeText(item.start)} 至 ${timeText(item.end)}）`}))

  const activeEntryKey=banterEntryKey(banterTarget,banterStyle)
  const exportBanterKey=(report?.banter?.entries?.[activeEntryKey]?activeEntryKey:report?.banter?.active_key)||null

  if(!library)return <div className="page-shell"><header className="page-heading"><h2>群聊分析</h2></header><section className={card}><h3 className="text-sm font-medium">尚未连接微信归档</h3><p className="text-sm text-muted-foreground">分析只读取已连接的本地归档，不上传聊天记录。请先连接微信或打开已有备份。</p><div className="flex gap-2"><Button className="rounded-full" onClick={onConnect}>连接微信</Button><Button variant="outline" className="rounded-full" onClick={onImport}>打开备份</Button></div></section></div>
  if(library.demo)return <div className="page-shell"><header className="page-heading"><h2>群聊分析</h2></header><section className={card}><h3 className="text-sm font-medium">演示归档暂不支持群聊分析</h3><p className="text-sm text-muted-foreground">演示数据只用于浏览界面。连接微信或打开已有备份后，可选择群聊和日期范围进行本地分析。</p><div className="flex gap-2"><Button className="rounded-full" onClick={onConnect}>连接微信</Button><Button variant="outline" className="rounded-full" onClick={onImport}>打开备份</Button></div></section></div>

  return <div className="page-shell space-y-4">
    <header className="page-heading"><div><h2>群聊分析</h2><p className="text-sm text-muted-foreground mt-1">本地只读分析：支持梗图/整包转发判重、火星群友榜单、按需 AI 总结打趣与高清长图海报导出。</p></div></header>
    {error&&<div className="rounded-2xl border border-red-500/20 bg-red-500/5 px-4 py-3 text-sm text-red-600 dark:text-red-300">{error}</div>}
    <div className="grid gap-4 xl:grid-cols-[340px_minmax(0,1fr)] items-start">
      <div className="space-y-4">
        <section className={card}>
          <div className="flex items-center gap-2"><ChartColumn className="size-4 text-primary"/><h3 className="text-sm font-medium">分析范围</h3></div>
          <div className="space-y-1.5 text-xs text-muted-foreground">
            <div className="flex items-center justify-between gap-2">
              <span>群聊</span>
              {groups.length>0&&<span className="text-[11px]">按微信最近活跃排序</span>}
            </div>
            <SearchableSelect
              fullWidth
              align="start"
              ariaLabel="选择群聊"
              placeholder="选择群聊"
              searchPlaceholder="搜索群聊名称…"
              emptyText="未找到匹配群聊"
              disabled={groups.length===0}
              value={group}
              onChange={value=>{setGroup(value);setFocusSenders([]);resetPreview();setScopeLabel('')}}
              options={groupOptions}
            />
          </div>
          <div className="space-y-1.5">
            <span className="block text-xs text-muted-foreground">时间范围</span>
            <div className="grid grid-cols-3 gap-1 rounded-xl bg-muted/40 p-1">{([['range','自定义'],['week','按周'],['month','按月']] as const).map(([id,label])=><Button key={id} size="sm" variant={scopeMode===id?'default':'ghost'} className="h-7 rounded-lg px-1 text-xs" onClick={()=>{setScopeMode(id);resetPreview();setScopeLabel('')}}>{label}</Button>)}</div>
          </div>
          {scopeMode==='range'?<div className="space-y-1.5 text-xs text-muted-foreground"><span className="block">日期范围</span><DateRangePicker startTime={range.start} endTime={range.end} onChange={(start,end)=>{setRange({start,end});resetPreview();setScopeLabel('')}}/></div>:<div className="space-y-1.5 text-xs text-muted-foreground">
            <span className="block">报告周期</span>
            <PillDropdown
              frosted
              align="start"
              ariaLabel="选择报告周期"
              menuClassName="max-w-[300px]"
              disabled={periods.length===0}
              value={periodKey}
              onChange={value=>{setPeriodKey(value);resetPreview();setScopeLabel('')}}
              options={periodOptions}
            />
          </div>}
          <SelectionCheckbox
            showLabel
            label="包含转发子消息（活跃统计）"
            checked={forward}
            onCheckedChange={checked=>{setForward(checked);resetPreview()}}
          />
          <div className="border-t border-border pt-3 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-foreground">聚焦成员（可选，单选/多选）</span>
              {focusSenders.length>0&&<Badge variant="secondary" className="text-[11px]">已选 {focusSenders.length}</Badge>}
            </div>
            <p className="text-[11px] text-muted-foreground leading-relaxed">
              未选默认统计全群；选中后仍在全群上下文中判重，重点展示所选成员各自的重复度与内部撞车。
            </p>
            <MemberPicker
              members={members}
              selected={focusSenders}
              busy={membersBusy}
              onChange={next=>{setFocusSenders(next);resetPreview()}}
            />
          </div>
          <div className="border-t border-border pt-3 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <span className="text-xs font-medium text-foreground">AI 增强阶段（可选）</span>
              {onOpenSettings&&<button type="button" className="text-xs text-primary hover:underline" onClick={onOpenSettings}>模型设置</button>}
            </div>
            <div className="space-y-2">{aiStageOptions.map(stage=>{
              const available=availableStages.includes(stage.id)
              return <div key={stage.id} className="space-y-0.5">
                <SelectionCheckbox
                  showLabel
                  disabled={!available}
                  title={available?stage.desc:'请先在“设置 → AI 模型与语义引擎”中启用对应模型'}
                  label={stage.label}
                  checked={activeAiStages.includes(stage.id)}
                  onCheckedChange={checked=>toggleAiStage(stage.id,checked)}
                />
                <p className="pl-6 text-[11px] text-muted-foreground">{available?stage.desc:'需在设置中配置并启用对应模型'}</p>
              </div>
            })}</div>
          </div>
          <Button className="rounded-full w-full" disabled={busy||!group||(scopeMode==='range'?!range.start||!range.end:!periodKey)} onClick={()=>void requestPreview()}>{busy?<Loader size={14}/>:<ListChecks className="size-4"/>}预览覆盖范围</Button>
          <p className="text-xs text-muted-foreground">媒体缺失或未请求会显式计入覆盖，不会被当作不重复。</p>
        </section>
        <section className={card}>
          <div className="flex items-center gap-2"><Clock className="size-4 text-muted-foreground"/><h3 className="text-sm font-medium">最近分析</h3></div>
          {runs.length===0?<p className="text-xs text-muted-foreground">暂无分析记录</p>:<div className="space-y-1">{runs.map(item=><button key={item.run_id} type="button" className="w-full rounded-xl px-2.5 py-2 text-left text-xs transition-colors hover:bg-accent" onClick={()=>openRun(item)}>
            <span className="flex items-center justify-between gap-2"><span className="truncate font-medium">{groups.find(entry=>entry.group_id===item.group_id)?.display_name||item.group_id}</span><Badge variant={runVariant(item.status)}>{runLabels[item.status]||item.status}</Badge></span>
            <span className="text-muted-foreground">{timeText(item.created_at)}</span>
          </button>)}</div>}
        </section>
      </div>
      <div className="space-y-4 min-w-0">
        {preview&&<PreviewView preview={preview} consent={consent} scopeLabel={scopeLabel} onConsent={setConsent} onStart={()=>void start()} busy={busy}/>}
        {run&&<RunView run={run} onCancel={()=>void cancel()} busy={busy}/>}
        {report&&<ReportView
          report={report}
          members={reportMembers.length>0||report.group_id!==group?reportMembers:members}
          membersBusy={reportMembersBusy}
          memberLabels={memberLabels}
          focusBusy={focusBusy}
          focusError={focusError}
          onUpdateFocus={updateReportFocus}
          providerReady={!!providerStatus?.generation?.ready}
          providerHost={providerStatus?.generation?.endpoint_host||null}
          banterTab={banterTab}
          onBanterTabChange={setBanterTab}
          banterTarget={banterTarget}
          onBanterTargetChange={setBanterTarget}
          banterStyle={banterStyle}
          onBanterStyleChange={setBanterStyle}
          banterBusy={banterBusy}
          banterError={banterError}
          banterSectionRef={banterSectionRef}
          onGenerateBanter={(style,target,force)=>void generateBanter(style,target,force)}
          onSelectTargetAndBanter={selectTargetAndBanter}
          onOpenSettings={onOpenSettings}
          onEvidence={ids=>void openEvidence(ids)}
          onQuotes={()=>void openQuotes()}
          onExport={()=>setExportOpen(true)}
        />}
        {!preview&&!run&&!report&&<section className={card}><h3 className="text-sm font-medium">选择群聊和日期范围</h3><p className="text-sm text-muted-foreground">预览会显示消息与媒体覆盖、数据类别、模型调用预算与本机去向；确认后才开始分析。结果包含重复率分母、复读群友榜与证据回溯。</p></section>}
        {!run&&!report&&!preview&&groups.length===0&&<section className={card}><div className="flex items-center gap-2 text-sm"><XCircle className="size-4 text-amber-500"/><span>当前归档没有可分析的群聊。</span></div></section>}
      </div>
    </div>
    <Dialog open={!!evidence} onOpenChange={open=>{if(!open)setEvidence(null)}}>
      <DialogContent frosted className="max-w-2xl p-6">
        <DialogTitle>原始证据</DialogTitle>
        <DialogDescription>来自本地快照的只读上下文；当前为脱敏视图，未上传任何内容。</DialogDescription>
        <div className="mt-4 max-h-[60vh] space-y-3 overflow-auto">
          {evidence?.map(record=><div key={record.evidence_id} className="rounded-xl border border-border bg-muted/25 p-3 text-sm space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground"><span>{senderName(record.sender_pseudonym,memberLabels)} · {record.kind}</span><span>{timeText(record.sent_at)}</span></div>
            {record.context_before.map(item=><p key={item.evidence_id} className="text-xs text-muted-foreground">{senderName(item.sender_pseudonym,memberLabels)}：{item.text||'[无文本]'}</p>)}
            <p className={record.found?'':'italic text-muted-foreground'}>{record.text||'[无文本内容]'}</p>
            {record.context_after.map(item=><p key={item.evidence_id} className="text-xs text-muted-foreground">{senderName(item.sender_pseudonym,memberLabels)}：{item.text||'[无文本]'}</p>)}
            {record.media_refs.length>0&&<p className="text-xs text-muted-foreground">媒体：{record.media_refs.map(ref=>String(ref.status||ref.kind||'')).join('、')}</p>}
          </div>)}
        </div>
      </DialogContent>
    </Dialog>
    <Dialog open={quoteOpen} onOpenChange={open=>{if(!open)setQuoteOpen(false)}}>
      <DialogContent frosted className="max-w-2xl p-6">
        <DialogTitle>选择原文引用</DialogTitle>
        <DialogDescription>仅从本地快照复制连续原文，不由模型改写；最多 50 条，导出默认脱敏。</DialogDescription>
        {quoteError&&<p className="mt-3 text-sm text-red-600 dark:text-red-300">{quoteError}</p>}
        <div className="mt-4 max-h-[55vh] space-y-2 overflow-auto">
          {quoteCandidates.length===0?<p className="text-sm text-muted-foreground">当前分析没有可用的文本引用。</p>:quoteCandidates.map(quote=><div key={quote.evidence_id} className="flex items-start gap-2.5 rounded-xl border border-border bg-muted/25 p-3">
            <div className="pt-0.5"><SelectionCheckbox checked={quoteSelection.has(quote.evidence_id)} label={quote.evidence_id} onCheckedChange={()=>toggleQuote(quote.evidence_id)}/></div>
            <div className="min-w-0 flex-1 space-y-1 cursor-pointer" onClick={()=>toggleQuote(quote.evidence_id)}>
              <span className="block text-sm whitespace-pre-wrap">{quote.text}</span>
              <span className="block text-xs text-muted-foreground">{senderName(quote.sender_pseudonym,memberLabels)} · {timeText(quote.sent_at)}{quote.truncated?' · 已截断':''}</span>
            </div>
          </div>)}
        </div>
        <div className="mt-4 flex items-center justify-between gap-2">
          <Button variant="ghost" className="rounded-full" disabled={quoteBusy} onClick={()=>void saveQuotes([])}>清空</Button>
          <div className="flex gap-2"><Button variant="outline" className="rounded-full" onClick={()=>setQuoteOpen(false)}>取消</Button><Button className="rounded-full" disabled={quoteBusy} onClick={()=>void saveQuotes([...quoteSelection])}>{quoteBusy&&<Loader size={14}/>}保存 {quoteSelection.size} 条</Button></div>
        </div>
      </DialogContent>
    </Dialog>
    <ExportReportDialog
      open={exportOpen}
      onOpenChange={setExportOpen}
      runId={report?.run_id||run?.run_id||''}
      themeMode={themeMode}
      accent={accent}
      banterKey={exportBanterKey}
      onOpenOutput={onOpenOutput}
    />
  </div>
}
