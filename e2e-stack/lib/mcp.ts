import { randomUUID } from 'node:crypto'
import {
  Client,
  StreamableHTTPClientTransport,
  UnauthorizedError,
  type CallToolResult,
  type FetchLike,
  type OAuthClientProvider,
  type OAuthDiscoveryState,
  type StoredOAuthTokens,
  type VersionNegotiationMode,
} from '@modelcontextprotocol/client'
import type { APIRequestContext } from '@playwright/test'

/** An app that connects, as Claude Code does it: the official MCP client, which finds its way from the 401 of `/mcp`. */

export const CLAUDE_CODE = 'https://claude.ai/oauth/claude-code-client-metadata'
export const CALLBACK = 'http://127.0.0.1:41234/callback'

/** `fetch` that trusts the certificate of the stack, for this client only. It keeps no cookies and follows nothing. */
export function fetchOver(request: APIRequestContext): FetchLike {
  return async (address, init) => {
    const body = init?.body
    const response = await request.fetch(String(address), {
      method: init?.method ?? 'GET',
      headers: Object.fromEntries(new Headers(init?.headers)),
      data: body === undefined || body === null ? undefined : String(body),
      maxRedirects: 0,
    })
    const bytes = await response.body()
    const empty = [202, 204, 304].includes(response.status()) || !bytes.length
    return new Response(empty ? null : new Uint8Array(bytes), { status: response.status(), headers: response.headers() })
  }
}

export class App implements OAuthClientProvider {
  readonly redirectUrl = CALLBACK
  readonly clientMetadataUrl = CLAUDE_CODE
  readonly clientMetadata = { client_name: 'Claude Code', redirect_uris: [CALLBACK], grant_types: ['authorization_code', 'refresh_token'], token_endpoint_auth_method: 'none' }
  readonly expectedState = randomUUID()
  /** Where it wants the browser to go. */
  asked: URL | null = null
  current: StoredOAuthTokens | undefined
  private verifier = ''
  private discovered: OAuthDiscoveryState | undefined
  private information: Awaited<ReturnType<OAuthClientProvider['clientInformation']>>
  private client: Client | null = null
  private used: StreamableHTTPClientTransport | null = null

  private readonly url: URL
  private readonly mode: VersionNegotiationMode
  private readonly fetch: FetchLike

  constructor(url: URL, mode: VersionNegotiationMode, fetch: FetchLike) {
    this.url = url
    this.mode = mode
    this.fetch = fetch
  }

  state = () => this.expectedState
  clientInformation = () => this.information
  saveClientInformation = (information: NonNullable<typeof this.information>) => void (this.information = information)
  tokens = () => this.current
  saveTokens = (tokens: StoredOAuthTokens) => void (this.current = tokens)
  saveCodeVerifier = (verifier: string) => void (this.verifier = verifier)
  codeVerifier = () => this.verifier
  /** Where it signed in: the answer has to come from there. */
  saveDiscoveryState = (state: OAuthDiscoveryState) => void (this.discovered = state)
  discoveryState = () => this.discovered
  /** The server says that they are worth nothing any more. */
  invalidateCredentials = (what: 'all' | 'client' | 'tokens' | 'verifier' | 'discovery') => {
    if (what === 'all' || what === 'tokens') this.current = undefined
    if (what === 'all' || what === 'client') this.information = undefined
    if (what === 'all' || what === 'discovery') this.discovered = undefined
  }
  redirectToAuthorization = (address: URL) => void (this.asked = address)

  private transport() {
    return new StreamableHTTPClientTransport(this.url, { authProvider: this, fetch: this.fetch })
  }

  /** Connects. `inBrowser` opens an address, does what a person does there and returns the address it ended at. */
  async connect(inBrowser: (address: URL) => Promise<URL>): Promise<Client> {
    const first = this.transport()
    try {
      await this.newClient().connect(first)
      throw new Error('connected without a sign-in')
    } catch (error) {
      if (!(error instanceof UnauthorizedError) && !this.asked) throw error
    }
    return await this.finish(first, inBrowser)
  }

  /** After a call that needed more than the person has allowed: the client wants to ask them again. */
  async askAgain(inBrowser: (address: URL) => Promise<URL>): Promise<Client> {
    return await this.finish(this.used!, inBrowser)
  }

  private async finish(asking: StreamableHTTPClientTransport, inBrowser: (address: URL) => Promise<URL>): Promise<Client> {
    const back = await inBrowser(this.asked!)
    if (back.searchParams.get('state') !== this.expectedState) throw new Error(`not our answer: ${back.searchParams.get('error')}`)
    await asking.finishAuth(back.searchParams)
    this.asked = null
    this.client = this.newClient()
    this.used = this.transport()
    await this.client.connect(this.used)
    return this.client
  }

  private newClient() {
    return new Client({ name: 'openphotos-e2e', version: '1.0.0' }, { versionNegotiation: { mode: this.mode } })
  }

  async result(name: string, args: Record<string, unknown> = {}): Promise<CallToolResult> {
    return await this.client!.callTool({ name, arguments: args })
  }

  /** What a tool found. */
  async call<T>(name: string, args: Record<string, unknown> = {}): Promise<T> {
    const result = await this.result(name, args)
    if (result.isError) throw new Error(`${name}: ${JSON.stringify(result.content)}`)
    return result.structuredContent as T
  }
}
