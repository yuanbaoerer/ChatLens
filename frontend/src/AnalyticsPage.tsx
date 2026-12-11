import {useCallback,useEffect,useMemo,useRef,useState} from 'react'
import {ChartColumn,Clock,ListChecks,Trash2,X,XCircle} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import {Button} from '@/components/ui/button'
import {DateRangePicker} from '@/components/ui/date-range-picker'
import {Loader} from '@/components/ui/loader'
import {PillDropdown} from '@/components/ui/pill-dropdown'
import {toast} from '@/components/ui/toast'
import type {
  ChatlensEvidenceRecord,
  ChatlensGroup,
  ChatlensGroupMember,
  ChatlensPeriod,
  ChatlensPeriodPreview,
  ChatlensPreview,
  ChatlensProvidersStatus,
  ChatlensQuote,
  ChatlensReport,
  ChatlensRun,
} from '@/types/chatlens'
import {ExportReportDialog} from './ExportReportDialog'
import {SearchableSelect} from './SearchableSelect'
import {call} from './native'
import {useGroupMembers} from './useGroupMembers'
import {useVisibleInterval} from './useVisibleInterval'
import {EvidenceDialog,QuoteDialog} from './analytics/EvidenceAndQuoteDialogs'
import {MemberPicker} from './analytics/MemberPicker'
import {PreviewView,RunView} from './analytics/PreviewSection'
import {ReportView} from './analytics/ReportSections'
import {
  aiStageOptions,
  banterEntryKey,
  card,
  initialRange,
  isTerminal,
  runLabels,
  runVariant,
  shortDateText,
  timeText,
  toIso,
} from './analytics/helpers'

const PERIOD_WINDOW_DAYS=180
const PERIOD_WINDOW_MS=PERIOD_WINDOW_DAYS*86400000

