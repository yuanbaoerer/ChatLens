"use client"

import { cn } from "@/lib/utils"
import { Check } from "lucide-react"

interface SelectionCheckboxProps {
  checked: boolean
  label: string
  disabled?: boolean
  title?: string
  showLabel?: boolean
  onCheckedChange: (checked: boolean) => void
}

export function SelectionCheckbox({ checked, label, disabled, title, showLabel, onCheckedChange }: SelectionCheckboxProps) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      title={title}
      className={showLabel ? "selection-checkbox selection-checkbox-labeled" : "selection-checkbox"}
      onClick={(event) => {
        event.stopPropagation()
        onCheckedChange(!checked)
      }}
    >
      <span className="selection-checkbox-mark" aria-hidden="true">
        <Check size={14} strokeWidth={2.5} />
      </span>
      {showLabel && <span>{label}</span>}
    </button>
  )
}

export function BatchSelectionCheckbox({ visible, className, ...props }: SelectionCheckboxProps & {
  visible: boolean
  className?: string
}) {
  return (
    <div className={cn("batch-selection-slot", className)} data-visible={visible} inert={!visible}>
      <SelectionCheckbox {...props} />
    </div>
  )
}
