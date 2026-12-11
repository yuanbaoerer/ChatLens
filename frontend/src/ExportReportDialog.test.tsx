import {beforeEach,describe,expect,it,vi} from 'vitest'
import {fireEvent,render,screen,waitFor} from '@testing-library/react'
import type {ChatlensExportPreview,ChatlensExportResult} from '@/types/chatlens'
import {ExportReportDialog} from './ExportReportDialog'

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

function makePreview(overrides:Partial<ChatlensExportPreview>={}):ChatlensExportPreview{
  return {
    format:'png',
    destination:'local_export_dir',
    redact:true,
    included_sections:['coverage','activity'],
    excluded_data:['raw_message_text'],
    warnings:['pseudonymization_is_not_anonymization_review_before_sharing'],
    estimated_bytes:1024,
    ...overrides,
  }
}

describe('ExportReportDialog',()=>{
  beforeEach(()=>{
    mockCall.mockReset()
  })

  it('triggers preview on format and redaction changes and disables save while previewing', async ()=>{
    const first=deferred<ChatlensExportPreview>()
    const second=deferred<ChatlensExportPreview>()
    mockCall
      .mockReturnValueOnce(first.promise)
      .mockReturnValueOnce(second.promise)

    render(
      <ExportReportDialog
        open
        onOpenChange={vi.fn()}
        runId="run_1"
      />,
    )

    const saveButton=screen.getByRole('button',{name:'保存到导出位置'}) as HTMLButtonElement
    expect(saveButton.disabled).toBe(true)
    expect(screen.getByText('正在生成脱敏与体积预览…')).toBeTruthy()

    first.resolve(makePreview({estimated_bytes:1536}))
    await waitFor(()=>{
      expect(saveButton.disabled).toBe(false)
      expect(screen.getByText(/1\.5 KB/)).toBeTruthy()
    })

    fireEvent.click(screen.getByRole('checkbox',{name:'默认脱敏文本与链接'}))
    expect(saveButton.disabled).toBe(true)
    expect(mockCall).toHaveBeenLastCalledWith('chatlens_export_preview',expect.objectContaining({
      run_id:'run_1',
      format:'png',
      options:expect.objectContaining({redact:false}),
    }))

    second.resolve(makePreview({redact:false,estimated_bytes:3072}))
    await waitFor(()=>{
      expect(saveButton.disabled).toBe(false)
      expect(screen.getByText(/未脱敏/)).toBeTruthy()
      expect(screen.getByText(/3\.0 KB/)).toBeTruthy()
    })
  })

  it('ignores stale preview responses arriving out of order', async ()=>{
    const pngPreview=deferred<ChatlensExportPreview>()
    const jsonPreview=deferred<ChatlensExportPreview>()
    mockCall
      .mockReturnValueOnce(pngPreview.promise)
      .mockReturnValueOnce(jsonPreview.promise)

    render(
      <ExportReportDialog
        open
        onOpenChange={vi.fn()}
        runId="run_1"
      />,
    )

    const formatTrigger=screen.getByRole('button',{name:/导出格式/})
    fireEvent.keyDown(formatTrigger,{key:'ArrowDown'})
    fireEvent.click(await screen.findByRole('menuitem',{name:'JSON 结构化数据'}))

    jsonPreview.resolve(makePreview({format:'json',estimated_bytes:2048}))
    await waitFor(()=>{
      expect(screen.getByText(/2\.0 KB/)).toBeTruthy()
    })

    pngPreview.resolve(makePreview({format:'png',estimated_bytes:999999}))
    await waitFor(()=>{
      expect(screen.getByText(/2\.0 KB/)).toBeTruthy()
    })
    expect(screen.queryByText(/976\.6 KB/)).toBeNull()
  })

  it('invokes chatlens_export_save and renders the saved file path', async ()=>{
    const saved:ChatlensExportResult={
      run_id:'run_1',
      format:'png',
      redaction_preview:makePreview(),
      path:'C:/Exports/chatlens-run_1.png',
      filename:'chatlens-run_1.png',
      bytes:1024,
    }
    mockCall
      .mockResolvedValueOnce(makePreview())
      .mockResolvedValueOnce(saved)

    const onOpenOutput=vi.fn()
    render(
      <ExportReportDialog
        open
        onOpenChange={vi.fn()}
        runId="run_1"
        onOpenOutput={onOpenOutput}
      />,
    )

    const saveButton=await screen.findByRole('button',{name:'保存到导出位置'})
    await waitFor(()=>expect((saveButton as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(saveButton)

    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_export_save',expect.objectContaining({
        run_id:'run_1',
        format:'png',
      }))
      expect(screen.getByText('C:/Exports/chatlens-run_1.png')).toBeTruthy()
    })

    fireEvent.click(screen.getByRole('button',{name:'打开导出位置'}))
    expect(onOpenOutput).toHaveBeenCalledTimes(1)
  })

  it('forwards include_canonical_urls, title, and redact_terms to preview and save while keeping default preview fast', async ()=>{
    const saved:ChatlensExportResult={
      run_id:'run_1',
      format:'html',
      redaction_preview:makePreview({format:'html'}),
      path:'C:/Exports/custom.html',
      filename:'custom.html',
      bytes:2048,
    }
    mockCall.mockImplementation(async (action:string)=>{
      if(action==='chatlens_export_preview')return makePreview({preview_data_url:null})
      if(action==='chatlens_export_save')return saved
      return {}
    })

    render(
      <ExportReportDialog
        open
        onOpenChange={vi.fn()}
        runId="run_1"
      />,
    )

    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_export_preview',expect.objectContaining({
        run_id:'run_1',
        format:'png',
        options:expect.objectContaining({
          include_canonical_urls:false,
          render_preview:false,
        }),
      }))
    })

    fireEvent.click(screen.getByRole('checkbox',{name:'保留链接地址（含规范 URL）'}))
    fireEvent.change(screen.getByLabelText('自定义报告标题'),{target:{value:'  周末群聊日报  '}})
    fireEvent.change(screen.getByLabelText(/额外脱敏词/),{target:{value:'机密词A, 机密词B\n机密词A'}})

    await waitFor(()=>{
      expect(mockCall).toHaveBeenLastCalledWith('chatlens_export_preview',expect.objectContaining({
        options:expect.objectContaining({
          include_canonical_urls:true,
          title:'周末群聊日报',
          redact_terms:['机密词A','机密词B'],
          render_preview:false,
        }),
      }))
    })

    const saveButton=screen.getByRole('button',{name:'保存到导出位置'}) as HTMLButtonElement
    await waitFor(()=>expect(saveButton.disabled).toBe(false))
    fireEvent.click(saveButton)

    await waitFor(()=>{
      expect(mockCall).toHaveBeenCalledWith('chatlens_export_save',expect.objectContaining({
        run_id:'run_1',
        format:'png',
        options:expect.objectContaining({
          include_canonical_urls:true,
          title:'周末群聊日报',
          redact_terms:['机密词A','机密词B'],
        }),
      }))
    })
  })

  it('renders on-demand PNG poster preview and clears stale image when options change', async ()=>{
    mockCall.mockImplementation(async (action:string,payload?:any)=>{
      if(action==='chatlens_export_preview'){
        if(payload?.options?.render_preview){
          return makePreview({
            format:'png',
            estimated_bytes:4096,
            preview_data_url:'data:image/png;base64,POSTER123',
          })
        }
        return makePreview({format:'png',estimated_bytes:1024,preview_data_url:null})
      }
      return {}
    })

    render(
      <ExportReportDialog
        open
        onOpenChange={vi.fn()}
        runId="run_1"
      />,
    )

    const previewBtn=await screen.findByRole('button',{name:'生成海报预览'})
    await waitFor(()=>expect((previewBtn as HTMLButtonElement).disabled).toBe(false))
    expect(screen.queryByAltText('PNG 总结海报预览')).toBeNull()

    fireEvent.click(previewBtn)

    const img=await screen.findByAltText('PNG 总结海报预览') as HTMLImageElement
    expect(img.src).toBe('data:image/png;base64,POSTER123')
    expect(mockCall).toHaveBeenCalledWith('chatlens_export_preview',expect.objectContaining({
      run_id:'run_1',
      format:'png',
      options:expect.objectContaining({render_preview:true}),
    }))

    // Toggling an option clears stale preview image and keeps auto-preview fast (render_preview: false)
    fireEvent.click(screen.getByRole('checkbox',{name:'保留群友化名（u_xxxx）'}))
    await waitFor(()=>{
      expect(screen.queryByAltText('PNG 总结海报预览')).toBeNull()
    })
    expect(mockCall).toHaveBeenLastCalledWith('chatlens_export_preview',expect.objectContaining({
      options:expect.objectContaining({
        include_member_pseudonyms:true,
        render_preview:false,
      }),
    }))
  })
})
