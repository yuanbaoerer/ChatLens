import {beforeEach,describe,expect,it,vi} from 'vitest'
import {fireEvent,render,screen,waitFor,within} from '@testing-library/react'
import type {ChatlensProvidersStatus} from '@/types/chatlens'
import {ProviderSettings} from './ProviderSettings'

const mockCall=vi.fn()

vi.mock('./native',()=>({
  call:(action:string,payload?:unknown)=>mockCall(action,payload),
}))

function deferred<T>(){
  let resolve!:(value:T)=>void
  let reject!:(reason?:unknown)=>void
  const promise=new Promise<T>((res,rej)=>{resolve=res;reject=rej})
  return {promise,resolve,reject}
}

function makeStatus(overrides:Partial<ChatlensProvidersStatus>={}):ChatlensProvidersStatus{
  return {
    persistence_mode:'dpapi',
    available_ai_stages:['objective_roast','topics'],
    generation:{
      enabled:true,
      profile:'openai-compatible',
      endpoint:'https://api.example.com/v1/chat/completions',
      endpoint_host:'api.example.com',
      model:'gpt-4o-mini',
      api_key_env:'OPENAI_API_KEY',
      timeout_seconds:60,
      session_id:null,
      has_saved_key:true,
      has_session_key:false,
      has_env_key:false,
      key_source:'saved',
      ready:true,
      error:null,
    },
    decision:{
      enabled:false,
      profile:'opencode-jev',
      endpoint:'https://opencode.example.com/systemone',
      endpoint_host:'opencode.example.com',
      model:'jev-1.14',
      api_key_env:'OPENCODE_API_KEY',
      timeout_seconds:30,
      session_id:null,
      has_saved_key:false,
      has_session_key:false,
      has_env_key:false,
      key_source:'none',
      ready:false,
      error:null,
    },
    presets:{
      generation:[
        {
          id:'openai-compatible',
          label:'OpenAI 兼容接口',
          endpoint:'https://api.example.com/v1/chat/completions',
          default_model:'gpt-4o-mini',
          suggested_models:['gpt-4o-mini','gpt-4o'],
          api_key_env:'OPENAI_API_KEY',
          requires_endpoint:true,
        },
        {
          id:'opencode-go',
          label:'OpenCode Go',
          endpoint:'https://opencode.example.com/v1/chat/completions',
          default_model:'deepseek-v4.1-flash',
          suggested_models:['deepseek-v4.1-flash','glm-5.3'],
          api_key_env:'OPENCODE_API_KEY',
          requires_endpoint:false,
        },
      ],
      decision:[
        {
          id:'opencode-jev',
          label:'OpenCode Jev',
          endpoint:'https://opencode.example.com/systemone',
          default_model:'jev-1.14',
          suggested_models:['jev-1.14'],
          api_key_env:'OPENCODE_API_KEY',
          requires_endpoint:false,
        },
      ],
    },
    ...overrides,
  }
}

