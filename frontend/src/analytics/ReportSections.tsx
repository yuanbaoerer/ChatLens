import {type RefObject,useEffect,useMemo,useRef,useState} from 'react'
import {AlertTriangle,Download,Flame,Hash,Image as ImageIcon,Quote,RefreshCw,Sparkles,Users,Wand2} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {Button} from '@/components/ui/button'
import {Loader} from '@/components/ui/loader'
import {PillDropdown} from '@/components/ui/pill-dropdown'
import type {
  ChatlensGroupMember,
  ChatlensMediaPreview,
  ChatlensMeme,
  ChatlensRepeater,
  ChatlensReport,
} from '@/types/chatlens'
import {call} from '../native'
import {MemberPicker} from './MemberPicker'
import {CoverageView} from './PreviewSection'
import {
  banterEntryKey,
  card,
  clusterCount,
  clusterEvidence,
  clusterLabels,
  fallbackBanterStyles,
  metricTile,
  percent,
  pillTag,
  resolveChatlensActivity,
  runLabels,
  runVariant,
  sectionStatusLabels,
  senderName,
  separateCountLabels,
  subCard,
  timeText,
  typeKindLabels,
} from './helpers'

const CLUSTER_PREVIEW_LIMIT=20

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

type MemePreviewState=
  |{status:'loading'}
  |{status:'ready';dataUrl:string;width:number|null;height:number|null}
  |{status:'unavailable';reason:string|null}

