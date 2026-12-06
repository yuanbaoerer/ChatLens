import {useEffect,useId,useState} from 'react'
import {KeyRound,Loader,Sparkles,Trash2} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {Button} from '@/components/ui/button'
import {Input} from '@/components/ui/input'
import {PillDropdown} from '@/components/ui/pill-dropdown'
import {Switch} from '@/components/ui/switch'
import {toast} from '@/components/ui/toast'
import type {ChatlensProviderPreset,ChatlensProviderSectionStatus,ChatlensProvidersStatus} from '@/types/chatlens'
import {call} from './native'

interface SectionDraft{
  enabled:boolean
  profile:string
  endpoint:string
  model:string
  api_key_env:string
  timeout_seconds:string
  api_key:string
  clear_api_key:boolean
}

function toDraft(status:ChatlensProviderSectionStatus):SectionDraft{
  return {
    enabled:status.enabled,
    profile:status.profile,
    endpoint:status.endpoint||'',
    model:status.model||'',
    api_key_env:status.api_key_env||'',
    timeout_seconds:String(status.timeout_seconds||60),
    api_key:'',
    clear_api_key:false,
  }
}

function keyBadge(section:ChatlensProviderSectionStatus,persistenceMode:'dpapi'|'session_only'){
  if(section.has_saved_key)return {label:'已加密保存',variant:'secondary' as const}
  if(section.has_session_key)return {label:'仅本次会话有效',variant:'secondary' as const}
  if(section.has_env_key)return {label:'环境变量已就绪',variant:'secondary' as const}
  return {
    label:persistenceMode==='dpapi'?'未设置密钥':'未设置（可填或走环境变量）',
    variant:'outline' as const,
  }
}

