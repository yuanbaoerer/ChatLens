import {useEffect,useId,useState} from 'react'
import {AlertTriangle,CheckCircle2,KeyRound,Loader,RefreshCw,Sparkles,Trash2,Zap} from 'lucide-react'
import {Badge} from '@/components/ui/badge'
import {Button} from '@/components/ui/button'
import {Input} from '@/components/ui/input'
import {PillDropdown} from '@/components/ui/pill-dropdown'
import {Switch} from '@/components/ui/switch'
import {toast} from '@/components/ui/toast'
import type {
  ChatlensProviderModelsResult,
  ChatlensProviderPreset,
  ChatlensProviderSectionStatus,
  ChatlensProviderTestResult,
  ChatlensProvidersStatus,
} from '@/types/chatlens'
import {call} from './native'
import {SearchableSelect} from './SearchableSelect'

interface SectionDraft{
  enabled:boolean
  profile:string
  endpoint:string
  model:string
  api_key_env:string
  timeout_seconds:string
  session_id:string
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
    session_id:status.session_id||'',
    api_key:'',
    clear_api_key:false,
  }
}

function buildSectionPatch(draft:SectionDraft,timeout:number){
  return {
    enabled:draft.enabled,
    profile:draft.profile,
    endpoint:draft.endpoint.trim()||null,
    model:draft.model.trim(),
    api_key_env:draft.api_key_env.trim(),
    timeout_seconds:timeout,
    session_id:draft.session_id.trim()||null,
    clear_api_key:draft.clear_api_key,
    ...(draft.api_key.trim()?{api_key:draft.api_key.trim()}:{}),
  }
}

function keyBadge(section:ChatlensProviderSectionStatus,persistenceMode:'dpapi'|'session_only',clearPending=false){
  if(clearPending)return {label:'保存后将清除已存密钥',variant:'destructive' as const}
  if(section.has_saved_key)return {label:'已加密保存',variant:'secondary' as const}
  if(section.has_session_key)return {label:'仅本次会话有效',variant:'secondary' as const}
  if(section.has_env_key)return {label:'环境变量已就绪',variant:'secondary' as const}
  return {
    label:persistenceMode==='dpapi'?'未设置密钥':'未设置（可填或走环境变量）',
    variant:'outline' as const,
  }
}