describe('ProviderSettings',()=>{
  beforeEach(()=>{
    mockCall.mockReset()
  })

  it('updates endpoint, model, and env defaults when switching preset', async ()=>{
    mockCall.mockResolvedValueOnce(makeStatus())
    render(<ProviderSettings/>)

    const trigger=await screen.findByRole('button',{name:/LLM 总结与多风格打趣预设/})
    fireEvent.keyDown(trigger,{key:'ArrowDown'})
    const option=await screen.findByRole('menuitem',{name:'OpenCode Go'})
    fireEvent.click(option)

    const genCard=screen.getByText('LLM 总结与多风格打趣').closest('div.rounded-2xl') as HTMLElement
    expect((within(genCard).getByLabelText('模型名称') as HTMLInputElement).value).toBe('deepseek-v4.1-flash')
    expect((within(genCard).getByLabelText(/Endpoint 地址/) as HTMLInputElement).value).toBe('https://opencode.example.com/v1/chat/completions')
    expect((within(genCard).getByLabelText('环境变量名') as HTMLInputElement).value).toBe('OPENCODE_API_KEY')
  })

  it('stages API key clear with pending badge, supports undo, and submits clear_api_key on save', async ()=>{
    const initial=makeStatus()
    const afterClear=makeStatus({
      generation:{
        ...initial.generation,
        has_saved_key:false,
        key_source:'none',
        ready:false,
      },
    })
    mockCall
      .mockResolvedValueOnce(initial)
      .mockResolvedValueOnce(afterClear)

    render(<ProviderSettings/>)
    const clearButton=await screen.findByRole('button',{name:'清除LLM 总结与多风格打趣密钥'})
    fireEvent.click(clearButton)

    expect(screen.getByText('保存后将清除已存密钥')).toBeTruthy()
    const undoButton=screen.getByRole('button',{name:'撤销清除'})
    fireEvent.click(undoButton)

    expect(screen.queryByText('保存后将清除已存密钥')).toBeNull()
    expect(screen.getByText('已加密保存')).toBeTruthy()

    fireEvent.click(screen.getByRole('button',{name:'清除LLM 总结与多风格打趣密钥'}))
    fireEvent.click(screen.getByRole('button',{name:'保存模型配置'}))

    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_providers_set',expect.objectContaining({
        generation:expect.objectContaining({clear_api_key:true}),
      }))
    })
  })

  it('renders accessible probe status and alerts, and clears probe feedback when draft changes', async ()=>{
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_providers_status')return makeStatus()
      if(action==='chatlens_providers_test'){
        if(mockCall.mock.calls.filter(c=>c[0]==='chatlens_providers_test').length===1){
          return {
            ok:true,
            kind:'generation',
            endpoint_host:'api.example.com',
            model_id:'gpt-4o-mini',
            latency_ms:42,
            used_session_header:false,
          }
        }
        throw new Error('上游返回 401 未授权')
      }
      return {}
    })

    render(<ProviderSettings/>)
    const testButtons=await screen.findAllByRole('button',{name:'测试连接'})
    fireEvent.click(testButtons[0])

    const notice=await screen.findByRole('status')
    expect(notice.textContent).toContain('连接已验证')
    expect(notice.textContent).toContain('42 ms')

    const genCard=screen.getByText('LLM 总结与多风格打趣').closest('div.rounded-2xl') as HTMLElement
    const modelInput=within(genCard).getByLabelText('模型名称') as HTMLInputElement
    fireEvent.change(modelInput,{target:{value:'gpt-4o'}})
    expect(screen.queryByRole('status')).toBeNull()

    fireEvent.click(testButtons[0])
    const alert=await screen.findByRole('alert')
    expect(alert.textContent).toContain('上游返回 401 未授权')
  })

  it('disables form inputs while saving to avoid edit-vs-save races', async ()=>{
    const saveDeferred=deferred<ChatlensProvidersStatus>()
    mockCall
      .mockResolvedValueOnce(makeStatus())
      .mockReturnValueOnce(saveDeferred.promise)

    render(<ProviderSettings/>)
    const saveButton=await screen.findByRole('button',{name:'保存模型配置'})
    const genCard=screen.getByText('LLM 总结与多风格打趣').closest('div.rounded-2xl') as HTMLElement
    const modelInput=within(genCard).getByLabelText('模型名称') as HTMLInputElement
    const enableSwitch=within(genCard).getByRole('switch',{name:'启用LLM 总结与多风格打趣'}) as HTMLButtonElement

    fireEvent.click(saveButton)

    expect(modelInput.disabled).toBe(true)
    expect(enableSwitch.disabled).toBe(true)
    expect((saveButton as HTMLButtonElement).disabled).toBe(true)

    saveDeferred.resolve(makeStatus())
    await waitFor(()=>{
      expect(modelInput.disabled).toBe(false)
      expect(enableSwitch.disabled).toBe(false)
    })
  })

  it('toggles json_mode, edits budget fields and extra_headers, rejects forbidden headers, and submits exact payload', async ()=>{
    const initial=makeStatus({
      generation:{
        ...makeStatus().generation,
        json_mode:true,
        max_calls:40,
        max_input_tokens:240000,
        max_output_tokens:24000,
        extra_headers:{'X-Initial':'one'},
      },
      decision:{
        ...makeStatus().decision,
        max_calls:200,
        extra_headers:{},
      },
    })
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_providers_status')return initial
      if(action==='chatlens_providers_set')return initial
      return {}
    })

    render(<ProviderSettings/>)
    const genCard=(await screen.findByText('LLM 总结与多风格打趣')).closest('div.rounded-2xl') as HTMLElement
    const decCard=screen.getByText('Jev 语义判重引擎').closest('div.rounded-2xl') as HTMLElement

    // Toggle json_mode off
    const jsonModeSwitch=within(genCard).getByRole('switch',{name:'启用 JSON Mode'})
    expect(jsonModeSwitch.getAttribute('aria-checked')).toBe('true')
    fireEvent.click(jsonModeSwitch)
    expect(jsonModeSwitch.getAttribute('aria-checked')).toBe('false')

    // Expand generation advanced settings
    fireEvent.click(within(genCard).getByRole('button',{name:/高级设置（预算与自定义请求头）/}))
    fireEvent.change(within(genCard).getByLabelText(/单次最大调用数/),{target:{value:'25'}})
    fireEvent.change(within(genCard).getByLabelText(/单次最大输入 Token/),{target:{value:'120000'}})
    fireEvent.change(within(genCard).getByLabelText(/单次最大输出 Token/),{target:{value:'8192'}})

    // Add forbidden header Authorization -> client warning & blocks save
    fireEvent.click(within(genCard).getByRole('button',{name:'添加请求头'}))
    fireEvent.change(within(genCard).getByLabelText('请求头名称 2'),{target:{value:'Authorization'}})
    fireEvent.change(within(genCard).getByLabelText('请求头值 2'),{target:{value:'Bearer secret'}})
    expect(within(genCard).getByRole('alert').textContent).toContain('禁止覆盖受保护请求头')

    fireEvent.click(screen.getByRole('button',{name:'保存模型配置'}))
    expect(mockCall).not.toHaveBeenCalledWith('chatlens_providers_set',expect.anything())

    // Replace forbidden header with valid one, add an empty row that gets stripped, delete initial row
    fireEvent.change(within(genCard).getByLabelText('请求头名称 2'),{target:{value:'X-Tenant-Id'}})
    fireEvent.change(within(genCard).getByLabelText('请求头值 2'),{target:{value:'team-a'}})
    fireEvent.click(within(genCard).getByRole('button',{name:'添加请求头'}))
    fireEvent.click(within(genCard).getByRole('button',{name:'删除请求头 1'}))

    // Expand decision advanced settings and update max_calls
    fireEvent.click(within(decCard).getByRole('button',{name:/高级设置（预算与自定义请求头）/}))
    fireEvent.change(within(decCard).getByLabelText(/单次最大调用数/),{target:{value:'350'}})

    fireEvent.click(screen.getByRole('button',{name:'保存模型配置'}))

    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_providers_set',{
        generation:expect.objectContaining({
          json_mode:false,
          max_calls:25,
          max_input_tokens:120000,
          max_output_tokens:8192,
          extra_headers:{'X-Tenant-Id':'team-a'},
        }),
        decision:expect.objectContaining({
          max_calls:350,
          extra_headers:{},
        }),
      })
    })
  })

  it('validates generation budget bounds client-side before saving', async ()=>{
    mockCall.mockResolvedValueOnce(makeStatus())
    render(<ProviderSettings/>)
    const genCard=(await screen.findByText('LLM 总结与多风格打趣')).closest('div.rounded-2xl') as HTMLElement
    fireEvent.click(within(genCard).getByRole('button',{name:/高级设置（预算与自定义请求头）/}))
    fireEvent.change(within(genCard).getByLabelText(/单次最大调用数/),{target:{value:'501'}})

    fireEvent.click(screen.getByRole('button',{name:'保存模型配置'}))
    expect(mockCall).not.toHaveBeenCalledWith('chatlens_providers_set',expect.anything())
    const alerts=screen.getAllByRole('alert')
    expect(alerts.some(el=>el.textContent?.includes('1 到 500'))).toBe(true)
  })

  it('renders and configures optional embedding card, supports ollama-local preset, probe, and save', async ()=>{
    const statusWithEmbedding=makeStatus({
      available_ai_stages:['objective_roast','topics','embedding'],
      embedding:{
        enabled:false,
        profile:'openai-compatible',
        endpoint:'https://api.openai.com/v1/embeddings',
        endpoint_host:'api.openai.com',
        model:'text-embedding-3-small',
        api_key_env:'OPENAI_API_KEY',
        timeout_seconds:30,
        has_saved_key:false,
        has_session_key:false,
        has_env_key:false,
        key_source:'none',
        ready:false,
        requires_api_key:true,
        error:null,
        extra_headers:{},
      },
      presets:{
        ...makeStatus().presets,
        embedding:[
          {
            id:'openai-compatible',
            label:'OpenAI 兼容向量接口',
            endpoint:'https://api.openai.com/v1/embeddings',
            default_model:'text-embedding-3-small',
            suggested_models:['text-embedding-3-small'],
            api_key_env:'OPENAI_API_KEY',
            requires_endpoint:true,
            requires_api_key:true,
          },
          {
            id:'ollama-local',
            label:'Ollama 本地向量',
            endpoint:'http://127.0.0.1:11434/v1/embeddings',
            default_model:'nomic-embed-text',
            suggested_models:['nomic-embed-text'],
            api_key_env:'OLLAMA_API_KEY',
            requires_endpoint:true,
            requires_api_key:false,
          },
        ],
      },
    })

    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_providers_status')return statusWithEmbedding
      if(action==='chatlens_providers_test'){
        return {
          ok:true,
          kind:'embedding',
          endpoint_host:'127.0.0.1',
          model_id:'nomic-embed-text',
          latency_ms:18,
          used_session_header:false,
        }
      }
      if(action==='chatlens_providers_set')return statusWithEmbedding
      return {}
    })

    render(<ProviderSettings/>)
    const embHeading=await screen.findByText('语义检索向量（Embedding，可选）')
    const embCard=embHeading.closest('div.rounded-2xl') as HTMLElement

    // Switch preset to ollama-local
    const presetBtn=within(embCard).getByRole('button',{name:/语义检索向量（Embedding，可选）预设/})
    fireEvent.keyDown(presetBtn,{key:'ArrowDown'})
    const ollamaOption=await screen.findByRole('menuitem',{name:'Ollama 本地向量'})
    fireEvent.click(ollamaOption)

    expect((within(embCard).getByLabelText('模型名称') as HTMLInputElement).value).toBe('nomic-embed-text')
    expect((within(embCard).getByLabelText(/Endpoint 地址/) as HTMLInputElement).value).toBe('http://127.0.0.1:11434/v1/embeddings')
    expect((within(embCard).getByLabelText('环境变量名') as HTMLInputElement).value).toBe('OLLAMA_API_KEY')

    // Enable embedding switch
    fireEvent.click(within(embCard).getByRole('switch',{name:'启用语义检索向量（Embedding，可选）'}))

    // Test connection with kind: 'embedding'
    fireEvent.click(within(embCard).getByRole('button',{name:'测试连接'}))
    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_providers_test',{
        kind:'embedding',
        config:expect.objectContaining({
          enabled:true,
          profile:'ollama-local',
          endpoint:'http://127.0.0.1:11434/v1/embeddings',
          model:'nomic-embed-text',
          api_key_env:'OLLAMA_API_KEY',
        }),
      })
    })
    expect(await within(embCard).findByRole('status')).toBeTruthy()

    // Save configuration including embedding patch
    fireEvent.click(screen.getByRole('button',{name:'保存模型配置'}))
    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_providers_set',expect.objectContaining({
        embedding:expect.objectContaining({
          enabled:true,
          profile:'ollama-local',
          endpoint:'http://127.0.0.1:11434/v1/embeddings',
          model:'nomic-embed-text',
        }),
      }))
    })
  })
})