function mergeAndSortPeriods(existing:ChatlensPeriod[],incoming:ChatlensPeriod[]):ChatlensPeriod[]{
  const byKey=new Map<string,ChatlensPeriod>()
  for(const item of existing)byKey.set(item.key,item)
  for(const item of incoming)byKey.set(item.key,item)
  return Array.from(byKey.values()).sort((a,b)=>{
    const diff=Date.parse(b.start)-Date.parse(a.start)
    if(Number.isFinite(diff)&&diff!==0)return diff
    return b.key.localeCompare(a.key)
  })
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

  const [activeRun,setActiveRun]=useState<ChatlensRun|null>(null)
  const [viewedRun,setViewedRun]=useState<ChatlensRun|null>(null)
  const [runs,setRuns]=useState<ChatlensRun[]>([])
  const [pollStopped,setPollStopped]=useState(false)
  const [pollError,setPollError]=useState('')

  const [report,setReport]=useState<ChatlensReport|null>(null)
  const [reportLoading,setReportLoading]=useState(false)
  const [reportError,setReportError]=useState('')

  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const [confirmDeleteRunId,setConfirmDeleteRunId]=useState<string|null>(null)
  const [deletingRunId,setDeletingRunId]=useState<string|null>(null)

  const [evidenceOpen,setEvidenceOpen]=useState(false)
  const [evidenceLoading,setEvidenceLoading]=useState(false)
  const [evidenceError,setEvidenceError]=useState('')
  const [evidence,setEvidence]=useState<ChatlensEvidenceRecord[]>([])

  const [scopeMode,setScopeMode]=useState<'range'|'week'|'month'>('range')
  const [periods,setPeriods]=useState<ChatlensPeriod[]>([])
  const [periodKey,setPeriodKey]=useState('')
  const [periodCursorEnd,setPeriodCursorEnd]=useState<string|null>(null)
  const [periodsLoading,setPeriodsLoading]=useState(false)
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

  const mountedRef=useRef(true)
  const activeRunIdRef=useRef<string|null>(null)
  const viewedRunIdRef=useRef<string|null>(null)
  const pollFailuresRef=useRef(0)
  const pollInFlightRef=useRef(false)
  const reportFetchSeqRef=useRef(0)
  const evidenceSeqRef=useRef(0)
  const periodsSeqRef=useRef(0)

  activeRunIdRef.current=activeRun?.run_id??null
  viewedRunIdRef.current=viewedRun?.run_id??null

  useEffect(()=>{
    mountedRef.current=true
    return()=>{mountedRef.current=false}
  },[])

  useEffect(()=>{
    onOverlayChange?.(evidenceOpen||quoteOpen||exportOpen)
  },[evidenceOpen,quoteOpen,exportOpen,onOverlayChange])

  useEffect(()=>()=>{onOverlayChange?.(false)},[onOverlayChange])

  useEffect(()=>{
    let cancelled=false
    setGroups([]);setGroup('');setFocusSenders([]);setReportMembers([]);setFocusError('')
    setPreview(null);setConsent(false)
    setActiveRun(null);setViewedRun(null);setRuns([])
    pollFailuresRef.current=0;setPollStopped(false);setPollError('')
    setReport(null);setReportLoading(false);setReportError('')
    setError('');setConfirmDeleteRunId(null);setDeletingRunId(null)
    setProviderStatus(null);setAiStages([])
    setEvidenceOpen(false);setEvidenceLoading(false);setEvidenceError('');setEvidence([])
    setQuoteOpen(false);setQuoteCandidates([]);setQuoteSelection(new Set());setQuoteError('')
    setExportOpen(false);setBanterError('')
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
        const initialRuns:ChatlensRun[]=runData.runs||[]
        setGroups(list);setGroup(list[0]?.group_id||'');setRuns(initialRuns)
        const inFlight=initialRuns.find(item=>!isTerminal(item.status))
        if(inFlight)setActiveRun(inFlight)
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
    const seq=++periodsSeqRef.current
    setPeriods([]);setPeriodKey('');setPeriodCursorEnd(null);setPeriodsLoading(false)
    if(scopeMode==='range'||!library||library.demo)return
    let cancelled=false
    const end=new Date(Date.now()+86400000)
    const start=new Date(end.getTime()-PERIOD_WINDOW_MS)
    const startIso=start.toISOString()
    const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone||'Asia/Shanghai'
    setPeriodsLoading(true)
    void call('chatlens_periods',{
      kind:scopeMode,start:startIso,end:end.toISOString(),
      timezone_name:timezone,utc_offset_minutes:-new Date().getTimezoneOffset(),limit:40,
    }).then(data=>{
      if(cancelled||periodsSeqRef.current!==seq)return
      const list=mergeAndSortPeriods([],data.periods||[])
      setPeriods(list)
      setPeriodKey(list[0]?.key||'')
      setPeriodCursorEnd(startIso)
    }).catch(reason=>{
      if(!cancelled&&periodsSeqRef.current===seq)setError((reason as Error).message)
    }).finally(()=>{
      if(!cancelled&&periodsSeqRef.current===seq)setPeriodsLoading(false)
    })
    return()=>{cancelled=true}
  },[scopeMode,library?.root,library?.demo])

  const loadOlderPeriods=async()=>{
    if(scopeMode==='range'||!library||library.demo||periodsLoading)return
    const seq=++periodsSeqRef.current
    const endIso=periodCursorEnd??new Date(Date.now()+86400000-PERIOD_WINDOW_MS).toISOString()
    const endMs=Date.parse(endIso)
    const startIso=new Date((Number.isFinite(endMs)?endMs:Date.now())-PERIOD_WINDOW_MS).toISOString()
    const timezone=Intl.DateTimeFormat().resolvedOptions().timeZone||'Asia/Shanghai'
    setPeriodsLoading(true)
    setError('')
    try{
      const data=await call('chatlens_periods',{
        kind:scopeMode,start:startIso,end:endIso,
        timezone_name:timezone,utc_offset_minutes:-new Date().getTimezoneOffset(),limit:40,
      })
      if(!mountedRef.current||periodsSeqRef.current!==seq)return
      const incoming:ChatlensPeriod[]=data.periods||[]
      setPeriods(previous=>mergeAndSortPeriods(previous,incoming))
      setPeriodKey(current=>current||incoming[incoming.length-1]?.key||'')
      setPeriodCursorEnd(startIso)
    }catch(reason){
      if(mountedRef.current&&periodsSeqRef.current===seq)setError((reason as Error).message)
    }finally{
      if(mountedRef.current&&periodsSeqRef.current===seq)setPeriodsLoading(false)
    }
  }
  const memberRange=useMemo(()=>{
    if(scopeMode==='range')return {start:toIso(range.start),end:toIso(range.end,true)}
    const period=periods.find(item=>item.key===periodKey)
    return {start:period?.start,end:period?.end}
  },[scopeMode,range.start,range.end,periods,periodKey])

  const {members,busy:membersBusy}=useGroupMembers({
    libraryRoot:library?.root,
    accountKey:library?.wxid,
    demo:Boolean(library?.demo),
    group,
    startIso:memberRange.start,
    endIso:memberRange.end,
    call,
  })

  useEffect(()=>{
    setReportMembers([])
    if(!library||library.demo||!report?.group_id){
      setReportMembersBusy(false)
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

  const reportMatchesPreviewScope=useMemo(()=>{
    if(!report||report.group_id!==group)return false
    return (report.time_range?.start||'')===(memberRange.start||'')
      &&(report.time_range?.end||'')===(memberRange.end||'')
  },[report,group,memberRange.start,memberRange.end])

  const reportMemberList=useMemo(
    ()=>reportMembers.length>0||!reportMatchesPreviewScope?reportMembers:members,
    [reportMembers,reportMatchesPreviewScope,members],
  )

  const reportMemberLabels=useMemo(()=>{
    const map:Record<string,string>={}
    const source=reportMatchesPreviewScope?[...reportMembers,...members]:reportMembers
    for(const item of source){
      if(item.sender_pseudonym&&item.display_name&&!map[item.sender_pseudonym]){
        map[item.sender_pseudonym]=item.display_name
      }
    }
    return map
  },[reportMembers,members,reportMatchesPreviewScope])

  const pollActiveRun=useCallback(async(explicitRunId?:string)=>{
    const targetRunId=explicitRunId??activeRunIdRef.current
    if(!targetRunId||pollInFlightRef.current)return
    pollInFlightRef.current=true
    try{
      const next:ChatlensRun=await call('chatlens_status',{run_id:targetRunId})
      if(!mountedRef.current||activeRunIdRef.current!==targetRunId)return
      pollFailuresRef.current=0
      setPollStopped(false)
      setPollError('')
      setActiveRun(next)
      setViewedRun(previous=>previous?.run_id===next.run_id?next:previous)
      setRuns(previous=>{
        if(isTerminal(next.status)){
          return [next,...previous.filter(item=>item.run_id!==next.run_id)].slice(0,10)
        }
        return previous.some(item=>item.run_id===next.run_id)
          ? previous.map(item=>item.run_id===next.run_id?next:item)
          : previous
      })
    }catch(reason){
      if(!mountedRef.current||activeRunIdRef.current!==targetRunId)return
      const msg=(reason as Error).message
      pollFailuresRef.current+=1
      setPollError(msg)
      setError(msg)
      if(pollFailuresRef.current>=5)setPollStopped(true)
    }finally{
      pollInFlightRef.current=false
    }
  },[])

  const shouldPoll=Boolean(activeRun&&!isTerminal(activeRun.status)&&!pollStopped)
  useVisibleInterval(()=>void pollActiveRun(),1200,shouldPoll)

  const retryPolling=()=>{
    pollFailuresRef.current=0
    setPollStopped(false)
    setPollError('')
    setError('')
    void pollActiveRun()
  }

  const loadReport=useCallback(async(targetRunId:string)=>{
    const seq=++reportFetchSeqRef.current
    setReportLoading(true)
    setReportError('')
    try{
      const data:ChatlensReport=await call('chatlens_report',{run_id:targetRunId})
      if(!mountedRef.current||reportFetchSeqRef.current!==seq||viewedRunIdRef.current!==targetRunId)return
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
    }catch(reason){
      if(!mountedRef.current||reportFetchSeqRef.current!==seq||viewedRunIdRef.current!==targetRunId)return
      const msg=(reason as Error).message
      setReportError(msg)
      setError(msg)
    }finally{
      if(mountedRef.current&&reportFetchSeqRef.current===seq){
        setReportLoading(false)
      }
    }
  },[])

  useEffect(()=>{
    if(!viewedRun||(viewedRun.status!=='succeeded'&&viewedRun.status!=='partial')){
      setReportLoading(false)
      setReportError('')
      return
    }
    if(report?.run_id===viewedRun.run_id)return
    void loadReport(viewedRun.run_id)
  },[viewedRun?.run_id,viewedRun?.status,report?.run_id,loadReport])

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
    setBusy(true);setError('');resetPreview();setViewedRun(null);setReport(null);setReportError('');setReportLoading(false)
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
      const initialRun:ChatlensRun=await call('chatlens_status',{run_id:result.run_id})
      pollFailuresRef.current=0
      setPollStopped(false)
      setPollError('')
      setPreview(null);setConsent(false);setReport(null);setReportError('');setReportLoading(false)
      setActiveRun(initialRun)
      setViewedRun(initialRun)
      setRuns(previous=>[initialRun,...previous.filter(item=>item.run_id!==initialRun.run_id)].slice(0,10))
    }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }

  const cancel=async()=>{
    if(!viewedRun)return
    setBusy(true)
    try{await call('chatlens_cancel',{run_id:viewedRun.run_id})}catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }

  const openRun=(item:ChatlensRun)=>{
    const liveItem=activeRun?.run_id===item.run_id?activeRun:item
    setViewedRun(liveItem)
    setReport(null);setReportError('');setReportLoading(false)
    setPreview(null);setConsent(false);setError('')
    setQuoteOpen(false);setExportOpen(false);setEvidenceOpen(false);setEvidence([]);setEvidenceError('')
    setBanterError('');setFocusError('');setConfirmDeleteRunId(null)
    if(!isTerminal(liveItem.status)&&activeRun?.run_id!==liveItem.run_id){
      pollFailuresRef.current=0
      setPollStopped(false)
      setPollError('')
      setActiveRun(liveItem)
      void pollActiveRun(liveItem.run_id)
    }
  }

  const deleteRun=async(item:ChatlensRun)=>{
    if(!isTerminal(item.status))return
    setDeletingRunId(item.run_id)
    setError('')
    try{
      await call('chatlens_delete_run',{run_id:item.run_id})
      setRuns(previous=>previous.filter(entry=>entry.run_id!==item.run_id))
      setConfirmDeleteRunId(null)
      if(viewedRun?.run_id===item.run_id){
        setViewedRun(null)
        setReport(null)
        setReportError('')
        setReportLoading(false)
        setEvidenceOpen(false)
        setEvidence([])
        setEvidenceError('')
        setQuoteOpen(false)
        setExportOpen(false)
        setBanterError('')
        setFocusError('')
      }
      if(activeRun?.run_id===item.run_id){
        setActiveRun(null)
        pollFailuresRef.current=0
        setPollStopped(false)
        setPollError('')
      }
      toast.success('已删除分析记录')
    }catch(reason){
      const msg=(reason as Error).message
      setError(msg)
      toast.error('删除分析记录失败',{description:msg})
    }finally{
      setDeletingRunId(null)
    }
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
    const targetRunId=report?.run_id||viewedRun?.run_id
    if(!targetRunId)return
    setQuoteBusy(true);setQuoteError('')
    try{
      const data=await call('chatlens_quote_candidates',{run_id:targetRunId,limit:50})
      const merged:ChatlensQuote[]=[...(data.selected_quotes||[]),...(data.quotes||[])]
      setQuoteCandidates(merged.filter((item,index,list)=>list.findIndex(entry=>entry.evidence_id===item.evidence_id)===index))
      setQuoteSelection(new Set(data.selected_evidence_ids||[]))
      setQuoteOpen(true)
    }catch(reason){setError((reason as Error).message)}finally{setQuoteBusy(false)}
  }

  const saveQuotes=async(evidenceIds:string[])=>{
    const targetRunId=report?.run_id||viewedRun?.run_id
    if(!targetRunId)return
    if(evidenceIds.length>50){setQuoteError('最多选择 50 条引用');return}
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
    const targetRunId=report?.run_id||viewedRun?.run_id
    if(!targetRunId)return
    const seq=++evidenceSeqRef.current
    setEvidenceOpen(true)
    setEvidenceLoading(true)
    setEvidenceError('')
    setEvidence([])
    try{
      const data=await call('chatlens_evidence',{run_id:targetRunId,evidence_ids:ids,context_window:1,redact:true,max_items:20})
      if(!mountedRef.current||evidenceSeqRef.current!==seq)return
      setEvidence(data.records||[])
    }catch(reason){
      if(!mountedRef.current||evidenceSeqRef.current!==seq)return
      setEvidenceError((reason as Error).message)
    }finally{
      if(mountedRef.current&&evidenceSeqRef.current===seq){
        setEvidenceLoading(false)
      }
    }
  }

  const groupNameById=useMemo(()=>{
    const map:Record<string,string>={}
    for(const item of groups)map[item.group_id]=item.display_name
    return map
  },[groups])

  const groupOptions=useMemo(()=>groups.length===0
    ? [{value:'',label:'暂无可分析群聊'}]
    : groups.map(item=>({
      value:item.group_id,
      label:item.display_name,
      meta:shortDateText(item.last_active_at),
      keywords:item.group_id,
    })),[groups])

  const periodOptions=useMemo(()=>periods.length===0
    ? [{value:'',label:periodsLoading?'加载周期…':'暂无可用周期'}]
    : periods.map(item=>({value:item.key,label:`${item.label}（${timeText(item.start)} 至 ${timeText(item.end)}）`})),[periods,periodsLoading])

  const activeEntryKey=banterEntryKey(banterTarget,banterStyle)
  const exportBanterKey=(report?.banter?.entries?.[activeEntryKey]?activeEntryKey:report?.banter?.active_key)||null

  if(!library)return <div className="page-shell"><header className="page-heading"><h2>群聊分析</h2></header><section className={card}><h3 className="text-sm font-medium">尚未连接微信归档</h3><p className="text-sm text-muted-foreground">分析只读取已连接的本地归档，不上传聊天记录。请先连接微信或打开已有备份。</p><div className="flex gap-2"><Button className="rounded-full" onClick={onConnect}>连接微信</Button><Button variant="outline" className="rounded-full" onClick={onImport}>打开备份</Button></div></section></div>
  if(library.demo)return <div className="page-shell"><header className="page-heading"><h2>群聊分析</h2></header><section className={card}><h3 className="text-sm font-medium">演示归档暂不支持群聊分析</h3><p className="text-sm text-muted-foreground">演示数据只用于浏览界面。连接微信或打开已有备份后，可选择群聊和日期范围进行本地分析。</p><div className="flex gap-2"><Button className="rounded-full" onClick={onConnect}>连接微信</Button><Button variant="outline" className="rounded-full" onClick={onImport}>打开备份</Button></div></section></div>

  const showBackgroundBanner=Boolean(activeRun&&viewedRun?.run_id!==activeRun.run_id)
  const viewedRunIsActive=Boolean(viewedRun&&activeRun&&viewedRun.run_id===activeRun.run_id)

  return <div className="page-shell space-y-4">
    <header className="page-heading"><div><h2>群聊分析</h2><p className="text-sm text-muted-foreground mt-1">本地只读分析：支持梗图/整包转发判重、火星群友榜单、按需 AI 总结打趣与高清长图海报导出。</p></div></header>
    {error&&<div role="alert" className="rounded-2xl border border-red-500/20 bg-red-500/5 px-4 py-3 text-sm text-red-600 dark:text-red-300">{error}</div>}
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
            <div className="flex items-center justify-between gap-2">
              <span>报告周期</span>
              <Button
                type="button"
                size="sm"
                variant="ghost"
                className="h-6 rounded-full px-2 text-[11px]"
                disabled={periodsLoading}
                onClick={()=>void loadOlderPeriods()}
              >
                {periodsLoading?<><Loader size={11}/>加载中…</>:'加载更早周期'}
              </Button>
            </div>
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
              const unconfiguredHint=stage.id==='embedding'
                ? '未配置时默认使用本地哈希召回；如需启用请先在设置中配置 Embedding 模型'
                : '需在设置中配置并启用对应模型'
              return <div key={stage.id} className="space-y-0.5">
                <SelectionCheckbox
                  showLabel
                  disabled={!available}
                  title={available?stage.desc:unconfiguredHint}
                  label={stage.label}
                  checked={activeAiStages.includes(stage.id)}
                  onCheckedChange={checked=>toggleAiStage(stage.id,checked)}
                />
                <p className="pl-6 text-[11px] text-muted-foreground">{available?stage.desc:unconfiguredHint}</p>
              </div>
            })}</div>
          </div>
          <Button className="rounded-full w-full" disabled={busy||!group||(scopeMode==='range'?!range.start||!range.end:!periodKey)} onClick={()=>void requestPreview()}>{busy?<Loader size={14}/>:<ListChecks className="size-4"/>}预览覆盖范围</Button>
          <p className="text-xs text-muted-foreground">媒体缺失或未请求会显式计入覆盖，不会被当作不重复。</p>
        </section>
        <section className={card}>
          <div className="flex items-center gap-2"><Clock className="size-4 text-muted-foreground"/><h3 className="text-sm font-medium">最近分析</h3></div>
          {runs.length===0?<p className="text-xs text-muted-foreground">暂无分析记录</p>:<div className="space-y-1.5">{runs.map(item=>{
            const terminal=isTerminal(item.status)
            const confirming=confirmDeleteRunId===item.run_id
            const deleting=deletingRunId===item.run_id
            const selected=viewedRun?.run_id===item.run_id
            const displayGroup=groupNameById[item.group_id]||item.group_id
            return <div key={item.run_id} className={`flex items-center gap-1.5 rounded-xl px-2 py-1.5 transition-colors ${selected?'bg-accent/70':'hover:bg-accent/50'}`}>
              <button
                type="button"
                className="flex-1 min-w-0 text-left text-xs"
                onClick={()=>openRun(item)}
              >
                <span className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium">{displayGroup}</span>
                  <Badge variant={runVariant(item.status)}>{runLabels[item.status]||item.status}</Badge>
                </span>
                <span className="block text-muted-foreground">{timeText(item.created_at)}</span>
              </button>
              {terminal&&<div className="flex items-center gap-1 shrink-0">
                {confirming?<>
                  <Button
                    type="button"
                    size="sm"
                    variant="destructive"
                    className="h-6 rounded-full px-2 text-[11px]"
                    disabled={deleting}
                    onClick={()=>void deleteRun(item)}
                  >
                    {deleting?<Loader size={11}/>:'确认删除'}
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="ghost"
                    className="h-6 rounded-full px-2 text-[11px]"
                    disabled={deleting}
                    onClick={()=>setConfirmDeleteRunId(null)}
                  >
                    取消
                  </Button>
                </>:<Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  aria-label={`删除分析 ${displayGroup}`}
                  className="h-7 rounded-full px-2 text-xs text-muted-foreground hover:text-destructive"
                  disabled={deleting}
                  onClick={()=>setConfirmDeleteRunId(item.run_id)}
                >
                  <Trash2 className="size-3.5"/>
                  <span>删除</span>
                </Button>}
              </div>}
            </div>
          })}</div>}
        </section>
      </div>
      <div className="space-y-4 min-w-0">
        {showBackgroundBanner&&activeRun&&<div role="status" className="rounded-2xl border border-border bg-card px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs">
          <div className="flex flex-wrap items-center gap-2 min-w-0">
            <Badge variant={runVariant(activeRun.status)}>{runLabels[activeRun.status]||activeRun.status}</Badge>
            <span className="font-medium truncate">
              {isTerminal(activeRun.status)?'后台分析已结束':'后台分析进行中'}：{groupNameById[activeRun.group_id]||activeRun.group_id}
            </span>
            {!isTerminal(activeRun.status)&&<span className="text-muted-foreground tabular-nums">{Math.round(activeRun.progress*100)}%</span>}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {!isTerminal(activeRun.status)&&pollStopped&&<Button size="sm" variant="outline" className="h-7 rounded-full px-2.5 text-xs" onClick={retryPolling}>重试轮询</Button>}
            <Button size="sm" variant="outline" className="h-7 rounded-full px-2.5 text-xs" onClick={()=>openRun(activeRun)}>
              {isTerminal(activeRun.status)?'查看结果':'切回查看'}
            </Button>
            {isTerminal(activeRun.status)&&<button
              type="button"
              aria-label="关闭后台分析提示"
              className="text-muted-foreground hover:text-foreground p-1"
              onClick={()=>setActiveRun(null)}
            >
              <X className="size-3.5"/>
            </button>}
          </div>
        </div>}
        {preview&&<PreviewView preview={preview} consent={consent} scopeLabel={scopeLabel} onConsent={setConsent} onStart={()=>void start()} busy={busy}/>}
        {viewedRun&&<RunView
          run={viewedRun}
          onCancel={()=>void cancel()}
          busy={busy}
          pollStopped={viewedRunIsActive?pollStopped:false}
          pollError={viewedRunIsActive?pollError:''}
          onRetryPoll={viewedRunIsActive?retryPolling:undefined}
        />}
        {viewedRun&&(viewedRun.status==='succeeded'||viewedRun.status==='partial')&&reportLoading&&<section className={card}>
          <div className="flex items-center gap-2 text-sm text-muted-foreground"><Loader size={14}/><span>正在加载分析报告…</span></div>
        </section>}
        {viewedRun&&(viewedRun.status==='succeeded'||viewedRun.status==='partial')&&!reportLoading&&reportError&&(!report||report.run_id!==viewedRun.run_id)&&<section role="alert" className={card}>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <p className="text-sm text-red-600 dark:text-red-300">报告加载失败：{reportError}</p>
            <Button size="sm" variant="outline" className="rounded-full" onClick={()=>void loadReport(viewedRun.run_id)}>重新加载报告</Button>
          </div>
        </section>}
        {report&&<ReportView
          report={report}
          members={reportMemberList}
          membersBusy={reportMembersBusy}
          memberLabels={reportMemberLabels}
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
        {!preview&&!viewedRun&&!report&&<section className={card}><h3 className="text-sm font-medium">选择群聊和日期范围</h3><p className="text-sm text-muted-foreground">预览会显示消息与媒体覆盖、数据类别、模型调用预算与本机去向；确认后才开始分析。结果包含重复率分母、复读群友榜与证据回溯。</p></section>}
        {!viewedRun&&!report&&!preview&&groups.length===0&&<section className={card}><div className="flex items-center gap-2 text-sm"><XCircle className="size-4 text-amber-500"/><span>当前归档没有可分析的群聊。</span></div></section>}
      </div>
    </div>
    <EvidenceDialog
      open={evidenceOpen}
      onOpenChange={open=>{
        setEvidenceOpen(open)
        if(!open){
          evidenceSeqRef.current+=1
          setEvidenceLoading(false)
          setEvidenceError('')
          setEvidence([])
        }
      }}
      loading={evidenceLoading}
      error={evidenceError}
      records={evidence}
      memberLabels={reportMemberLabels}
    />
    <QuoteDialog
      open={quoteOpen}
      onOpenChange={open=>{if(!open)setQuoteOpen(false)}}
      candidates={quoteCandidates}
      selection={quoteSelection}
      busy={quoteBusy}
      error={quoteError}
      memberLabels={reportMemberLabels}
      onToggle={toggleQuote}
      onSave={ids=>void saveQuotes(ids)}
    />
    <ExportReportDialog
      open={exportOpen}
      onOpenChange={setExportOpen}
      runId={report?.run_id||viewedRun?.run_id||''}
      themeMode={themeMode}
      accent={accent}
      banterKey={exportBanterKey}
      onOpenOutput={onOpenOutput}
    />
  </div>
}