function MemesSection({runId,memes,onEvidence}:{runId:string;memes:ChatlensMeme[];onEvidence:(ids:string[])=>void}){
  const visibleMemes=useMemo(()=>memes.slice(0,12),[memes])
  const [previews,setPreviews]=useState<Record<string,MemePreviewState>>({})
  const fetchedRef=useRef<Set<string>>(new Set())
  const mountedRef=useRef(true)
  const activeRunIdRef=useRef(runId)
  activeRunIdRef.current=runId

  useEffect(()=>{
    mountedRef.current=true
    return()=>{mountedRef.current=false}
  },[])

  useEffect(()=>{
    fetchedRef.current.clear()
    setPreviews({})
  },[runId])

  useEffect(()=>{
    if(!runId||visibleMemes.length===0)return
    for(const item of visibleMemes){
      if(!item.thumbnail_relative_path||!item.representative_evidence_id)continue
      const evidenceId=item.representative_evidence_id
      const cacheKey=`${runId}:${evidenceId}`
      if(fetchedRef.current.has(cacheKey))continue
      fetchedRef.current.add(cacheKey)
      setPreviews(prev=>({...prev,[cacheKey]:{status:'loading'}}))
      void call('chatlens_media_preview',{run_id:runId,evidence_id:evidenceId})
        .then((res:ChatlensMediaPreview|undefined)=>{
          if(!mountedRef.current||activeRunIdRef.current!==runId)return
          if(res&&res.available&&res.data_url){
            setPreviews(prev=>({
              ...prev,
              [cacheKey]:{
                status:'ready',
                dataUrl:res.data_url as string,
                width:res.width??null,
                height:res.height??null,
              },
            }))
          }else{
            setPreviews(prev=>({
              ...prev,
              [cacheKey]:{status:'unavailable',reason:res?.reason??null},
            }))
          }
        })
        .catch(()=>{
          if(!mountedRef.current||activeRunIdRef.current!==runId)return
          setPreviews(prev=>({
            ...prev,
            [cacheKey]:{status:'unavailable',reason:'fetch_failed'},
          }))
        })
    }
  },[runId,visibleMemes])

  if(memes.length===0)return null
  return <section className={card}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2"><ImageIcon className="size-4 text-primary"/><h3 className="text-sm font-medium">高频梗图与模板变体</h3></div>
      <span className="text-xs text-muted-foreground">{memes.length} 组</span>
    </div>
    <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">{visibleMemes.map(item=>{
      const ids=clusterEvidence(item as unknown as Record<string,unknown>)
      const isTemplate=item.relation==='same_meme_template'
      const showSlot=Boolean(item.thumbnail_relative_path||item.representative_evidence_id)
      const cacheKey=item.representative_evidence_id?`${runId}:${item.representative_evidence_id}`:''
      const preview=cacheKey?previews[cacheKey]:undefined
      return <div key={item.cluster_id} className={subCard}>
        <div className="flex items-start gap-3">
          {showSlot&&<div className="flex h-16 w-16 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-border bg-muted/40">
            {preview?.status==='ready'
              ? <img src={preview.dataUrl} alt={isTemplate?'同模板梗图缩略图':'高频梗图缩略图'} className="h-full w-full object-cover"/>
              : preview?.status==='loading'
                ? <Loader size={14}/>
                : <div className="flex flex-col items-center justify-center gap-0.5 text-[10px] text-muted-foreground" aria-label="暂无本地缩略图"><ImageIcon className="size-4 opacity-60"/><span>无预览</span></div>}
          </div>}
          <div className="min-w-0 flex-1 space-y-1.5">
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
        </div>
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

    {focusError&&<p role="alert" className="text-xs text-red-600 dark:text-red-300">{focusError}</p>}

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

function DuplicateClustersSection({
  runId,
  duplicateClusters,
  onEvidence,
}:{
  runId:string
  duplicateClusters:Record<string,Record<string,unknown>[]>
  onEvidence:(ids:string[])=>void
}){
  const [expanded,setExpanded]=useState<Record<string,boolean>>({})

  useEffect(()=>{
    setExpanded({})
  },[runId])

  const entries=Object.entries(duplicateClusters).filter(([,items])=>items.length>0)
  if(entries.length===0)return null

  return <section className={card}>
    <h3 className="text-sm font-medium">重复聚类明细</h3>
    {entries.map(([key,items])=>{
      const isExpanded=!!expanded[key]
      const visibleItems=isExpanded?items:items.slice(0,CLUSTER_PREVIEW_LIMIT)
      return <div key={key} className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <h4 className="text-xs font-medium text-muted-foreground">{clusterLabels[key]||key} · {items.length} 组</h4>
          {items.length>CLUSTER_PREVIEW_LIMIT&&<button
            type="button"
            className="text-xs text-primary hover:underline"
            onClick={()=>setExpanded(prev=>({...prev,[key]:!prev[key]}))}
          >
            {isExpanded?'收起':`展开全部 (${items.length})`}
          </button>}
        </div>
        {visibleItems.map((item,index)=>{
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
      </div>
    })}
  </section>
}

const REVIEW_PREVIEW_LIMIT=10
const WEEKDAY_LABELS=['周一','周二','周三','周四','周五','周六','周日']

const reviewRelationLabels:Record<string,string>={
  near_duplicate:'近似图片候选',
  same_meme_template:'同模板改字候选',
  uncertain:'不确定候选',
  review_required:'需复核聚类',
}

const reviewReasonLabels:Record<string,string>={
  caption_changed:'配文不同',
  aspect_changed:'比例差异较大',
  duration_changed:'时长差异较大',
  high_ambiguity:'语义歧义',
  weak_evidence:'证据不足',
  mixed_signals:'信号冲突',
}

interface ReviewDisplayItem{
  key:string
  sourceLabel:string
  relationLabel:string
  similarityText:string|null
  reasonText:string|null
  evidenceIds:string[]
}

function formatReviewReason(item:Record<string,unknown>):string|null{
  if(Array.isArray(item.review_reasons)&&item.review_reasons.length>0){
    return item.review_reasons.map(reason=>reviewReasonLabels[String(reason)]||String(reason)).join('、')
  }
  if(typeof item.reason==='string'&&item.reason.trim()){
    return reviewReasonLabels[item.reason]||item.reason
  }
  return null
}

function formatSimilarity(item:Record<string,unknown>):string|null{
  const value=typeof item.similarity==='number'
    ? item.similarity
    : typeof item.score==='number'
      ? item.score
      : null
  if(value===null||!Number.isFinite(value))return null
  return `相似度 ${value.toFixed(2)}`
}

function PendingReviewSection({
  runId,
  mediaNearCandidates,
  uncertainItems,
  onEvidence,
}:{
  runId:string
  mediaNearCandidates:Record<string,unknown>[]
  uncertainItems:Record<string,Record<string,unknown>[]>
  onEvidence:(ids:string[])=>void
}){
  const [collapsed,setCollapsed]=useState(false)
  const [showAll,setShowAll]=useState(false)

  useEffect(()=>{
    setCollapsed(false)
    setShowAll(false)
  },[runId])

  const items=useMemo(()=>{
    const list:ReviewDisplayItem[]=[]
    const seenKeys=new Set<string>()
    const pushItem=(
      raw:Record<string,unknown>,
      sourceLabel:string,
      defaultRelation:string,
      fallbackPrefix:string,
      index:number,
    )=>{
      const evidenceIds=clusterEvidence(raw)
      const explicitId=typeof raw.candidate_id==='string'&&raw.candidate_id
        ? raw.candidate_id
        : typeof raw.cluster_id==='string'&&raw.cluster_id
          ? `${fallbackPrefix}:${raw.cluster_id}`
          : ''
      const dedupKey=explicitId||`${fallbackPrefix}:${evidenceIds.join(',')||index}`
      if(seenKeys.has(dedupKey))return
      seenKeys.add(dedupKey)
      const rawRelation=typeof raw.relation==='string'&&raw.relation?raw.relation:defaultRelation
      list.push({
        key:dedupKey,
        sourceLabel,
        relationLabel:reviewRelationLabels[rawRelation]||rawRelation,
        similarityText:formatSimilarity(raw),
        reasonText:formatReviewReason(raw),
        evidenceIds,
      })
    }

    mediaNearCandidates.forEach((item,idx)=>pushItem(item,'图片近似','near_duplicate','media',idx))
    ;(uncertainItems?.media_near||[]).forEach((item,idx)=>pushItem(item,'图片待定','uncertain','media',idx))
    ;(uncertainItems?.semantic||[]).forEach((item,idx)=>pushItem(item,'语义待定','uncertain','semantic',idx))
    ;(uncertainItems?.review_required_clusters||[]).forEach((item,idx)=>pushItem(item,'聚类复核','review_required','review_cluster',idx))
    return list
  },[mediaNearCandidates,uncertainItems])

  if(items.length===0)return null
  const visibleItems=showAll?items:items.slice(0,REVIEW_PREVIEW_LIMIT)

  return <section className={card}>
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        <AlertTriangle className="size-4 text-amber-500"/>
        <h3 className="text-sm font-medium">待复核：近重复与不确定项</h3>
        <Badge variant="outline">{items.length} 项</Badge>
      </div>
      <Button
        type="button"
        size="sm"
        variant="ghost"
        className="h-7 rounded-full px-2.5 text-xs"
        onClick={()=>setCollapsed(prev=>!prev)}
      >
        {collapsed?'展开列表':'收起列表'}
      </Button>
    </div>
    {!collapsed&&<div className="space-y-2">
      {visibleItems.map(item=><div key={item.key} className={subCard}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <Badge variant="secondary">{item.relationLabel}</Badge>
            <span className="text-muted-foreground">{item.sourceLabel}</span>
            {item.similarityText&&<span className="font-medium text-foreground tabular-nums">{item.similarityText}</span>}
            {item.reasonText&&<span className="text-muted-foreground">原因：{item.reasonText}</span>}
          </div>
          {item.evidenceIds.length>0&&<Button
            type="button"
            size="sm"
            variant="ghost"
            className="h-7 rounded-full px-2.5 text-xs"
            onClick={()=>onEvidence(item.evidenceIds)}
          >
            查看证据
          </Button>}
        </div>
      </div>)}
      {items.length>REVIEW_PREVIEW_LIMIT&&<button
        type="button"
        className="text-xs text-primary hover:underline"
        onClick={()=>setShowAll(prev=>!prev)}
      >
        {showAll?'收起':`展开全部 (${items.length})`}
      </button>}
    </div>}
  </section>
}

export function ReportView({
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
  const activity=resolveChatlensActivity(report.activity)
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
  const hourDistribution=Array.isArray(activity?.hour_distribution)&&activity.hour_distribution.length===24
    ? activity.hour_distribution
    : null
  const hasHourData=Boolean(hourDistribution&&hourDistribution.some(count=>count>0))
  const maxHourCount=hasHourData&&hourDistribution?Math.max(1,...hourDistribution):1
  const weekdayDistribution=Array.isArray(activity?.weekday_distribution)&&activity.weekday_distribution.length===7
    ? activity.weekday_distribution
    : null
  const hasWeekdayData=Boolean(weekdayDistribution&&weekdayDistribution.some(count=>count>0))
  const maxWeekdayCount=hasWeekdayData&&weekdayDistribution?Math.max(1,...weekdayDistribution):1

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
        {banterError&&<p role="alert" className="text-xs text-red-600 dark:text-red-300">{banterError}</p>}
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

    <MemesSection runId={report.run_id} memes={report.memes} onEvidence={onEvidence}/>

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

    <PendingReviewSection
      runId={report.run_id}
      mediaNearCandidates={report.media_near_candidates}
      uncertainItems={report.uncertain_items}
      onEvidence={onEvidence}
    />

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

    <DuplicateClustersSection runId={report.run_id} duplicateClusters={report.duplicate_clusters} onEvidence={onEvidence}/>

    {activity&&<section className={card}>
      <h3 className="text-sm font-medium">活跃度</h3>
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
        <div className={metricTile}><span className="block text-muted-foreground">活跃天数</span><strong className="text-base">{activity.active_days}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">最忙日期</span><strong className="text-base">{activity.busiest_date?`${activity.busiest_date.date} · ${activity.busiest_date.count}`:'—'}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">最忙小时</span><strong className="text-base">{activity.busiest_hour?`${activity.busiest_hour.hour}:00 · ${activity.busiest_hour.count}`:'—'}</strong></div>
        <div className={metricTile}><span className="block text-muted-foreground">分析消息</span><strong className="text-base">{activity.messages_analyzed}</strong></div>
      </div>
      {(hasHourData||hasWeekdayData)&&<div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
        {hasHourData&&hourDistribution&&<div className="space-y-2 rounded-xl border border-border bg-muted/20 p-3" style={{borderColor:'var(--border)'}}>
          <div className="flex items-center justify-between text-xs">
            <span className="font-medium text-foreground">24 小时发言分布</span>
            <span className="text-muted-foreground">0–23 时</span>
          </div>
          <div
            role="list"
            aria-label="24 小时发言分布"
            className="items-end gap-1 h-20 pt-2"
            style={{display:'grid',gridTemplateColumns:'repeat(24, minmax(0, 1fr))'}}
          >
            {hourDistribution.map((count,hour)=>{
              const pct=count>0?Math.max(8,Math.round((count/maxHourCount)*100)):0
              return <div
                key={hour}
                role="listitem"
                aria-label={`${hour}时 ${count} 条`}
                title={`${hour}时：${count} 条`}
                className="flex h-full flex-col items-center justify-end"
              >
                <div
                  className="w-full rounded-t-sm transition-all"
                  style={{
                    height:count>0?`${pct}%`:'2px',
                    backgroundColor:count>0?'var(--primary)':'var(--muted)',
                  }}
                />
              </div>
            })}
          </div>
          <div className="flex justify-between text-[10px] text-muted-foreground tabular-nums">
            <span>0时</span><span>6时</span><span>12时</span><span>18时</span><span>23时</span>
          </div>
        </div>}
        {hasWeekdayData&&weekdayDistribution&&<div className="space-y-2 rounded-xl border border-border bg-muted/20 p-3" style={{borderColor:'var(--border)'}}>
          <span className="block text-xs font-medium text-foreground">星期发言分布</span>
          <div role="list" aria-label="星期发言分布" className="space-y-1.5">
            {weekdayDistribution.map((count,idx)=>{
              const label=WEEKDAY_LABELS[idx]||`周${idx+1}`
              const pct=count>0?Math.max(6,Math.round((count/maxWeekdayCount)*100)):0
              return <div
                key={label}
                role="listitem"
                aria-label={`${label} ${count} 条`}
                className="grid grid-cols-[2.5rem_1fr_3rem] items-center gap-2 text-xs"
              >
                <span className="text-muted-foreground">{label}</span>
                <div className="h-2 overflow-hidden rounded-full" style={{backgroundColor:'var(--muted)'}}>
                  <div
                    className="h-full rounded-full transition-all"
                    style={{
                      width:`${pct}%`,
                      backgroundColor:count>0?'var(--primary)':'transparent',
                    }}
                  />
                </div>
                <span className="text-right tabular-nums text-muted-foreground">{count}</span>
              </div>
            })}
          </div>
        </div>}
      </div>}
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
