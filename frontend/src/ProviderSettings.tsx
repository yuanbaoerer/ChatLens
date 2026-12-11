import {useEffect,useId,useState} from 'react'
import {AlertTriangle,CheckCircle2,ChevronDown,ChevronUp,KeyRound,Loader,Plus,RefreshCw,Sparkles,Trash2,Zap} from 'lucide-react'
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

type ProviderKind='generation'|'decision'|'embedding'

interface HeaderRow{
  id:string
  name:string
  value:string
}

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
  json_mode:boolean
  max_calls:string
  max_input_tokens:string
  max_output_tokens:string
  extra_headers:HeaderRow[]
}

const FORBIDDEN_HEADER_NAMES:Record<string,true>={
  authorization:true,
  host:true,
  'content-length':true,
  'content-type':true,
  'x-api-key':true,
  'x-opencode-session':true,
}
const HEADER_NAME_RE=/^[A-Za-z0-9-]{1,64}$/
const CONTROL_CHAR_RE=/[\x00-\x1f\x7f]/

let headerSeq=0
function makeHeaderRow(name='',value=''):HeaderRow{
  return {id:`hdr-${++headerSeq}`,name,value}
}

function parseExtraHeaders(rows:HeaderRow[]):{headers:Record<string,string>;error:string|null}{
  const nonEmpty=rows.filter(row=>row.name.trim()!==''||row.value.trim()!=='')
  if(nonEmpty.length>8){
    return {headers:{},error:'自定义请求头最多支持 8 条'}
  }
  const headers:Record<string,string>={}
  const seenLower=new Set<string>()
  for(const row of nonEmpty){
    const name=row.name.trim()
    const value=row.value.trim()
    if(!name){
      return {headers:{},error:'存在填写了请求头值但请求头名称为空的行'}
    }
    if(!HEADER_NAME_RE.test(name)){
      return {headers:{},error:`请求头名称「${name}」格式无效（仅支持 1-64 位字母、数字或连字符）`}
    }
    const lower=name.toLowerCase()
    if(Object.hasOwn(FORBIDDEN_HEADER_NAMES,lower)){
      return {headers:{},error:`禁止覆盖受保护请求头「${name}」`}
    }
    if(seenLower.has(lower)){
      return {headers:{},error:`自定义请求头「${name}」重复`}
    }
    if(CONTROL_CHAR_RE.test(row.value)||value.length>256){
      return {headers:{},error:`请求头「${name}」的值包含控制字符或超过 256 个字符`}
    }
    seenLower.add(lower)
    headers[name]=value
  }
  return {headers,error:null}
}

function parseBoundedInt(raw:string,label:string,min:number,max:number):number{
  const trimmed=raw.trim()
  if(!trimmed){
    throw new Error(`${label}不能为空，需在 ${min} 到 ${max} 之间`)
  }
  const parsed=Number(trimmed)
  if(!Number.isInteger(parsed)||parsed<min||parsed>max){
    throw new Error(`${label}需为 ${min} 到 ${max} 之间的整数`)
  }
  return parsed
}

function getBudgetValidationError(kind:ProviderKind,draft:SectionDraft):string|null{
  try{
    if(kind==='generation'){
      parseBoundedInt(draft.max_calls,'单次最大调用数',1,500)
      parseBoundedInt(draft.max_input_tokens,'单次最大输入 Token',1000,2_000_000)
      parseBoundedInt(draft.max_output_tokens,'单次最大输出 Token',256,200_000)
    }else if(kind==='decision'){
      parseBoundedInt(draft.max_calls,'单次最大调用数',1,2000)
    }
    return null
  }catch(reason){
    return (reason as Error).message
  }
}

function toDraft(status:ChatlensProviderSectionStatus,kind:ProviderKind):SectionDraft{
  const defaultTimeout=kind==='generation'?60:30
  return {
    enabled:status.enabled,
    profile:status.profile,
    endpoint:status.endpoint||'',
    model:status.model||'',
    api_key_env:status.api_key_env||'',
    timeout_seconds:String(status.timeout_seconds||defaultTimeout),
    session_id:status.session_id||'',
    api_key:'',
    clear_api_key:false,
    json_mode:status.json_mode??true,
    max_calls:String(status.max_calls??(kind==='generation'?40:200)),
    max_input_tokens:String(status.max_input_tokens??240000),
    max_output_tokens:String(status.max_output_tokens??24000),
    extra_headers:Object.entries(status.extra_headers||{}).map(([name,value])=>makeHeaderRow(name,value)),
  }
}

