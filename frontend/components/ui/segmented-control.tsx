import {Fragment, type CSSProperties, type ReactNode} from 'react'

type Option<T> = {value:T} & ({label:ReactNode} | {trigger:(pressed:boolean)=>ReactNode})
type Props<T> = {
  label:string
  options:readonly Option<T>[]
  value:T
  onChange:(value:T)=>void
  disabled?:boolean
  className?:string
  slot?:string
}

export function SegmentedControl<T extends string>({label,options,value,onChange,disabled,className='',slot}:Props<T>) {
  const index=options.findIndex(item=>item.value===value)
  return <div slot={slot} className={'segment-viewport '+className}>
    <div role="group" aria-label={label} className="segments" style={{'--segment-index':index} as CSSProperties}>
      {options.map((item,i)=>'trigger' in item
        ? <Fragment key={item.value}>{item.trigger(i===index)}</Fragment>
        : <button key={item.value} type="button" aria-pressed={i===index} disabled={disabled}
            onClick={()=>onChange(item.value)}>{item.label}</button>)}
    </div>
  </div>
}
