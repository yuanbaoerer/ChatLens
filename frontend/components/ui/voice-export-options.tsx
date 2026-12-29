import {SegmentedControl} from './segmented-control'
import {toggleSkipResourceType, type SkipDownloadResourceType} from '@/lib/skip-resource-types'

const modes = {
  off: ['仅语音', '保留原语音，不转写文字。'],
  both: ['语音和文字', '保留原语音并在本机转写，导出会花更长时间。'],
  text: ['仅文字', '仅保存转写结果，不保存音频。转写需要时间，识别结果可能有误。'],
  skip: ['跳过语音', '不提取语音文件，保留对应的记录。'],
}
export type VoiceMode = keyof typeof modes

export function voiceExportOptions(mode: VoiceMode, skipped?: SkipDownloadResourceType[]) {
  return {
    voiceTranscription: mode === 'skip' ? 'off' as const : mode,
    skipDownloadResourceTypes: toggleSkipResourceType(skipped, 'audio', mode === 'skip') || [],
  }
}

type Props = {
  value: VoiceMode
  onChange: (value: VoiceMode) => void
  disabled: boolean
  quick?: boolean
}

export function VoiceExportOptions({value, onChange, disabled, quick}: Props) {
  return <>
    <div className="flex items-center gap-4">
      <h3 className="shrink-0 text-[13px] font-medium">语音转文字</h3>
      <SegmentedControl label="语音导出方式" className="min-w-0" value={value} onChange={onChange} disabled={disabled||quick}
        options={(Object.keys(modes) as VoiceMode[]).map(mode=>({value:mode,label:modes[mode][0]}))}/>
    </div>
    <p className="text-xs text-muted-foreground leading-relaxed">{quick?'快速导出会跳过语音和转写。':modes[value][1]}</p>
  </>
}