function ProviderCard({
  title,subtitle,draft,status,presets,persistenceMode,onChange,onClearKey,
}:{
  title:string
  subtitle:string
  draft:SectionDraft
  status:ChatlensProviderSectionStatus
  presets:ChatlensProviderPreset[]
  persistenceMode:'dpapi'|'session_only'
  onChange:(next:SectionDraft)=>void
  onClearKey:()=>void
}){
  const baseId=useId()
  const badge=keyBadge(status,persistenceMode)
  const selectedPreset=presets.find(item=>item.id===draft.profile)
  const handleProfile=(nextProfile:string)=>{
    const prevPreset=presets.find(item=>item.id===draft.profile)
    const targetPreset=presets.find(item=>item.id===nextProfile)
    if(!targetPreset)return
    const nextEndpoint=(!draft.endpoint||draft.endpoint===(prevPreset?.endpoint||''))
      ? (targetPreset.endpoint||'')
      : draft.endpoint
    const nextModel=(!draft.model||draft.model===(prevPreset?.default_model||''))
      ? targetPreset.default_model
      : draft.model
    const nextEnv=(!draft.api_key_env||draft.api_key_env===(prevPreset?.api_key_env||''))
      ? targetPreset.api_key_env
      : draft.api_key_env
    onChange({
      ...draft,
      profile:nextProfile,
      endpoint:nextEndpoint,
      model:nextModel,
      api_key_env:nextEnv,
    })
  }

  return <div className="rounded-2xl border border-border bg-muted/25 p-4 space-y-3">
    <div className="flex items-start justify-between gap-3">
      <div className="space-y-0.5 min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <h4 className="text-[13px] font-medium text-foreground">{title}</h4>
          <Badge variant={status.ready?'secondary':'outline'} className="text-[11px]">
            {status.ready?'已就绪':draft.enabled?'待补全':'未启用'}
          </Badge>
        </div>
        <p className="text-xs text-muted-foreground leading-relaxed">{subtitle}</p>
      </div>
      <Switch
        id={`${baseId}-enabled`}
        aria-label={`启用${title}`}
        checked={draft.enabled}
        onCheckedChange={enabled=>onChange({...draft,enabled})}
      />
    </div>

    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
      <div className="space-y-1.5">
        <span className="block text-muted-foreground">接口预设</span>
        <PillDropdown
          frosted
          align="start"
          ariaLabel={`${title}预设`}
          value={draft.profile}
          onChange={handleProfile}
          options={presets.map(item=>({value:item.id,label:item.label}))}
        />
      </div>
      <div className="space-y-1.5">
        <label htmlFor={`${baseId}-model`} className="block text-muted-foreground">模型名称</label>
        <Input
          id={`${baseId}-model`}
          className="h-9 rounded-xl bg-card text-[13px]"
          value={draft.model}
          placeholder={selectedPreset?.default_model||''}
          onChange={event=>onChange({...draft,model:event.target.value})}
        />
      </div>
    </div>

    <div className="space-y-1.5 text-xs">
      <label htmlFor={`${baseId}-endpoint`} className="block text-muted-foreground">
        Endpoint 地址{selectedPreset?.requires_endpoint?'（必填；本地支持 http://localhost，远端须 https://）':'（预设地址，可自定义）'}
      </label>
      <Input
        id={`${baseId}-endpoint`}
        className="h-9 rounded-xl bg-card text-[13px]"
        value={draft.endpoint}
        placeholder={selectedPreset?.endpoint||'https://api.example.com/v1/chat/completions'}
        onChange={event=>onChange({...draft,endpoint:event.target.value})}
      />
    </div>

    <div className="grid grid-cols-1 sm:grid-cols-[minmax(0,1fr)_140px] gap-3 text-xs">
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor={`${baseId}-key`} className="text-muted-foreground flex items-center gap-1">
            <KeyRound className="w-3.5 h-3.5"/>API Key（不回显原文）
          </label>
          <Badge variant={badge.variant} className="text-[11px]">{badge.label}</Badge>
        </div>
        <div className="flex items-center gap-2">
          <Input
            id={`${baseId}-key`}
            type="password"
            autoComplete="new-password"
            className="h-9 rounded-xl bg-card text-[13px]"
            value={draft.api_key}
            placeholder={
              draft.clear_api_key
                ? '保存后将清除已存密钥'
                : status.has_saved_key || status.has_session_key
                  ? '已设置，输入新密钥可覆盖'
                  : '留空则读取环境变量'
            }
            onChange={event=>onChange({...draft,api_key:event.target.value,clear_api_key:false})}
          />
          {(status.has_saved_key||status.has_session_key)&&!draft.clear_api_key&&(
            <Button
              type="button"
              size="icon"
              variant="ghost"
              className="h-9 w-9 shrink-0 rounded-xl text-muted-foreground hover:text-destructive"
              title="清除已保存密钥"
              aria-label={`清除${title}密钥`}
              onClick={onClearKey}
            >
              <Trash2 className="w-4 h-4"/>
            </Button>
          )}
        </div>
      </div>

      <div className="space-y-1.5">
        <label htmlFor={`${baseId}-env`} className="block text-muted-foreground">环境变量名</label>
        <Input
          id={`${baseId}-env`}
          className="h-9 rounded-xl bg-card text-[13px] font-mono"
          value={draft.api_key_env}
          onChange={event=>onChange({...draft,api_key_env:event.target.value})}
        />
      </div>
    </div>

    {status.error&&<p className="text-xs text-red-600 dark:text-red-300">{status.error}</p>}
  </div>
}