function ProviderCard({
  kind,title,subtitle,draft,status,presets,persistenceMode,disabled=false,onChange,onClearKey,
}:{
  kind:'generation'|'decision'
  title:string
  subtitle:string
  draft:SectionDraft
  status:ChatlensProviderSectionStatus
  presets:ChatlensProviderPreset[]
  persistenceMode:'dpapi'|'session_only'
  disabled?:boolean
  onChange:(next:SectionDraft)=>void
  onClearKey:()=>void
}){
  const baseId=useId()
  const badge=keyBadge(status,persistenceMode,draft.clear_api_key)
  const selectedPreset=presets.find(item=>item.id===draft.profile)
  const [fetchedModels,setFetchedModels]=useState<string[]>([])
  const [fetchedHost,setFetchedHost]=useState('')
  const [probing,setProbing]=useState<'models'|'test'|null>(null)
  const [probeNotice,setProbeNotice]=useState('')
  const [modelMismatchWarning,setModelMismatchWarning]=useState('')
  const [probeError,setProbeError]=useState('')

  const modelChoices=fetchedModels.length>0?fetchedModels:(selectedPreset?.suggested_models||[])
  const isOpencode=draft.profile.startsWith('opencode-')
  const maxTimeout=kind==='generation'?180:120
  const defaultTimeout=kind==='generation'?60:30

  const validatedTimeout=()=>{
    const parsed=Number(draft.timeout_seconds||defaultTimeout)
    if(!Number.isFinite(parsed)||parsed<5||parsed>maxTimeout){
      throw new Error(`超时时间需在 5 到 ${maxTimeout} 秒之间`)
    }
    return parsed
  }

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
    setFetchedModels([])
    setFetchedHost('')
    setProbeNotice('')
    setModelMismatchWarning('')
    setProbeError('')
    onChange({
      ...draft,
      profile:nextProfile,
      endpoint:nextEndpoint,
      model:nextModel,
      api_key_env:nextEnv,
    })
  }

  const fetchModels=async()=>{
    setProbeError('');setProbeNotice('');setModelMismatchWarning('');setProbing('models')
    try{
      const timeout=validatedTimeout()
      const result:ChatlensProviderModelsResult=await call('chatlens_providers_models',{
        kind,
        config:buildSectionPatch(draft,timeout),
      })
      const models=result.models||[]
      setFetchedModels(models)
      setFetchedHost(result.endpoint_host||'')
      const currentModel=draft.model.trim()
      if(!currentModel&&models.length>0){
        onChange({...draft,model:models[0]})
      }else if(models.length>0&&currentModel&&!models.includes(currentModel)){
        setModelMismatchWarning(`当前填写的模型「${currentModel}」不在服务端兼容列表中，请从上方下拉重新选择或核对模型 ID`)
      }
      const filteredOut=Number(result.filtered_out_count||0)
      const compatibleCount=Number(result.compatible_count??models.length)
      const totalCount=Number(result.total_catalog_count??models.length)
      const truncated=Boolean(result.models_truncated)
      const protocolName=kind==='generation'?'chat-completions':'systemone'
      let msg:string
      if(result.filter_fallback&&models.length>0){
        const visible=truncated
          ? `已显示前 ${models.length} 个目录模型（共 ${totalCount} 个）`
          : `已显示全部 ${models.length} 个目录模型`
        msg=`连接 ${result.endpoint_host} 成功，但未能识别模型协议字段，${visible}；请自行核对是否兼容 ${protocolName}`
      }else{
        const filterNote=filteredOut>0?`（已过滤 ${filteredOut} 个非 ${protocolName} 模型）`:''
        const truncNote=truncated?`（兼容模型共 ${compatibleCount} 个，仅显示前 ${models.length} 个）`:''
        msg=models.length>0
          ? `已从 ${result.endpoint_host} 拉取 ${models.length} 个兼容模型${filterNote}${truncNote}，可在上方快捷搜索选择`
          : `连接 ${result.endpoint_host} 成功，但未发现兼容 ${protocolName} 协议的可用模型`
      }
      setProbeNotice(msg)
      toast.success('模型列表已更新',{description:msg})
    }catch(reason){
      const msg=(reason as Error).message
      setProbeError(msg)
      toast.error('拉取模型失败',{description:msg})
    }finally{
      setProbing(null)
    }
  }

  const testConnection=async()=>{
    setProbeError('');setProbeNotice('');setProbing('test')
    try{
      const timeout=validatedTimeout()
      const result:ChatlensProviderTestResult=await call('chatlens_providers_test',{
        kind,
        config:buildSectionPatch(draft,timeout),
      })
      const msg=`连接已验证 · 模型 ${result.model_id} · ${result.latency_ms} ms`
      setProbeNotice(msg)
      toast.success(`${title} 连接测试通过`,{description:msg})
    }catch(reason){
      const msg=(reason as Error).message
      setProbeError(msg)
      toast.error(`${title} 连接测试失败`,{description:msg})
    }finally{
      setProbing(null)
    }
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
        disabled={disabled}
        checked={draft.enabled}
        onCheckedChange={enabled=>onChange({...draft,enabled})}
      />
    </div>

    <div className="space-y-1.5 text-xs">
      <span className="block text-muted-foreground">接口预设</span>
      <PillDropdown
        frosted
        align="start"
        ariaLabel={`${title}预设`}
        disabled={disabled}
        value={draft.profile}
        onChange={handleProfile}
        options={presets.map(item=>({value:item.id,label:item.label}))}
      />
    </div>

    <div className="space-y-1.5 text-xs">
      <div className="flex items-center justify-between gap-2">
        <label htmlFor={`${baseId}-model`} className="text-muted-foreground whitespace-nowrap">模型名称</label>
        <Badge variant={fetchedModels.length>0?'secondary':'outline'} className="text-[11px] shrink-0">
          {fetchedModels.length>0?`实时目录 · ${fetchedModels.length} 个`:'离线预设'}
        </Badge>
      </div>
      <div className="flex items-center gap-2">
        <Input
          id={`${baseId}-model`}
          disabled={disabled}
          className="h-9 flex-1 min-w-0 rounded-xl bg-card text-[13px] font-mono"
          value={draft.model}
          placeholder={selectedPreset?.default_model||''}
          onChange={event=>{
            const nextModel=event.target.value
            setProbeError('');setProbeNotice('')
            if(fetchedModels.length>0&&fetchedModels.includes(nextModel.trim())){
              setModelMismatchWarning('')
            }
            onChange({...draft,model:nextModel})
          }}
        />
        {modelChoices.length>0&&<SearchableSelect
          align="end"
          disabled={disabled}
          ariaLabel={fetchedModels.length>0?'从已拉取模型选择':'从离线预设选择'}
          placeholder={modelChoices.includes(draft.model)?draft.model:'选择模型'}
          searchPlaceholder="搜索兼容模型 ID…"
          headerNote={fetchedModels.length>0
            ? `已从 ${fetchedHost||status.endpoint_host||'服务端'} 拉取 ${fetchedModels.length} 个兼容模型`
            : '当前为离线预设参考；可先点击下方「拉取模型」获取实时列表'}
          value={modelChoices.includes(draft.model)?draft.model:''}
          onChange={model=>{
            setProbeError('')
            setProbeNotice('')
            setModelMismatchWarning('')
            onChange({...draft,model})
          }}
          options={modelChoices.map(item=>({value:item,label:item}))}
          triggerClassName="max-w-[168px] shrink-0"
        />}
      </div>
    </div>

    <div className="space-y-1.5 text-xs">
      <label htmlFor={`${baseId}-endpoint`} className="block text-muted-foreground">
        Endpoint 地址{selectedPreset?.requires_endpoint?'（必填；本地支持 http://localhost，远端须 https://）':'（预设地址，支持仅填基础前缀自动补全）'}
      </label>
      <Input
        id={`${baseId}-endpoint`}
        disabled={disabled}
        className="h-9 rounded-xl bg-card text-[13px]"
        value={draft.endpoint}
        placeholder={selectedPreset?.endpoint||'https://api.example.com/v1/chat/completions'}
        onChange={event=>{
          setFetchedModels([]);setFetchedHost('');setProbeNotice('');setModelMismatchWarning('');setProbeError('')
          onChange({...draft,endpoint:event.target.value})
        }}
      />
      {kind==='generation'&&draft.profile==='opencode-go'&&<p className="text-[11px] text-muted-foreground leading-relaxed">
        OpenCode Go 兼容 chat-completions 的常用模型如 deepseek-v4.1-flash、glm-5.3、kimi-k3、minimax-m4（gpt-*/grok-* 走 Responses、claude-* 走 Messages 不在此列）；点击下方「拉取模型」可自动过滤并核对可用 ID。
      </p>}
      {kind==='decision'&&draft.profile.startsWith('opencode-')&&<p className="text-[11px] text-muted-foreground leading-relaxed">
        Jev 引擎使用 System One 协议（如 jev-1.14）；点击下方「拉取模型」可从 OpenCode 实时目录筛出支持 systemone 的模型 ID。
      </p>}
    </div>

    <div className="space-y-1.5 text-xs">
      <div className="flex items-center justify-between gap-2">
        <label htmlFor={`${baseId}-key`} className="text-muted-foreground flex items-center gap-1 whitespace-nowrap">
          <KeyRound className="w-3.5 h-3.5 shrink-0"/>API Key（不回显原文）
        </label>
        <Badge variant={badge.variant} className="text-[11px] shrink-0">{badge.label}</Badge>
      </div>
      <div className="flex items-center gap-2">
        <Input
          id={`${baseId}-key`}
          type="password"
          autoComplete="new-password"
          disabled={disabled}
          className="h-9 flex-1 min-w-0 rounded-xl bg-card text-[13px]"
          value={draft.api_key}
          placeholder={
            draft.clear_api_key
              ? '保存后将清除已存密钥'
              : status.has_saved_key || status.has_session_key
                ? '已设置，输入新密钥可覆盖'
                : '留空则读取环境变量'
          }
          onChange={event=>{setProbeError('');setProbeNotice('');onChange({...draft,api_key:event.target.value,clear_api_key:false})}}
        />
        {(status.has_saved_key||status.has_session_key)&&(draft.clear_api_key ? (
          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={disabled}
            className="h-9 shrink-0 rounded-xl px-2.5 text-xs"
            onClick={()=>{setProbeError('');setProbeNotice('');onChange({...draft,clear_api_key:false})}}
          >
            撤销清除
          </Button>
        ) : (
          <Button
            type="button"
            size="icon"
            variant="ghost"
            disabled={disabled}
            className="h-9 w-9 shrink-0 rounded-xl text-muted-foreground hover:text-destructive"
            title="清除已保存密钥"
            aria-label={`清除${title}密钥`}
            onClick={()=>{setProbeError('');setProbeNotice('');onClearKey()}}
          >
            <Trash2 className="w-4 h-4"/>
          </Button>
        ))}
      </div>
    </div>

    <div className="grid grid-cols-1 sm:grid-cols-[minmax(0,1fr)_110px] gap-3 text-xs">
      <div className="space-y-1.5 min-w-0">
        <label htmlFor={`${baseId}-env`} className="block text-muted-foreground whitespace-nowrap">环境变量名</label>
        <Input
          id={`${baseId}-env`}
          disabled={disabled}
          className="h-9 rounded-xl bg-card text-[13px] font-mono"
          value={draft.api_key_env}
          onChange={event=>{setProbeError('');setProbeNotice('');onChange({...draft,api_key_env:event.target.value})}}
        />
      </div>
      <div className="space-y-1.5">
        <label htmlFor={`${baseId}-timeout`} className="block text-muted-foreground whitespace-nowrap">超时（秒）</label>
        <Input
          id={`${baseId}-timeout`}
          type="number"
          min={5}
          max={maxTimeout}
          disabled={disabled}
          className="h-9 rounded-xl bg-card text-[13px] tabular-nums"
          value={draft.timeout_seconds}
          onChange={event=>onChange({...draft,timeout_seconds:event.target.value})}
        />
      </div>
    </div>

    {isOpencode&&<div className="space-y-1.5 text-xs">
      <label htmlFor={`${baseId}-session`} className="block text-muted-foreground">
        OpenCode Session ID（请求头 x-opencode-session，留空自动生成）
      </label>
      <Input
        id={`${baseId}-session`}
        disabled={disabled}
        className="h-9 rounded-xl bg-card text-[13px] font-mono"
        value={draft.session_id}
        placeholder="留空将在请求时自动附带 ses_chatlens_..."
        onChange={event=>{setProbeError('');setProbeNotice('');onChange({...draft,session_id:event.target.value})}}
      />
    </div>}

    <div className="flex flex-wrap items-center gap-2 pt-1">
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="h-8 rounded-full text-xs"
        disabled={disabled||probing!==null}
        onClick={()=>void fetchModels()}
      >
        {probing==='models'?<Loader size={13}/>:<RefreshCw className="w-3.5 h-3.5"/>}
        拉取模型
      </Button>
      <Button
        type="button"
        size="sm"
        variant="outline"
        className="h-8 rounded-full text-xs"
        disabled={disabled||probing!==null}
        onClick={()=>void testConnection()}
      >
        {probing==='test'?<Loader size={13}/>:<Zap className="w-3.5 h-3.5"/>}
        测试连接
      </Button>
    </div>

    {probeNotice&&<p role="status" aria-live="polite" className="flex items-start gap-1.5 text-xs text-green-600 dark:text-green-400">
      <CheckCircle2 className="w-3.5 h-3.5 shrink-0 mt-0.5"/><span>{probeNotice}</span>
    </p>}
    {modelMismatchWarning&&<p role="status" aria-live="polite" className="flex items-start gap-1.5 text-xs text-amber-600 dark:text-amber-300">
      <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5"/><span>{modelMismatchWarning}</span>
    </p>}
    {probeError&&<p role="alert" className="text-xs text-red-600 dark:text-red-300">{probeError}</p>}
    {status.error&&<p role="alert" className="text-xs text-red-600 dark:text-red-300">{status.error}</p>}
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
        generation:buildSectionPatch(gen,genTimeout),
        decision:buildSectionPatch(dec,decTimeout),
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
        kind="generation"
        title="LLM 总结与多风格打趣"
        subtitle="用于客观总结、热门话题归纳，以及多风格复读群友打趣。"
        draft={gen}
        status={status.generation}
        presets={status.presets.generation}
        persistenceMode={status.persistence_mode}
        disabled={busy}
        onChange={setGen}
        onClearKey={()=>setGen({...gen,api_key:'',clear_api_key:true})}
      />
      <ProviderCard
        kind="decision"
        title="Jev 语义判重引擎"
        subtitle="基于局部向量检索候选，辨别同义复述、事件更新与前后矛盾。"
        draft={dec}
        status={status.decision}
        presets={status.presets.decision}
        persistenceMode={status.persistence_mode}
        disabled={busy}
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