function buildValidatedSectionPatch(kind:ProviderKind,draft:SectionDraft){
  const maxTimeout=kind==='generation'?180:120
  const timeoutLabel=kind==='generation'?'LLM 超时时间':kind==='decision'?'Jev 超时时间':'Embedding 超时时间'
  const timeout=Number(draft.timeout_seconds)
  if(!Number.isFinite(timeout)||timeout<5||timeout>maxTimeout){
    throw new Error(`${timeoutLabel}需在 5 到 ${maxTimeout} 秒之间`)
  }
  const {headers,error:headerError}=parseExtraHeaders(draft.extra_headers)
  if(headerError){
    throw new Error(headerError)
  }
  const base={
    enabled:draft.enabled,
    profile:draft.profile,
    endpoint:draft.endpoint.trim()||null,
    model:draft.model.trim(),
    api_key_env:draft.api_key_env.trim(),
    timeout_seconds:timeout,
    clear_api_key:draft.clear_api_key,
    extra_headers:headers,
    ...(draft.api_key.trim()?{api_key:draft.api_key.trim()}:{}),
  }
  if(kind==='generation'){
    return {
      ...base,
      session_id:draft.session_id.trim()||null,
      json_mode:draft.json_mode,
      max_calls:parseBoundedInt(draft.max_calls,'LLM 单次最大调用数',1,500),
      max_input_tokens:parseBoundedInt(draft.max_input_tokens,'LLM 单次最大输入 Token',1000,2_000_000),
      max_output_tokens:parseBoundedInt(draft.max_output_tokens,'LLM 单次最大输出 Token',256,200_000),
    }
  }
  if(kind==='decision'){
    return {
      ...base,
      session_id:draft.session_id.trim()||null,
      max_calls:parseBoundedInt(draft.max_calls,'Jev 单次最大调用数',1,2000),
    }
  }
  return base
}

function keyBadge(section:ChatlensProviderSectionStatus,persistenceMode:'dpapi'|'session_only',clearPending=false){
  if(clearPending)return {label:'保存后将清除已存密钥',variant:'destructive' as const}
  if(section.has_saved_key)return {label:'已加密保存',variant:'secondary' as const}
  if(section.has_session_key)return {label:'仅本次会话有效',variant:'secondary' as const}
  if(section.has_env_key)return {label:'环境变量已就绪',variant:'secondary' as const}
  if(section.requires_api_key===false)return {label:'本地可免密钥',variant:'outline' as const}
  return {
    label:persistenceMode==='dpapi'?'未设置密钥':'未设置（可填或走环境变量）',
    variant:'outline' as const,
  }
}

