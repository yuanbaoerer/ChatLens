import {describe,expect,it,vi} from 'vitest'
import {fireEvent,render,screen,waitFor} from '@testing-library/react'
import {SearchableSelect} from './SearchableSelect'

const options = [
  {value: 'a', label: 'Alpha', meta: '1'},
  {value: 'b', label: 'Beta', meta: '2'},
  {value: 'c', label: 'Gamma', meta: '3'},
]

function openSelect() {
  fireEvent.click(screen.getByRole('button', {name: '选择模型，Alpha'}))
}

async function input() {
  const element = await screen.findByRole('combobox', {name: '选择模型搜索'})
  await waitFor(() => expect(document.activeElement).toBe(element))
  return element
}

describe('SearchableSelect keyboard navigation', () => {
  it('moves the active option with arrow keys and selects with Enter', async () => {
    const onChange = vi.fn()
    render(<SearchableSelect value="a" onChange={onChange} options={options} ariaLabel="选择模型"/>)
    openSelect()
    const search = await input()

    fireEvent.keyDown(search, {key: 'ArrowDown'})
    expect(search.getAttribute('aria-activedescendant')).toMatch(/-option-1$/)
    fireEvent.keyDown(search, {key: 'Enter'})

    expect(onChange).toHaveBeenCalledWith('b')
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(document.activeElement).toBe(
      screen.getByRole('button', {name: '选择模型，Alpha'}),
    )
  })

  it('supports Home, End and Enter on filtered results', async () => {
    const onChange = vi.fn()
    const {rerender} = render(
      <SearchableSelect value="a" onChange={onChange} options={options} ariaLabel="选择模型"/>,
    )
    openSelect()
    const search = await input()

    fireEvent.keyDown(search, {key: 'End'})
    fireEvent.keyDown(search, {key: 'Enter'})
    expect(onChange).toHaveBeenLastCalledWith('c')

    rerender(<SearchableSelect value="a" onChange={onChange} options={options} ariaLabel="选择模型"/>)
    openSelect()
    const filtered = await input()
    fireEvent.change(filtered, {target: {value: 'Gamma'}})
    expect(screen.queryByRole('option', {name: /Alpha/})).toBeNull()
    fireEvent.keyDown(filtered, {key: 'Enter'})
    expect(onChange).toHaveBeenLastCalledWith('c')

    rerender(<SearchableSelect value="a" onChange={onChange} options={options} ariaLabel="选择模型"/>)
    openSelect()
    const empty = await input()
    fireEvent.change(empty, {target: {value: 'No matching option'}})
    fireEvent.keyDown(empty, {key: 'ArrowDown'})
    expect(empty.getAttribute('aria-activedescendant')).toBeNull()
  })

  it('closes on Escape and returns focus to the trigger', async () => {
    render(<SearchableSelect value="a" onChange={vi.fn()} options={options} ariaLabel="选择模型"/>)
    openSelect()
    const search = await input()
    const trigger = screen.getByRole('button', {name: '选择模型，Alpha'})

    fireEvent.keyDown(search, {key: 'Escape'})

    expect(screen.queryByRole('listbox')).toBeNull()
    expect(document.activeElement).toBe(trigger)
  })

  it('closes when focus moves outside the menu', async () => {
    render(<>
      <SearchableSelect value="a" onChange={vi.fn()} options={options} ariaLabel="选择模型"/>
      <button type="button">outside</button>
    </>)
    openSelect()
    await input()

    fireEvent.focus(screen.getByRole('button', {name: 'outside'}))

    expect(screen.queryByRole('listbox')).toBeNull()
  })
})
