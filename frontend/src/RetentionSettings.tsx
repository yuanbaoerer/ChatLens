import {useEffect,useState} from 'react'
import {Database,Loader,Trash2} from 'lucide-react'
import {Button} from '@/components/ui/button'
import {Input} from '@/components/ui/input'
import {SelectionCheckbox} from '@/components/ui/batch-selection-checkbox'
import type {ChatlensCacheStats,ChatlensRetentionStatus} from '@/types/chatlens'
import {formatBytes} from './formatBytes'
import {call} from './native'

function numberValue(value:string){
  const parsed=Number(value)
  return Number.isInteger(parsed)&&parsed>0?parsed:null
}

function timeText(value:string|null){
  if(!value)return '—'
  const date=new Date(value)
  return Number.isNaN(date.getTime())?'—':date.toLocaleString('zh-CN',{hour12:false})
}

export function RetentionSettings({demo=false}:{demo?:boolean}){
  const [status,setStatus]=useState<ChatlensRetentionStatus|null>(null)
  const [useAge,setUseAge]=useState(false)
  const [age,setAge]=useState('90')
  const [useRuns,setUseRuns]=useState(false)
  const [maxRuns,setMaxRuns]=useState('50')
  const [useSchedule,setUseSchedule]=useState(false)
  const [scheduleHours,setScheduleHours]=useState('24')
  const [busy,setBusy]=useState(false)
  const [message,setMessage]=useState('')
  const [error,setError]=useState('')
  const [confirmPurge,setConfirmPurge]=useState(false)
  const [cacheStats,setCacheStats]=useState<ChatlensCacheStats|null>(null)
  const [confirmClearCache,setConfirmClearCache]=useState(false)

  const apply=(next:ChatlensRetentionStatus)=>{
    setStatus(next)
    setUseAge(next.policy?.max_age_days!=null)
    setAge(String(next.policy?.max_age_days??90))
    setUseRuns(next.policy?.max_runs!=null)
    setMaxRuns(String(next.policy?.max_runs??50))
    setUseSchedule(next.schedule_hours!=null)
    setScheduleHours(String(next.schedule_hours??24))
  }

  useEffect(()=>{
    if(demo){
      setStatus(null);setCacheStats(null);setMessage('');setError('')
      setConfirmPurge(false);setConfirmClearCache(false)
      return
    }
    let cancelled=false
    void call('chatlens_retention_status').then(data=>{if(!cancelled)apply(data)}).catch(reason=>{if(!cancelled)setError((reason as Error).message)})
    void call('chatlens_cache_stats')
      .then(data=>{
        if(!cancelled&&data&&typeof data.entries==='number'){
          setCacheStats(data)
        }
      })
      .catch(()=>{
        if(!cancelled)setCacheStats(null)
      })
    return()=>{cancelled=true}
  },[demo])

  const save=async()=>{
    const maxAge=useAge?numberValue(age):null
    const runLimit=useRuns?numberValue(maxRuns):null
    const hours=useSchedule?numberValue(scheduleHours):null
    if(useAge&&maxAge===null){setError('保留天数必须是正整数');return}
    if(useRuns&&runLimit===null){setError('保留运行数必须是正整数');return}
    if(useSchedule&&(hours===null||hours>168)){setError('定时间隔必须是 1 到 168 小时');return}
    if(maxAge===null&&runLimit===null&&useSchedule){setError('启用定时清理前请至少设置一个保留条件');return}
    setBusy(true);setError('');setMessage('');setConfirmPurge(false);setConfirmClearCache(false)
    try{
      const data=await call('chatlens_retention_set',{max_age_days:maxAge,max_runs:runLimit,schedule_hours:hours})
      apply(data)
      setMessage(maxAge===null&&runLimit===null?'已关闭自动清理。':'策略已保存，将在下次启动、分析完成或定时清理时生效。')
    }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }

  const purge=async()=>{
    if(!confirmPurge){setConfirmPurge(true);return}
    setBusy(true);setError('');setMessage('');setConfirmPurge(false);setConfirmClearCache(false)
    try{
      const data=await call('chatlens_retention_purge')
      apply(data.status)
      const result=data.result
      const deletedCount=Array.isArray(result?.deleted_run_ids)?result.deleted_run_ids.length:(result?.deleted??0)
      const details:string[]=[`保留 ${result.kept} 次`]
      if(result.skipped_active>0)details.push(`跳过 ${result.skipped_active} 个进行中`)
      if(result.failed>0)details.push(`失败 ${result.failed} 个`)
      setMessage(deletedCount>0
        ? `已删除 ${deletedCount} 次历史运行（${details.join('，')}）。`
        : `没有超出当前策略的运行需要删除（${details.join('，')}）。`)
    }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }

  const clearCache=async()=>{
    if(!confirmClearCache){setConfirmClearCache(true);setConfirmPurge(false);return}
    setBusy(true);setError('');setMessage('');setConfirmClearCache(false)
    try{
      const data:ChatlensCacheStats=await call('chatlens_cache_clear')
      if(data&&typeof data.entries==='number'){
        setCacheStats({entries:data.entries,hits:data.hits,total_bytes:data.total_bytes})
      }
      const cleared=typeof data?.cleared_entries==='number'?data.cleared_entries:0
      setMessage(cleared>0?`已清空 ${cleared} 项确定性阶段缓存。`:'确定性阶段缓存已清空。')
    }catch(reason){setError((reason as Error).message)}finally{setBusy(false)}
  }

  if(demo)return <section className="settings-card">
    <header className="settings-card-heading"><h3><Database/>分析数据保留</h3></header>
    <p className="text-sm text-muted-foreground">演示模式不会创建分析工作区。连接微信或打开已有备份后，可在这里配置本地分析数据的自动清理策略。</p>
  </section>

  return <section className="settings-card">
    <header className="settings-card-heading"><h3><Database/>分析数据保留</h3></header>
    <p className="text-sm text-muted-foreground">只删除分析工作区中的历史运行及其产物，不会修改微信原始消息或导出到其他位置的文件。未设置策略时不自动删除。</p>
    <div className="space-y-2.5 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <SelectionCheckbox showLabel label="保留最近" disabled={busy} checked={useAge} onCheckedChange={checked=>{setUseAge(checked);setConfirmPurge(false)}}/>
        <Input type="number" min="1" max="3650" className="w-24" value={age} disabled={busy||!useAge} onChange={event=>setAge(event.target.value)}/>
        <span className="text-muted-foreground">天</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <SelectionCheckbox showLabel label="保留最近" disabled={busy} checked={useRuns} onCheckedChange={checked=>{setUseRuns(checked);setConfirmPurge(false)}}/>
        <Input type="number" min="1" max="10000" className="w-24" value={maxRuns} disabled={busy||!useRuns} onChange={event=>setMaxRuns(event.target.value)}/>
        <span className="text-muted-foreground">次运行</span>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <SelectionCheckbox showLabel label="每" disabled={busy} checked={useSchedule} onCheckedChange={checked=>{setUseSchedule(checked);setConfirmPurge(false)}}/>
        <Input type="number" min="1" max="168" className="w-24" value={scheduleHours} disabled={busy||!useSchedule} onChange={event=>setScheduleHours(event.target.value)}/>
        <span className="text-muted-foreground">小时自动清理一次</span>
      </div>
    </div>
    <div className="settings-path space-y-0.5 text-xs text-muted-foreground">
      <p>{status?`当前 ${status.runs} 次运行，${status.active_runs} 个进行中。`:'正在读取保留状态…'}</p>
      {status&&<p>{status.schedule_hours?`下次自动清理：${timeText(status.next_purge_at)}`:'定时清理未启用'}{status.last_purge_at?` · 上次清理：${timeText(status.last_purge_at)}`:''}</p>}
    </div>
    <div className="flex flex-wrap gap-2">
      <Button size="sm" className="rounded-full" disabled={busy} onClick={()=>void save()}>{busy?<Loader size={14}/>:null}保存策略</Button>
      <Button size="sm" variant={confirmPurge?'destructive':'outline'} className="rounded-full" disabled={busy||!status} onClick={()=>void purge()}><Trash2 className="size-3.5"/>{confirmPurge?'确认清理':'立即清理'}</Button>
    </div>
    <div className="border-t border-border pt-3 flex flex-wrap items-center justify-between gap-2 text-xs">
      <div className="space-y-0.5">
        <p className="font-medium text-foreground">确定性阶段缓存</p>
        <p className="text-muted-foreground">
          {cacheStats
            ? `${cacheStats.entries} 项缓存 · 命中 ${cacheStats.hits} 次 · ${formatBytes(cacheStats.total_bytes)}`
            : '暂无缓存统计'}
        </p>
      </div>
      <Button
        type="button"
        size="sm"
        variant={confirmClearCache?'destructive':'outline'}
        className="rounded-full"
        disabled={busy||!cacheStats}
        onClick={()=>void clearCache()}
      >
        <Trash2 className="size-3.5"/>
        {confirmClearCache?'确认清空':'清空缓存'}
      </Button>
    </div>
    {message&&<p role="status" aria-live="polite" className="text-xs text-muted-foreground">{message}</p>}
    {error&&<p role="alert" className="text-xs text-red-600 dark:text-red-300">{error}</p>}
  </section>
}
