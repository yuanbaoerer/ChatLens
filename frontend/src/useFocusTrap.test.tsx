import {useState} from 'react'
import {describe,expect,it} from 'vitest'
import {fireEvent,render,screen} from '@testing-library/react'
import {useFocusTrap} from './useFocusTrap'

function Modal({open,onClose}:{open:boolean;onClose:()=>void}){
  const ref=useFocusTrap<HTMLDivElement>(open)
  if(!open)return null
  return <div ref={ref} tabIndex={-1} role="dialog" aria-modal="true">
    <button type="button" onClick={onClose}>关闭</button>
    <button type="button">第二项</button>
  </div>
}

function Harness(){
  const [open,setOpen]=useState(false)
  return <>
    <button type="button" onClick={()=>setOpen(true)}>打开</button>
    <Modal open={open} onClose={()=>setOpen(false)}/>
    <button type="button">页面外</button>
  </>
}

function AutoFocusModal({open}:{open:boolean}){
  const ref=useFocusTrap<HTMLDivElement>(open)
  if(!open)return null
  return <div ref={ref} tabIndex={-1}>
    <button type="button">第一项</button>
    <button type="button" autoFocus>安全操作</button>
  </div>
}

describe('useFocusTrap', () => {
  it('preserves an explicit autoFocus target inside the modal', () => {
    render(<AutoFocusModal open/>)
    expect(document.activeElement).toBe(screen.getByRole('button',{name:'安全操作'}))
  })

  it('focuses the first control, traps Tab and restores the trigger', () => {
    render(<Harness/>)
    const trigger=screen.getByRole('button',{name:'打开'})
    trigger.focus()
    fireEvent.click(trigger)

    const close=screen.getByRole('button',{name:'关闭'})
    const second=screen.getByRole('button',{name:'第二项'})
    expect(document.activeElement).toBe(close)

    fireEvent.keyDown(close,{key:'Tab',shiftKey:true})
    expect(document.activeElement).toBe(second)

    fireEvent.keyDown(second,{key:'Tab'})
    expect(document.activeElement).toBe(close)

    fireEvent.click(close)
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(document.activeElement).toBe(trigger)
  })
})
