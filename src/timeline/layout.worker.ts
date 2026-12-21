import { createLayoutHandler, type LayoutReply, type LayoutRequest } from './protocol'

// The app is compiled with the DOM lib, so the worker scope is typed by hand (as in upload/hash.worker.ts).
const scope = self as unknown as {
  onmessage: ((event: MessageEvent<LayoutRequest>) => void) | null
  postMessage: (reply: LayoutReply, transfer: Transferable[]) => void
}

const handle = createLayoutHandler()

scope.onmessage = (event) => {
  const { reply, transfer } = handle(event.data)
  scope.postMessage(reply, transfer)
}