function ProviderCard({
  kind,title,subtitle,draft,status,presets,persistenceMode,disabled=false,onChange,onClearKey,
}:{
  kind:ProviderKind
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
  const [advancedOpen,setAdvancedOpen]=useState(false)

  const modelChoices=fetchedModels.length>0?fetchedModels:(selectedPreset?.suggested_models||[])
  const isOpencode=draft.profile.startsWith('opencode-')
  const maxTimeout=kind==='generation'?180:120
  const headerValidation=parseExtraHeaders(draft.extra_headers)
  const budgetError=getBudgetValidationError(kind,draft)
  const requiresApiKey=selectedPreset?.requires_api_key??status.requires_api_key??true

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
      const result:ChatlensProviderModelsResult=await call('chatlens_providers_models',{
        kind,
        config:buildValidatedSectionPatch(kind,draft),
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
      const protocolName=kind==='generation'?'chat-completions':kind==='decision'?'systemone':'embeddings'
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
      const result:ChatlensProviderTestResult=await call('chatlens_providers_test',{
        kind,
        config:buildValidatedSectionPatch(kind,draft),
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
        placeholder={selectedPreset?.endpoint||(kind==='embedding'?'https://api.openai.com/v1/embeddings':'https://api.example.com/v1/chat/completions')}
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
      {kind==='embedding'&&draft.profile==='ollama-local'&&<p className="text-[11px] text-muted-foreground leading-relaxed">
        本地 Ollama 示例：http://127.0.0.1:11434/v1/embeddings（默认无需 API Key，外发前仍会对群聊文本脱敏）。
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
                : (requiresApiKey?'留空则读取环境变量':'本地模型可留空或按需填写')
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

    {kind==='generation'&&<div className="flex items-start justify-between gap-3 rounded-xl border border-border/70 bg-card/60 px-3 py-2 text-xs">
      <div className="space-y-0.5 min-w-0">
        <label htmlFor={`${baseId}-json-mode`} className="block font-medium text-foreground">
          启用 JSON Mode
        </label>
        <p className="text-[11px] text-muted-foreground leading-relaxed">
          关闭可兼容不支持 response_format 的本地/Ollama 模型
        </p>
      </div>
      <Switch
        id={`${baseId}-json-mode`}
        aria-label="启用 JSON Mode"
        disabled={disabled}
        checked={draft.json_mode}
        onCheckedChange={json_mode=>{
          setProbeError('');setProbeNotice('')
          onChange({...draft,json_mode})
        }}
      />
    </div>}

    <div className="rounded-xl border border-border/70 bg-card/50">
      <button
        type="button"
        aria-expanded={advancedOpen}
        aria-controls={`${baseId}-advanced`}
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-xs font-medium text-foreground hover:bg-muted/30 rounded-xl transition-colors"
        onClick={()=>setAdvancedOpen(open=>!open)}
      >
        <span>{kind==='embedding'?'高级设置（自定义请求头）':'高级设置（预算与自定义请求头）'}</span>
        {advancedOpen?<ChevronUp className="w-3.5 h-3.5 text-muted-foreground"/>:<ChevronDown className="w-3.5 h-3.5 text-muted-foreground"/>}
      </button>
      {advancedOpen&&<div id={`${baseId}-advanced`} className="border-t border-border/60 px-3 py-3 space-y-3 text-xs">
        {kind==='generation'&&<div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
          <div className="space-y-1">
            <label htmlFor={`${baseId}-max-calls`} className="block text-muted-foreground whitespace-nowrap">
              单次最大调用数 (1–500)
            </label>
            <Input
              id={`${baseId}-max-calls`}
              type="number"
              min={1}
              max={500}
              disabled={disabled}
              className="h-8 rounded-lg bg-card text-xs tabular-nums"
              value={draft.max_calls}
              onChange={event=>{setProbeError('');setProbeNotice('');onChange({...draft,max_calls:event.target.value})}}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor={`${baseId}-max-input-tokens`} className="block text-muted-foreground whitespace-nowrap">
              单次最大输入 Token
            </label>
            <Input
              id={`${baseId}-max-input-tokens`}
              type="number"
              min={1000}
              max={2000000}
              disabled={disabled}
              className="h-8 rounded-lg bg-card text-xs tabular-nums"
              value={draft.max_input_tokens}
              onChange={event=>{setProbeError('');setProbeNotice('');onChange({...draft,max_input_tokens:event.target.value})}}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor={`${baseId}-max-output-tokens`} className="block text-muted-foreground whitespace-nowrap">
              单次最大输出 Token
            </label>
            <Input
              id={`${baseId}-max-output-tokens`}
              type="number"
              min={256}
              max={200000}
              disabled={disabled}
              className="h-8 rounded-lg bg-card text-xs tabular-nums"
              value={draft.max_output_tokens}
              onChange={event=>{setProbeError('');setProbeNotice('');onChange({...draft,max_output_tokens:event.target.value})}}
            />
          </div>
        </div>}
        {kind==='decision'&&<div className="space-y-1 max-w-[220px]">
          <label htmlFor={`${baseId}-max-calls`} className="block text-muted-foreground whitespace-nowrap">
            单次最大调用数 (1–2000)
          </label>
          <Input
            id={`${baseId}-max-calls`}
            type="number"
            min={1}
            max={2000}
            disabled={disabled}
            className="h-8 rounded-lg bg-card text-xs tabular-nums"
            value={draft.max_calls}
            onChange={event=>{setProbeError('');setProbeNotice('');onChange({...draft,max_calls:event.target.value})}}
          />
        </div>}
        {budgetError&&<p role="alert" className="text-[11px] text-red-600 dark:text-red-300">{budgetError}</p>}
        <div className="space-y-2">
          <div className="flex items-center justify-between gap-2">
            <span className="text-muted-foreground">自定义请求头（最多 8 条）</span>
            <Button
              type="button"
              size="sm"
              variant="outline"
              className="h-7 rounded-full px-2.5 text-[11px]"
              disabled={disabled||draft.extra_headers.length>=8}
              onClick={()=>{
                setProbeError('');setProbeNotice('')
                onChange({...draft,extra_headers:[...draft.extra_headers,makeHeaderRow()]})
              }}
            >
              <Plus className="w-3 h-3"/>添加请求头
            </Button>
          </div>
          {draft.extra_headers.length===0&&<p className="text-[11px] text-muted-foreground">
            未配置自定义请求头；空行会在保存或测试时自动忽略。
          </p>}
          {draft.extra_headers.map((row,index)=><div key={row.id} className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] items-center gap-2">
            <Input
              aria-label={`请求头名称 ${index+1}`}
              disabled={disabled}
              placeholder="Header Name"
              className="h-8 rounded-lg bg-card text-xs font-mono"
              value={row.name}
              onChange={event=>{
                const nextName=event.target.value
                setProbeError('');setProbeNotice('')
                onChange({
                  ...draft,
                  extra_headers:draft.extra_headers.map(item=>item.id===row.id?{...item,name:nextName}:item),
                })
              }}
            />
            <Input
              aria-label={`请求头值 ${index+1}`}
              disabled={disabled}
              placeholder="Header Value"
              className="h-8 rounded-lg bg-card text-xs font-mono"
              value={row.value}
              onChange={event=>{
                const nextVal=event.target.value
                setProbeError('');setProbeNotice('')
                onChange({
                  ...draft,
                  extra_headers:draft.extra_headers.map(item=>item.id===row.id?{...item,value:nextVal}:item),
                })
              }}
            />
            <Button
              type="button"
              size="icon"
              variant="ghost"
              disabled={disabled}
              aria-label={`删除请求头 ${index+1}`}
              className="h-8 w-8 rounded-lg text-muted-foreground hover:text-destructive"
              onClick={()=>{
                setProbeError('');setProbeNotice('')
                onChange({
                  ...draft,
                  extra_headers:draft.extra_headers.filter(item=>item.id!==row.id),
                })
              }}
            >
              <Trash2 className="w-3.5 h-3.5"/>
            </Button>
          </div>)}
          {headerValidation.error&&<p role="alert" className="text-[11px] text-red-600 dark:text-red-300">
            {headerValidation.error}
          </p>}
        </div>
      </div>}
    </div>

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
  const [emb,setEmb]=useState<SectionDraft|null>(null)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')

  const apply=(next:ChatlensProvidersStatus)=>{
    setStatus(next)
    setGen(toDraft(next.generation,'generation'))
    setDec(toDraft(next.decision,'decision'))
    setEmb(next.embedding?toDraft(next.embedding,'embedding'):null)
  }

  useEffect(()=>{
    if(demo){setStatus(null);setGen(null);setDec(null);setEmb(null);setError('');return}
    let cancelled=false
    void call('chatlens_providers_status')
      .then(data=>{if(!cancelled)apply(data)})
      .catch(reason=>{if(!cancelled)setError((reason as Error).message)})
    return()=>{cancelled=true}
  },[demo])

  const save=async()=>{
    if(!gen||!dec)return
    let payload:Record<string,unknown>
    try{
      payload={
        generation:buildValidatedSectionPatch('generation',gen),
        decision:buildValidatedSectionPatch('decision',dec),
        ...(status?.embedding&&emb?{embedding:buildValidatedSectionPatch('embedding',emb)}:{}),
      }
    }catch(reason){
      setError((reason as Error).message)
      return
    }
    setBusy(true);setError('')
    try{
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
      {status.embedding&&emb&&<ProviderCard
        kind="embedding"
        title="语义检索向量（Embedding，可选）"
        subtitle="默认关闭，使用本地确定性哈希检索（零联网）；启用后可在分析页按需勾选语义向量检索（外发前仍脱敏）"
        draft={emb}
        status={status.embedding}
        presets={status.presets.embedding||[]}
        persistenceMode={status.persistence_mode}
        disabled={busy}
        onChange={setEmb}
        onClearKey={()=>setEmb({...emb,api_key:'',clear_api_key:true})}
      />}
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
