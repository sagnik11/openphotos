/**
 * The layout worker's message protocol: a tiny request/response RPC over `postMessage` (no library). Every request
 * has an id; the worker answers each in order with the same id. Results travel as transferred buffers.
 */
import { LayoutEngine, transferables, type LayoutOptions, type LayoutResult, type PatchOp } from './layout'

export type LayoutRequest =
  | { id: number; op: 'load'; keys: Float64Array; aspects: Uint16Array; traits?: Uint8Array }
  | { id: number; op: 'layout'; options: LayoutOptions }
  | { id: number; op: 'patch'; ops: PatchOp[] }

export type LayoutReply =
  | { id: number; ok: true; result: LayoutResult | null }
  | { id: number; ok: false; message: string }

/** What the worker runs for each message; also used in-process when no worker can be made, and in tests. */
export function createLayoutHandler(engine = new LayoutEngine()) {
  return (request: LayoutRequest): { reply: LayoutReply; transfer: ArrayBuffer[] } => {
    try {
      let result: LayoutResult | null
      if (request.op === 'load') result = engine.load(request.keys, request.aspects, request.traits)
      else if (request.op === 'layout') result = engine.setOptions(request.options)
      else result = engine.apply(request.ops)
      return { reply: { id: request.id, ok: true, result }, transfer: result ? transferables(result) : [] }
    } catch (error) {
      return { reply: { id: request.id, ok: false, message: error instanceof Error ? error.message : String(error) }, transfer: [] }
    }
  }
}