export function ProviderSettings({demo=false}:{demo?:boolean}){
  const [status,setStatus]=useState<ChatlensProvidersStatus|null>(null)
  const [gen,setGen]=useState<SectionDraft|null>(null)
  const [dec,setDec]=useState<SectionDraft|null>(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')

  const apply=(next:ChatlensProvidersStatus)=>{
    setStatus(next)
    setGen(toDraft(next.generation))
    setDec(toDraft(next.decision))
  }

  useEffect(()=>{
    if(demo){setStatus(null);setGen(null);setDec(null);setError('');return}
    let cancelled=false
    void call('chatlens_providers_status')
      .then(data=>{if(!cancelled)apply(data)})
      .catch(reason=>{if(!cancelled)setError((reason as Error).message)})
    return()=>{cancelled=true}
  },[demo])

  const save=async()=>{
    if(!gen||!dec)return
    const genTimeout=Number(gen.timeout_seconds)
    const decTimeout=Number(dec.timeout_seconds)
    if(!Number.isFinite(genTimeout)||genTimeout<5||genTimeout>180){setError('LLM 超时时间需在 5 到 180 秒之间');return}
    if(!Number.isFinite(decTimeout)||decTimeout<5||decTimeout>120){setError('Jev 超时时间需在 5 到 120 秒之间');return}
    setBusy(true);setError('')
    try{
      const payload:Record<string,unknown>={
        generation:{
          enabled:gen.enabled,
          profile:gen.profile,
          endpoint:gen.endpoint.trim()||null,
          model:gen.model.trim(),
          api_key_env:gen.api_key_env.trim(),
          timeout_seconds:genTimeout,
          clear_api_key:gen.clear_api_key,
          ...(gen.api_key.trim()?{api_key:gen.api_key.trim()}:{}),
        },
        decision:{
          enabled:dec.enabled,
          profile:dec.profile,
          endpoint:dec.endpoint.trim()||null,
          model:dec.model.trim(),
          api_key_env:dec.api_key_env.trim(),
          timeout_seconds:decTimeout,
          clear_api_key:dec.clear_api_key,
          ...(dec.api_key.trim()?{api_key:dec.api_key.trim()}:{}),
        },
      }
      const next:ChatlensProvidersStatus=await call('chatlens_providers_set',payload)
      apply(next)
      toast.success('AI 模型配置已保存')
    }catch(reason){
      const msg=(reason as Error).message
      setError(msg)
      toast.error('无法保存模型配置',{description:msg})
    }finally{
      setBusy(false)
    }
  }

  if(demo)return <section className="settings-card settings-help space-y-2">
    <header className="settings-card-heading"><h3><Sparkles/>AI 模型与语义引擎</h3></header>
    <p className="text-sm text-muted-foreground">演示模式不会保存模型凭据。连接微信或打开已有备份后，可在这里配置 LLM 总结与 Jev 语义判重引擎。</p>
  </section>

  return <section className="settings-card settings-help space-y-4">
    <header className="settings-card-heading">
      <h3><Sparkles/>AI 模型与语义引擎</h3>
      {status&&<Badge variant="outline" className="text-[11px]">
        {status.persistence_mode==='dpapi'?'Windows DPAPI 加密存储':'环境变量 / 仅当前会话密钥'}
      </Badge>}
    </header>
    <p className="text-xs leading-relaxed text-muted-foreground">
      默认全部关闭；仅当在“群聊分析”页显式勾选对应阶段并确认同意预览后，才会向已配置端点发送脱敏摘要或文本片段。API Key 绝不明文落盘。
    </p>
    {!status||!gen||!dec?<div className="flex items-center gap-2 text-xs text-muted-foreground py-2"><Loader size={14}/>正在读取模型配置…</div>:<div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
      <ProviderCard
        title="LLM 总结与多风格打趣"
        subtitle="用于客观总结、热门话题归纳，以及多风格复读群友打趣。"
        draft={gen}
        status={status.generation}
        presets={status.presets.generation}
        persistenceMode={status.persistence_mode}
        onChange={setGen}
        onClearKey={()=>setGen({...gen,api_key:'',clear_api_key:true})}
      />
      <ProviderCard
        title="Jev 语义判重引擎"
        subtitle="基于局部向量检索候选，辨别同义复述、事件更新与前后矛盾。"
        draft={dec}
        status={status.decision}
        presets={status.presets.decision}
        persistenceMode={status.persistence_mode}
        onChange={setDec}
        onClearKey={()=>setDec({...dec,api_key:'',clear_api_key:true})}
      />
    </div>}
    {error&&<p role="alert" className="text-xs text-red-600 dark:text-red-300">{error}</p>}
    <div className="flex flex-wrap items-center justify-between gap-3">
      <span className="text-xs text-muted-foreground">
        {status?.available_ai_stages.length
          ? `当前可用 AI 阶段：${status.available_ai_stages.join('、')}`
          : '当前仅运行本地确定性去重分析'}
      </span>
      <Button size="sm" className="rounded-full" disabled={busy||!status} onClick={()=>void save()}>
        {busy?<Loader size={14}/>:null}保存模型配置
      </Button>
    </div>
  </section>
}
