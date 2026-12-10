import {afterEach} from 'vitest'
import {cleanup} from '@testing-library/react'

afterEach(() => cleanup())

if (!globalThis.requestAnimationFrame) {
  globalThis.requestAnimationFrame = (callback) => window.setTimeout(() => callback(Date.now()), 0)
  globalThis.cancelAnimationFrame = (handle) => window.clearTimeout(handle)
}
