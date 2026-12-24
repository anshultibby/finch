// ═══════════════════════════════════════════════════════════════════════════
// API Client
// ═══════════════════════════════════════════════════════════════════════════

import axios from 'axios';
import { supabase } from './supabase';
import { track } from './analytics';

// Re-export all types for backward compatibility
export * from './types';

import type {
  ChatHistory,
  UserChatsResponse,
  SharedChat,
  ModelOption,
  GenerateTitleResponse,
  Resource,
  SnapTradeConnectionResponse,
  SnapTradeStatusResponse,
  BrokerageAccountsResponse,
  BrokeragesResponse,
  PortfolioResponse,
  PortfolioPerformance,
  ImageAttachment,
  FileAttachment,
  SSEAssistantMessageDeltaEvent,
  SSEMessageEndEvent,
  SSEToolCallStartEvent,
  SSEToolCallCompleteEvent,
  SSEToolStatusEvent,
  SSEToolProgressEvent,
  SSEToolLogEvent,
  SSECodeOutputEvent,
  SSEFileContentEvent,
  SSEToolCallDetectedEvent,
  SSEToolCallStreamingEvent,
  SSEOptionsEvent,
  SSETodoUpdateEvent,
  SSEDoneEvent,
  SSEErrorEvent,
  ToolCallStatus,
  ApiKeysResponse,
  ApiKeyResponse,
  TestApiKeyResponse,
} from './types';

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

const api = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Fetch the current Supabase access token (or null if unauthenticated).
// Exported so raw `fetch` callers (e.g. SSE streams) can attach the same
// Authorization header that the axios interceptor adds.
export async function getAuthHeader(): Promise<Record<string, string>> {
  const { data: { session } } = await supabase.auth.getSession();
  return session?.access_token
    ? { Authorization: `Bearer ${session.access_token}` }
    : {};
}

// Add axios interceptor to automatically include Authorization header
api.interceptors.request.use(
  async (config) => {
    const authHeader = await getAuthHeader();
    if (authHeader.Authorization) {
      config.headers.Authorization = authHeader.Authorization;
    }
    return config;
  },
  (error) => {
    return Promise.reject(error);
  }
);

// ─────────────────────────────────────────────────────────────────────────────
// SSE Event Handlers Interface
// ─────────────────────────────────────────────────────────────────────────────

export interface SSEEventHandlers {
  onMessageDelta?: (event: SSEAssistantMessageDeltaEvent) => void;
  onThinkingDelta?: (event: { delta: string }) => void;
  onMessageEnd?: (event: SSEMessageEndEvent) => void;
  onCitationsFinalized?: (event: { content: string; dropped: number[] }) => void;
  onToolCallDetected?: (event: SSEToolCallDetectedEvent) => void;
  onToolCallStart?: (event: SSEToolCallStartEvent) => void;
  onToolCallComplete?: (event: SSEToolCallCompleteEvent) => void;
  onToolsEnd?: () => void;
  onToolStatus?: (event: SSEToolStatusEvent) => void;
  onToolProgress?: (event: SSEToolProgressEvent) => void;
  onToolLog?: (event: SSEToolLogEvent) => void;
  onCodeOutput?: (event: SSECodeOutputEvent) => void;
  onFileContent?: (event: SSEFileContentEvent) => void;
  onToolCallStreaming?: (event: SSEToolCallStreamingEvent) => void;
  onTimeEstimate?: (event: { estimated_seconds: number; estimated_tools: number; description: string }) => void;
  onTodoUpdate?: (event: SSETodoUpdateEvent) => void;
  onOptions?: (event: SSEOptionsEvent) => void;
  onDone?: (event: SSEDoneEvent) => void;
  onError?: (event: SSEErrorEvent) => void;
}

// ─────────────────────────────────────────────────────────────────────────────
// Chat API
// ─────────────────────────────────────────────────────────────────────────────

export const chatApi = {
  // Check if a chat is currently being processed on the backend
  checkChatStatus: async (chatId: string): Promise<{ is_processing: boolean; last_activity: string }> => {
    try {
      const response = await api.get(`/chat/status/${chatId}`);
      return response.data;
    } catch {
      return { is_processing: false, last_activity: new Date().toISOString() };
    }
  },

  sendMessageStream: (
    message: string,
    userId: string,
    chatId: string,
    handlers: SSEEventHandlers,
    images?: ImageAttachment[],
    skills?: string[],
    pageContext?: Record<string, any>,
    model?: string
  ): { close: () => void; reconnect: () => void } => {
    const url = new URL('/chat/stream', API_BASE_URL);
    const abortController = new AbortController();

    const requestBody = {
      message,
      user_id: userId,
      chat_id: chatId,
      ...(images && images.length > 0 && { images }),
      ...(skills && skills.length > 0 && { skills }),
      ...(pageContext && { page_context: pageContext }),
      ...(model && { model }),
    };

    // Track if we're closed to prevent processing after abort
    let isClosed = false;
    let isReconnecting = false;
    let reconnectAttempts = 0;
    const MAX_RECONNECT_ATTEMPTS = 3;
    const RECONNECT_DELAY = 2000; // 2 seconds

    // Process a single SSE event - extracted for reuse
    const processEvent = (eventType: string, eventData: unknown) => {
      if (isClosed) return;
      
      // Reset reconnect attempts on successful event
      reconnectAttempts = 0;
      
      switch (eventType) {
        case 'assistant_message_delta':
        case 'message_delta':
          handlers.onMessageDelta?.(eventData as SSEAssistantMessageDeltaEvent);
          break;
        case 'message_end':
          handlers.onMessageEnd?.(eventData as SSEMessageEndEvent);
          break;
        case 'citations_finalized':
          handlers.onCitationsFinalized?.(eventData as { content: string; dropped: number[] });
          break;
        case 'tool_call_detected':
          handlers.onToolCallDetected?.(eventData as SSEToolCallDetectedEvent);
          break;
        case 'tool_call_start':
          handlers.onToolCallStart?.(eventData as SSEToolCallStartEvent);
          break;
        case 'tool_call_complete':
          handlers.onToolCallComplete?.(eventData as SSEToolCallCompleteEvent);
          break;
        case 'tools_end':
          handlers.onToolsEnd?.();
          break;
        case 'tool_status':
          handlers.onToolStatus?.(eventData as SSEToolStatusEvent);
          break;
        case 'tool_progress':
          handlers.onToolProgress?.(eventData as SSEToolProgressEvent);
          break;
        case 'tool_log':
          handlers.onToolLog?.(eventData as SSEToolLogEvent);
          break;
        case 'code_output':
          handlers.onCodeOutput?.(eventData as SSECodeOutputEvent);
          break;
        case 'file_content':
          handlers.onFileContent?.(eventData as SSEFileContentEvent);
          break;
        case 'tool_call_streaming':
          handlers.onToolCallStreaming?.(eventData as SSEToolCallStreamingEvent);
          break;
        case 'time_estimate':
          handlers.onTimeEstimate?.(eventData as { estimated_seconds: number; estimated_tools: number; description: string });
          break;
        case 'todo_update':
          handlers.onTodoUpdate?.(eventData as SSETodoUpdateEvent);
          break;
        case 'tool_options':
          handlers.onOptions?.(eventData as SSEOptionsEvent);
          break;
        case 'done':
          handlers.onDone?.(eventData as SSEDoneEvent);
          break;
        case 'error':
          handlers.onError?.(eventData as SSEErrorEvent);
          break;
        case 'thinking_delta':
          handlers.onThinkingDelta?.(eventData as { delta: string });
          break;
        case 'thinking':
          // Informational - ignore
          break;
      }
    };

    // Events that need a React render yield so intermediate UI states are visible
    const YIELD_AFTER_EVENTS = new Set([
      'tool_call_detected', 'tool_call_start', 'tool_call_complete', 'tools_end', 'message_end', 'done'
    ]);

    // Parse and process SSE events from buffer one at a time.
    // Yields to the event loop after tool-related events so React can render
    // intermediate states (e.g., tool "calling" spinner) before the next event.
    const parseAndProcessEvents = async (data: string): Promise<string> => {
      let buffer = data;

      while (!isClosed) {
        const eventEnd = buffer.indexOf('\n\n');
        if (eventEnd === -1) break;

        const eventStr = buffer.substring(0, eventEnd);
        buffer = buffer.substring(eventEnd + 2);

        if (!eventStr.trim()) continue;

        // Skip SSE comments (heartbeat keepalives from the server)
        if (eventStr.startsWith(':')) continue;

        const eventMatch = eventStr.match(/event:\s*(\w+)/);
        const dataMatch = eventStr.match(/data:\s*([\s\S]+)/);

        if (eventMatch && dataMatch) {
          try {
            const eventType = eventMatch[1];
            const eventData = JSON.parse(dataMatch[1]);
            processEvent(eventType, eventData);

            // Yield to the event loop after significant events so React
            // can render the updated state before we process the next event.
            if (YIELD_AFTER_EVENTS.has(eventType)) {
              await new Promise(resolve => setTimeout(resolve, 0));
            }
          } catch (e) {
            console.error('Error parsing SSE event:', e);
          }
        }
      }

      return buffer;
    };

    // Main fetch stream handler
    const startStream = async () => {
      const authHeader = await getAuthHeader();
      fetch(url.toString(), {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...authHeader },
        body: JSON.stringify(requestBody),
        signal: abortController.signal,
      })
        .then(async (response) => {
          if (!response.ok) {
            throw new Error(`HTTP error! status: ${response.status}`);
          }

          const reader = response.body?.getReader();
          const decoder = new TextDecoder();

          if (!reader) {
            throw new Error('Response body is null');
          }

          let buffer = '';
          isReconnecting = false;

          // Stream processing loop
          const processStream = async () => {
            try {
              while (!isClosed) {
                const { done, value } = await reader.read();
                if (done || isClosed) break;

                buffer += decoder.decode(value, { stream: true });

                // Process events one at a time, yielding to React between
                // tool-related events so intermediate UI states are visible
                buffer = await parseAndProcessEvents(buffer);
              }
            } catch (error) {
              if (!isClosed && (error as Error).name !== 'AbortError') {
                throw error;
              }
            } finally {
              // Always cancel the reader when done to free resources
              reader.cancel().catch(() => {});
            }
          };

          await processStream();
        })
        .catch(async (error) => {
          if (!isClosed && error.name !== 'AbortError') {
            console.error('SSE stream error:', error);

            // Instead of re-sending the message, poll the backend to see if the
            // chat is still being processed.  When processing finishes, fire the
            // done handler so the UI loads the completed result from history.
            if (!isReconnecting) {
              isReconnecting = true;
              console.log('Stream disconnected — polling backend for completion...');

              const pollForCompletion = async () => {
                const POLL_INTERVAL = 3000;
                const MAX_POLLS = 60; // 3 minutes max
                for (let i = 0; i < MAX_POLLS && !isClosed; i++) {
                  try {
                    const status = await chatApi.checkChatStatus(chatId);
                    if (!status.is_processing) {
                      console.log('Backend finished processing — triggering history reload');
                      // Signal that a disconnected stream completed — ChatView
                      // listens for this and reloads messages from the backend.
                      window.dispatchEvent(new CustomEvent('chat:stream-recovered', { detail: chatId }));
                      handlers.onDone?.({ message: 'Stream recovered', timestamp: new Date().toISOString() });
                      return;
                    }
                  } catch {
                    // Status check failed — keep trying
                  }
                  await new Promise(r => setTimeout(r, POLL_INTERVAL));
                }
                // Timed out waiting
                handlers.onError?.({
                  error: 'Connection lost. Please refresh to continue.',
                  timestamp: new Date().toISOString(),
                });
              };

              pollForCompletion();
            }
          }
        });
    };

    // Start the initial stream
    startStream();

    return {
      close: () => {
        isClosed = true;
        abortController.abort();
      },
      reconnect: () => {
        if (!isClosed && !isReconnecting) {
          console.log('Manual reconnect requested');
          reconnectAttempts = 0;
          startStream();
        }
      },
    };
  },

  getChatHistory: async (chatId: string): Promise<ChatHistory> => {
    const response = await api.get<ChatHistory>(`/chat/history/${chatId}`);
    return response.data;
  },

  getChatHistoryForDisplay: async (chatId: string, options?: { limit?: number; before_sequence?: number }): Promise<{
    chat_id: string;
    title?: string | null;
    is_public?: boolean;
    share_token?: string | null;
    has_more: boolean;
    oldest_sequence: number | null;
    messages: Array<{
      role: 'user' | 'assistant';
      content: string;
      timestamp?: string;
      tool_calls?: ToolCallStatus[];
    }>;
  }> => {
    const params: Record<string, string> = {};
    if (options?.limit) params.limit = String(options.limit);
    if (options?.before_sequence) params.before_sequence = String(options.before_sequence);
    const response = await api.get(`/chat/history/${chatId}/display`, { params });
    return response.data;
  },

  clearChatHistory: async (chatId: string): Promise<void> => {
    await api.delete(`/chat/history/${chatId}`);
  },

  getUserChats: async (userId: string, opts?: { search?: string; offset?: number; limit?: number; source?: 'user' | 'automation' | 'all' }): Promise<UserChatsResponse> => {
    const params = new URLSearchParams();
    if (opts?.search) params.set('search', opts.search);
    if (opts?.offset) params.set('offset', String(opts.offset));
    if (opts?.limit) params.set('limit', String(opts.limit));
    if (opts?.source) params.set('source', opts.source);
    const qs = params.toString();
    const response = await api.get<UserChatsResponse>(`/chat/user/${userId}/chats${qs ? `?${qs}` : ''}`);
    return response.data;
  },

  createChat: async (userId: string): Promise<string> => {
    const response = await api.post<{ chat_id: string }>('/chat/create', { user_id: userId });
    return response.data.chat_id;
  },

  getModels: async (): Promise<ModelOption[]> => {
    const response = await api.get<{ models: ModelOption[] }>('/chat/models');
    return response.data.models;
  },

  generateTitle: async (chatId: string, firstMessage: string): Promise<GenerateTitleResponse> => {
    const response = await api.post<GenerateTitleResponse>('/chat/generate-title', {
      chat_id: chatId,
      first_message: firstMessage,
    });
    return response.data;
  },

  truncateChat: async (chatId: string, fromUserIndex: number): Promise<{ deleted: number }> => {
    const response = await api.post(`/chat/${chatId}/truncate`, { from_user_index: fromUserIndex });
    return response.data;
  },

  renameChat: async (chatId: string, title: string): Promise<{ chat_id: string; title: string; icon: string | null }> => {
    const response = await api.patch(`/chat/${chatId}`, { title });
    return response.data;
  },

  deleteChat: async (chatId: string): Promise<{ deleted: boolean }> => {
    const response = await api.delete(`/chat/${chatId}`);
    return response.data;
  },

  shareChat: async (chatId: string): Promise<{ is_public: boolean; share_token: string | null }> => {
    const response = await api.post(`/chat/${chatId}/share`);
    return response.data;
  },

  // Public, no-auth fetch of a shared chat snapshot (used by the share page).
  getSharedChat: async (token: string): Promise<SharedChat> => {
    const response = await fetch(`${API_BASE_URL}/chat/shared/${token}`);
    if (!response.ok) throw new Error('Shared chat not found');
    return response.json();
  },

  requestEmailNotification: async (chatId: string): Promise<void> => {
    await api.post(`/chat/${chatId}/notify-email`);
  },

  submitFeedback: async (chatId: string, messageIndex: number, feedbackType: 'like' | 'dislike', comment?: string, messageContent?: string): Promise<void> => {
    await api.post(`/chat/${chatId}/feedback`, {
      message_index: messageIndex,
      feedback_type: feedbackType,
      comment: comment || null,
      message_content: messageContent || null,
    });
  },

  // Fetch the raw payload behind a citation ([^N]) so it can be shown as the
  // data a claim is grounded in. Rejects (404) when no stored result exists.
  getToolResult: async (chatId: string, toolCallId: string): Promise<{ tool_call_id: string; tool_name: string; content: string }> => {
    const response = await api.get(`/chat/history/${chatId}/tool-result/${encodeURIComponent(toolCallId)}`);
    return response.data;
  },

  healthCheck: async (): Promise<{ status: string }> => {
    const response = await api.get('/health');
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// SnapTrade API
// ─────────────────────────────────────────────────────────────────────────────

export const snaptradeApi = {
  initiateConnection: async (userId: string, redirectUri: string): Promise<SnapTradeConnectionResponse> => {
    track('brokerage_connect_started');
    const response = await api.post<SnapTradeConnectionResponse>('/snaptrade/connect', {
      user_id: userId,
      redirect_uri: redirectUri,
    });
    return response.data;
  },

  connectBroker: async (userId: string, redirectUri: string, brokerId?: string): Promise<SnapTradeConnectionResponse> => {
    track('brokerage_connect_started', { broker: brokerId });
    const response = await api.post<SnapTradeConnectionResponse>('/snaptrade/connect/broker', {
      user_id: userId,
      redirect_uri: redirectUri,
      broker_id: brokerId,
    });
    return response.data;
  },

  handleCallback: async (userId: string): Promise<SnapTradeStatusResponse> => {
    const response = await api.post<SnapTradeStatusResponse>('/snaptrade/callback', {
      user_id: userId,
    });
    return response.data;
  },

  checkStatus: async (userId: string): Promise<SnapTradeStatusResponse> => {
    const response = await api.get<SnapTradeStatusResponse>(`/snaptrade/status/${userId}`);
    return response.data;
  },

  getAccounts: async (userId: string): Promise<BrokerageAccountsResponse> => {
    const response = await api.get<BrokerageAccountsResponse>(`/snaptrade/accounts/${userId}`);
    return response.data;
  },

  getBrokerages: async (): Promise<BrokeragesResponse> => {
    const response = await api.get<BrokeragesResponse>('/snaptrade/brokerages');
    return response.data;
  },

  disconnectAccount: async (userId: string, accountId: string): Promise<{ success: boolean; message: string }> => {
    const response = await api.delete<{ success: boolean; message: string }>(
      `/snaptrade/accounts/${userId}/${accountId}`
    );
    return response.data;
  },

  disconnect: async (userId: string): Promise<void> => {
    await api.delete(`/snaptrade/disconnect/${userId}`);
  },

  reset: async (userId: string): Promise<{ success: boolean; message: string }> => {
    const response = await api.delete<{ success: boolean; message: string }>(`/snaptrade/reset/${userId}`);
    return response.data;
  },

  getPortfolio: async (userId: string): Promise<PortfolioResponse> => {
    const response = await api.get<PortfolioResponse>(`/snaptrade/portfolio/${userId}`);
    return response.data;
  },

  getPortfolioPerformance: async (userId: string): Promise<PortfolioPerformance> => {
    const response = await api.get<PortfolioPerformance>(`/snaptrade/portfolio/${userId}/performance`);
    return response.data;
  },

  getPortfolioHistory: async (userId: string, startDate?: string, endDate?: string, accountId?: string): Promise<{ success: boolean; equity_series: Array<{ date: string; value: number }>; message?: string }> => {
    const params = new URLSearchParams();
    if (startDate) params.set('start_date', startDate);
    if (endDate) params.set('end_date', endDate);
    if (accountId) params.set('account_id', accountId);
    const response = await api.get(`/snaptrade/portfolio/${userId}/history?${params.toString()}`);
    return response.data;
  },

  getPortfolioIntraday: async (userId: string, accountId?: string, days: number = 7): Promise<{ success: boolean; equity_series: Array<{ date: string; value: number }>; message?: string }> => {
    const params = new URLSearchParams({ days: String(days) });
    if (accountId) params.set('account_id', accountId);
    const response = await api.get(`/snaptrade/portfolio/${userId}/intraday?${params.toString()}`);
    return response.data;
  },

  buildPortfolioHistory: async (userId: string, accountId?: string, force = false): Promise<{ success: boolean; equity_series?: Array<{ date: string; value: number }>; intraday_series?: Array<{ date: string; value: number }>; snapshots_saved?: number; cached?: boolean; message?: string }> => {
    const params = new URLSearchParams();
    if (accountId) params.set('account_id', accountId);
    if (force) params.set('force', 'true');
    const response = await api.post(`/snaptrade/portfolio/${userId}/build-history?${params.toString()}`);
    return response.data;
  },

  clearPortfolioCache: async (userId: string): Promise<{ success: boolean; snapshots_deleted: number; intraday_deleted: number }> => {
    const response = await api.delete(`/snaptrade/portfolio/${userId}/cache`);
    return response.data;
  },

  toggleAccountVisibility: async (userId: string, accountId: string, isVisible: boolean): Promise<{ success: boolean; message: string }> => {
    const response = await api.patch<{ success: boolean; message: string }>(
      `/snaptrade/accounts/${userId}/${accountId}/visibility`,
      { is_visible: isVisible }
    );
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Robinhood agentic trading API
// ─────────────────────────────────────────────────────────────────────────────

export interface RobinhoodAccount {
  account_number: string;
  brokerage_account_type?: string;
  type?: string;
  nickname?: string;
  agentic_allowed?: boolean;
}

export interface RobinhoodAgentStats {
  today: { amount: number; pct: number } | null;
  unrealized_pl: number | null;
  last_trade: { side: string; symbol: string; quantity: string; price: string; at: string } | null;
  trades_today: number;
  positions_count: number;
}

export interface RobinhoodAccountsResponse {
  is_connected: boolean;
  accounts: RobinhoodAccount[];
  agentic_account: RobinhoodAccount | null;
  portfolio: {
    total_value?: string;
    cash?: string;
    buying_power?: { buying_power?: string };
  } | null;
  stats?: RobinhoodAgentStats | null;
}

export interface RobinhoodHolding {
  symbol: string;
  quantity: number;
  average_buy_price: number;
  last_price: number;
  market_value: number;
  unrealized_pl: number;
  unrealized_pct: number;
  today_pct: number;
}

export interface RobinhoodOrder {
  side: string;
  symbol: string;
  quantity: string;
  price: string;
  at: string;
  state: string;
}

export interface RobinhoodPortfolioResponse {
  is_connected: boolean;
  agentic_account: RobinhoodAccount | null;
  total_value: string | null;
  buying_power: string | null;
  cash: string | null;
  holdings: RobinhoodHolding[];
  orders: RobinhoodOrder[];
}

export const robinhoodApi = {
  // Returns the Robinhood authorize URL the user should open to connect.
  connect: async (userId: string): Promise<{ success: boolean; authorize_url?: string; message?: string }> => {
    const response = await api.post('/robinhood/connect', { user_id: userId });
    return response.data;
  },

  checkStatus: async (userId: string): Promise<{ is_connected: boolean }> => {
    const response = await api.get<{ is_connected: boolean }>(`/robinhood/status/${userId}`);
    return response.data;
  },

  getAccounts: async (userId: string): Promise<RobinhoodAccountsResponse> => {
    const response = await api.get<RobinhoodAccountsResponse>(`/robinhood/accounts/${userId}`);
    return response.data;
  },

  disconnect: async (userId: string): Promise<{ success: boolean; message: string }> => {
    const response = await api.delete<{ success: boolean; message: string }>(`/robinhood/disconnect/${userId}`);
    return response.data;
  },

  getPortfolio: async (userId: string): Promise<RobinhoodPortfolioResponse> => {
    const response = await api.get<RobinhoodPortfolioResponse>(`/robinhood/portfolio/${userId}`);
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Resources API
// ─────────────────────────────────────────────────────────────────────────────

export const resourcesApi = {
  getChatResources: async (chatId: string, limit?: number): Promise<Resource[]> => {
    const response = await api.get<Resource[]>(`/resources/chat/${chatId}`, {
      params: { limit },
    });
    return response.data;
  },

  getUserResources: async (userId: string, limit?: number): Promise<Resource[]> => {
    const response = await api.get<Resource[]>(`/resources/user/${userId}`, {
      params: { limit },
    });
    return response.data;
  },

  getResource: async (resourceId: string): Promise<Resource> => {
    const response = await api.get<Resource>(`/resources/${resourceId}`);
    return response.data;
  },

  deleteResource: async (resourceId: string): Promise<void> => {
    await api.delete(`/resources/${resourceId}`);
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// API Keys API
// ─────────────────────────────────────────────────────────────────────────────

export interface UserPreferences {
  require_trade_approval: boolean;
  morning_brief_enabled: boolean;
  morning_brief_time: string;      // HH:MM, local to morning_brief_timezone
  morning_brief_timezone: string;  // IANA name, e.g. Asia/Kolkata
  morning_brief_phone: string;     // E.164 WhatsApp number, '' = off
  heartbeat_enabled: boolean;      // recurring agentic portfolio/news watch
  heartbeat_interval_minutes: number; // min 5; free plan fixed to 1440 (daily)
}

export const accountApi = {
  getPreferences: async (userId: string): Promise<UserPreferences> => {
    const response = await api.get<UserPreferences>(`/account/${userId}/preferences`);
    return response.data;
  },

  updatePreferences: async (
    userId: string,
    updates: Partial<UserPreferences>
  ): Promise<UserPreferences> => {
    const response = await api.patch<UserPreferences>(`/account/${userId}/preferences`, updates);
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Goal / "mission" API — the user's active goal, set by the onboarding wizard
// and read by the goal-oriented cockpit. Keep in sync with mobile lib/api.ts.
// ─────────────────────────────────────────────────────────────────────────────

export type GoalKind = 'number' | 'grow' | 'income' | 'protect';

export interface Goal {
  kind: GoalKind;
  title: string;
  objective?: string | null;
  target_amount?: number | null;
  deadline?: string | null;          // ISO date (YYYY-MM-DD)
  horizon_years?: number | null;
  monthly_contribution?: number | null;
  monthly_income?: number | null;
  risk?: number | null;              // 1..10
  options_enabled: boolean;
  config: Record<string, any>;       // assets, watch prefs, notify channel, …
  preferences?: Record<string, any>; // profile "about me": watch, notify, experience, constraints, notes
  status: string;                    // active | paused | done | archived
  created_at?: string | null;
  updated_at?: string | null;
}

// Fields the wizard sends. Only `kind` is required; the rest depend on the kind.
export type SetGoalRequest = Partial<Omit<Goal, 'kind' | 'status' | 'created_at' | 'updated_at'>> & {
  kind: GoalKind;
};

export const goalApi = {
  // Returns null when the user hasn't set a goal yet (drives the wizard gate).
  getGoal: async (userId: string): Promise<Goal | null> => {
    const response = await api.get<Goal | null>(`/account/${userId}/goal`);
    return response.data ?? null;
  },

  setGoal: async (userId: string, goal: SetGoalRequest): Promise<Goal> => {
    const response = await api.put<Goal>(`/account/${userId}/goal`, goal);
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Kalshi bot (admin-only for now)
// ─────────────────────────────────────────────────────────────────────────────

export interface KalshiBotConfig {
  enabled: boolean;
  dry_run: boolean;
  strategy_id: string;
  per_trade_cap_usd: number;
  daily_loss_cap_usd: number;
  halted: boolean;
  halt_reason: string | null;
}

export interface KalshiStrategyInfo {
  id: string;
  name: string;
  description: string;
}

export interface KalshiTradeRow {
  id: number;
  ticker: string;
  side: string | null;
  action: string | null;
  count: number | null;
  price: number | null;
  dry_run: boolean | null;
  status: string | null;
  note: string | null;
  settled: boolean;
  result: string | null;
  won: boolean | null;
  fee: number | null;
  realized_pnl: number | null;
  created_at: string;
}

export interface KalshiObservationRow {
  id: number;
  strategy: string;
  ticker: string;
  detail: Record<string, unknown> | null;
  created_at: string;
}

export interface KalshiBotSummary {
  total_trades: number;
  settled_trades: number;
  win_rate: number | null;
  net_realized_pnl: number;
  capital_at_risk_today: number;
  balance_usd: number | null;
}

export const kalshiBotApi = {
  getStrategies: async (): Promise<KalshiStrategyInfo[]> => {
    const response = await api.get<KalshiStrategyInfo[]>('/kalshi-bot/strategies');
    return response.data;
  },
  getStatus: async (): Promise<KalshiBotConfig> => {
    const response = await api.get<KalshiBotConfig>('/kalshi-bot/status');
    return response.data;
  },
  updateConfig: async (updates: Partial<KalshiBotConfig>): Promise<KalshiBotConfig> => {
    const response = await api.post<KalshiBotConfig>('/kalshi-bot/config', updates);
    return response.data;
  },
  halt: async (reason?: string): Promise<KalshiBotConfig> => {
    const response = await api.post<KalshiBotConfig>('/kalshi-bot/halt', { reason });
    return response.data;
  },
  resume: async (): Promise<KalshiBotConfig> => {
    const response = await api.post<KalshiBotConfig>('/kalshi-bot/resume');
    return response.data;
  },
  getSummary: async (): Promise<KalshiBotSummary> => {
    const response = await api.get<KalshiBotSummary>('/kalshi-bot/summary');
    return response.data;
  },
  getTrades: async (limit = 100): Promise<KalshiTradeRow[]> => {
    const response = await api.get<KalshiTradeRow[]>('/kalshi-bot/trades', { params: { limit } });
    return response.data;
  },
  getObservations: async (limit = 100): Promise<KalshiObservationRow[]> => {
    const response = await api.get<KalshiObservationRow[]>('/kalshi-bot/observations', { params: { limit } });
    return response.data;
  },
};

export const apiKeysApi = {
  getApiKeys: async (userId: string): Promise<ApiKeysResponse> => {
    const response = await api.get<ApiKeysResponse>(`/api-keys/${userId}`);
    return response.data;
  },

  saveApiKey: async (
    userId: string,
    service: string,
    credentials: Record<string, string>
  ): Promise<ApiKeyResponse> => {
    const response = await api.post<ApiKeyResponse>(`/api-keys/${userId}`, {
      service,
      credentials,
    });
    return response.data;
  },

  deleteApiKey: async (userId: string, service: string): Promise<ApiKeyResponse> => {
    const response = await api.delete<ApiKeyResponse>(`/api-keys/${userId}/${service}`);
    return response.data;
  },

  testApiKey: async (userId: string, service: string): Promise<TestApiKeyResponse> => {
    const response = await api.post<TestApiKeyResponse>(`/api-keys/${userId}/test`, {
      service,
    });
    return response.data;
  },

  testCredentialsBeforeSave: async (
    userId: string,
    service: string,
    credentials: Record<string, string>
  ): Promise<TestApiKeyResponse> => {
    const response = await api.post<TestApiKeyResponse>(`/api-keys/${userId}/test-credentials`, {
      service,
      credentials,
    });
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Credits API
// ─────────────────────────────────────────────────────────────────────────────

export interface CreditBalance {
  user_id: string;
  credits: number;
  total_credits_used: number;
  plan: string;
  subscription_status: string | null;
  cancel_at_period_end: boolean;
  current_period_end: string | null;
}

export interface CreditTransaction {
  id: string;
  amount: number;
  balance_after: number;
  transaction_type: string;
  description: string;
  chat_id?: string;
  tool_name?: string;
  metadata?: Record<string, unknown>;
  created_at?: string;
}

export interface CreditHistoryResponse {
  user_id: string;
  transactions: CreditTransaction[];
  count: number;
}

export interface CreditRequestData {
  user_id: string;
  user_email: string;
  requested_credits: number;
  reason: string;
  current_balance: number;
  total_used: number;
}

export const creditsApi = {
  getBalance: async (userId: string): Promise<CreditBalance> => {
    const response = await api.get<CreditBalance>(`/credits/balance/${userId}`);
    return response.data;
  },

  getHistory: async (userId: string, limit: number = 50): Promise<CreditHistoryResponse> => {
    const response = await api.get<CreditHistoryResponse>(`/credits/history/${userId}`, {
      params: { limit },
    });
    return response.data;
  },

  requestCredits: async (requestData: CreditRequestData): Promise<{ success: boolean; message: string }> => {
    const response = await api.post<{ success: boolean; message: string }>('/credits/request', requestData);
    return response.data;
  },

  getPricing: async (): Promise<{
    credits_per_dollar: number;
    premium_multiplier: number;
    info: string;
    model_pricing: Record<string, unknown>;
  }> => {
    const response = await api.get('/credits/pricing');
    return response.data;
  },

  redeemCode: async (code: string): Promise<{ success: boolean; plan: string; credits_added: number; message: string }> => {
    const response = await api.post('/credits/redeem', { code });
    return response.data;
  },

  requestCode: async (email: string, message: string): Promise<{ ok: boolean }> => {
    const response = await api.post('/credits/request-code', { email, message });
    return response.data;
  },

  cancelSubscription: async (userId: string, reason?: string): Promise<{ success: boolean; current_period_end: string }> => {
    const response = await api.post('/credits/cancel-subscription', { user_id: userId, reason });
    return response.data;
  },

  resubscribe: async (userId: string): Promise<{ success: boolean; checkout_url?: string }> => {
    const response = await api.post('/credits/resubscribe', { user_id: userId });
    return response.data;
  },

  createCheckout: async (userId: string): Promise<{ url: string }> => {
    const response = await api.post<{ url: string }>('/credits/checkout', {
      user_id: userId,
    });
    return response.data;
  },

  createTopup: async (userId: string, amountCents: number): Promise<{ url: string }> => {
    const response = await api.post<{ url: string }>('/credits/topup', {
      user_id: userId,
      amount_cents: amountCents,
    });
    return response.data;
  },
};

export interface SkillFile {
  filename: string;
  file_type: string | null;
  content: string;
}

/** A skill from disk merged with the current user's enabled state */
export interface CatalogSkill {
  name: string;
  description: string;
  content: string;      // SKILL.md body (without frontmatter)
  emoji: string | null;
  homepage: string | null;
  category: string | null;
  is_system: boolean;
  files: SkillFile[];
  enabled: boolean;
}

export const skillsApi = {
  async listCatalog(userId: string): Promise<CatalogSkill[]> {
    const response = await fetch(`${API_BASE_URL}/skills/catalog?user_id=${userId}`);
    return response.json();
  },

  async toggleCatalogSkill(userId: string, skillName: string, enabled: boolean): Promise<CatalogSkill> {
    const response = await fetch(
      `${API_BASE_URL}/skills/catalog/${skillName}/toggle?user_id=${userId}`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled }),
      }
    );
    return response.json();
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Analytics / Transactions API
// ─────────────────────────────────────────────────────────────────────────────

export type Recurrence = 'hourly' | 'daily' | 'weekly' | 'weekdays' | null;

export interface ScheduledJob {
  id: string;
  name: string;
  message: string;
  run_at: string;
  recurrence: Recurrence;
  status: 'pending' | 'running' | 'done' | 'failed' | 'cancelled' | 'paused';
  created_at: string;
  last_run_at: string | null;
  run_count: number;
  last_error: string | null;
  last_run_credits: number;
  credits_spent: number;
  system_key: string | null;  // set on Finch-provisioned built-in automations
  comped: boolean;            // runs are refunded (Finch-provided built-ins)
  activity_gated: boolean;    // runs pause while the user is away
  run_chat_id: string | null; // chat holding the run's execution flow (null until a run starts)
}

export interface CreateJobInput {
  message: string;
  run_at: string;
  recurrence?: Recurrence;
  name?: string;
}

export interface JobListResponse {
  jobs: ScheduledJob[];
  recurring_count: number;
  oneoff_count: number;
  recurring_limit: number;
  oneoff_limit: number;
}

export const jobsApi = {
  list: async (): Promise<JobListResponse> => {
    const response = await api.get('/jobs');
    return response.data;
  },
  create: async (input: CreateJobInput): Promise<ScheduledJob> => {
    const response = await api.post('/jobs', input);
    return response.data;
  },
  cancel: async (jobId: string): Promise<void> => {
    await api.delete(`/jobs/${jobId}`);
  },
  pause: async (jobId: string): Promise<void> => { await api.post(`/jobs/${jobId}/pause`); },
  resume: async (jobId: string): Promise<void> => { await api.post(`/jobs/${jobId}/resume`); },
  pauseAll: async (): Promise<void> => { await api.post('/jobs/pause-all'); },
  resumeAll: async (): Promise<void> => { await api.post('/jobs/resume-all'); },
  update: async (jobId: string, patch: Partial<Pick<ScheduledJob, 'name' | 'message' | 'run_at' | 'recurrence'>>): Promise<ScheduledJob> => {
    const response = await api.patch(`/jobs/${jobId}`, patch);
    return response.data;
  },
  usage: async (): Promise<RoutineUsage> => {
    const response = await api.get('/jobs/usage');
    return response.data;
  },
};

// Plan limits + current usage for the Routines screen. Caps of `null` = unlimited.
export interface RoutineUsage {
  plan: string;
  active_routines: number;
  max_active_routines: number;
  runs_today: number;
  runs_per_day: number | null;
  min_interval_min: number;
}

export const analyticsApi = {
  async getTransactions(userId: string, symbol?: string, limit: number = 200) {
    const params = new URLSearchParams({ user_id: userId, limit: String(limit) });
    if (symbol) params.set('symbol', symbol);
    const auth = await getAuthHeader();
    const response = await fetch(`${API_BASE_URL}/api/analytics/transactions?${params}`, {
      headers: { 'X-User-ID': userId, ...auth },
    });
    if (!response.ok) return { transactions: [], count: 0 };
    return response.json() as Promise<{ transactions: import('./types').StockTransaction[]; count: number }>;
  },

  async syncTransactions(userId: string) {
    const auth = await getAuthHeader();
    const response = await fetch(`${API_BASE_URL}/api/analytics/transactions/sync?user_id=${userId}`, {
      method: 'POST',
      headers: { 'X-User-ID': userId, ...auth },
    });
    if (!response.ok) return { success: false };
    return response.json();
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Chat Files API
// ─────────────────────────────────────────────────────────────────────────────

export const chatFilesApi = {
  /** Upload a file to the user's sandbox. Returns {filename, path, size_bytes, media_type}. */
  uploadFile: async (chatId: string, file: File, destDir?: string): Promise<FileAttachment> => {
    const formData = new FormData();
    formData.append('file', file);
    if (destDir) formData.append('dest_dir', destDir);

    const response = await api.post(`/api/chat-files/${chatId}/upload`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
    const d = response.data;
    return { name: d.filename, path: d.path, media_type: d.media_type };
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Market Data API
// ─────────────────────────────────────────────────────────────────────────────

export const marketApi = {
  getQuote: async (symbol: string) => {
    const response = await api.get(`/market/quote/${symbol}`);
    return response.data;
  },
  getProfile: async (symbol: string) => {
    const response = await api.get(`/market/profile/${symbol}`);
    return response.data;
  },
  searchStocks: async (query: string, limit = 10) => {
    const response = await api.get('/market/search', { params: { q: query, limit } });
    return response.data;
  },
  getMovers: async () => {
    const response = await api.get('/market/movers');
    return response.data;
  },
  getNews: async (symbol: string, limit = 10) => {
    const response = await api.get(`/market/news/${symbol}`, { params: { limit } });
    return response.data;
  },
  getPeers: async (symbol: string, limit = 6) => {
    const response = await api.get(`/market/peers/${symbol}`, { params: { limit } });
    return response.data;
  },
  getGeneralNews: async (limit = 10, market = 'us') => {
    const response = await api.get('/market/general-news', { params: { limit, market } });
    return response.data;
  },
  getEarnings: async (fromDate?: string, toDate?: string, market?: string) => {
    const params: Record<string, string> = {};
    if (fromDate) params.from_date = fromDate;
    if (toDate) params.to_date = toDate;
    if (market) params.market = market;
    const response = await api.get('/market/earnings', { params });
    return response.data;
  },
  getBatchQuotes: async (symbols: string[]) => {
    if (!symbols.length) return [];
    const response = await api.get('/market/batch-quote', { params: { symbols: symbols.join(',') } });
    return response.data;
  },
  getAnalyst: async (symbol: string) => {
    const response = await api.get(`/market/analyst/${symbol}`);
    return response.data;
  },
  getEarningsHistory: async (symbol: string, limit = 12) => {
    const response = await api.get(`/market/earnings-history/${symbol}`, { params: { limit } });
    return response.data;
  },
  getEarningsTranscript: async (symbol: string, quarter: number, year: number) => {
    const response = await api.get(`/market/earnings-transcript/${symbol}`, { params: { quarter, year } });
    return response.data;
  },
  getSecFilings: async (symbol: string, type?: string, limit = 20) => {
    const params: Record<string, any> = { limit };
    if (type) params.type = type;
    const response = await api.get(`/market/sec-filings/${symbol}`, { params });
    return response.data;
  },
  getFinancials: async (symbol: string, statement = 'income-statement', period = 'annual', limit = 6) => {
    const response = await api.get(`/market/financials/${symbol}`, { params: { statement, period, limit } });
    return response.data;
  },
  getSecCitation: async (filingUrl: string, field: string): Promise<{ anchor_id: string | null; url: string }> => {
    const response = await api.get('/market/sec-citation', { params: { filing_url: filingUrl, field } });
    return response.data;
  },
  screen: async (filters: ScreenerFilters, limit = 30): Promise<ScreenerResult[]> => {
    const response = await api.get('/market/screener', { params: { ...filters, limit } });
    return response.data;
  },
};

export interface ScreenerFilters {
  sector?: string;
  industry?: string;
  market_cap_min?: number;
  market_cap_max?: number;
  beta_min?: number;
  beta_max?: number;
  dividend_min?: number;
  price_min?: number;
  price_max?: number;
  volume_min?: number;
}

export interface ScreenerResult {
  symbol: string;
  name: string | null;
  sector: string | null;
  industry: string | null;
  market_cap: number | null;
  price: number | null;
  beta: number | null;
  dividend: number | null;
  volume: number | null;
  exchange: string | null;
}

// ─────────────────────────────────────────────────────────────────────────────
// Trade ideas — Finch's calls + the scorecard that grades them (mirrors mobile)
// ─────────────────────────────────────────────────────────────────────────────

export interface TradeIdea {
  id: string;
  created_at: string;
  symbol: string;
  direction: 'long' | 'short';
  catalyst_type: string;
  catalyst_summary: string;
  thesis: string;
  bear_case: string | null;
  sources: { title?: string; url?: string }[];
  entry_ref: number;
  stop: number;
  target: number;
  horizon_days: number;
  conviction: number;
  status: 'proposed' | 'approved' | 'rejected';
  outcome: 'pending' | 'target' | 'stop' | 'expired';
  return_pct: number | null;
  benchmark_return_pct: number | null;
}

export interface IdeaScorecard {
  total: number;
  open: number;
  scored: number;
  wins: number;
  losses: number;
  hit_rate: number | null;
  avg_return_pct: number | null;
  avg_alpha_pct: number | null;
}

export const ideasApi = {
  list: async (limit = 50): Promise<{ ideas: TradeIdea[]; scorecard: IdeaScorecard }> =>
    (await api.get('/ideas', { params: { limit } })).data,
  propose: async (body: {
    symbol: string;
    catalyst_type: string;
    catalyst_summary: string;
    thesis: string;
    bear_case?: string;
    entry_ref: number;
    stop: number;
    target: number;
    horizon_days?: number;
    conviction?: number;
    direction?: 'long' | 'short';
    sources?: Array<{ title: string; url?: string }>;
  }): Promise<TradeIdea> => (await api.post('/ideas', body)).data,
  decide: async (ideaId: string, approve: boolean, execution_mode?: 'auto' | 'manual'): Promise<TradeIdea> =>
    (await api.post(`/ideas/${ideaId}/decide`, { approve, execution_mode })).data,
};

// ─────────────────────────────────────────────────────────────────────────────
// Catalyst Drift (Model B2) + Robinhood MCP Auto-Trader API
// ─────────────────────────────────────────────────────────────────────────────

export interface CatalystModelRegime {
  available: boolean;
  spy_uptrend: boolean | null;
  spy_ret_20d_pct: number | null;
  spy_vol_20d_pct: number | null;
  spy_close: number | null;
  as_of: string | null;
  label: string;
}

export interface CatalystTierStats {
  total: number;
  scored: number;
  wins: number;
  losses: number;
  expired?: number;
  hit_rate: number | null;
  positive_alpha_rate?: number | null;
  avg_return_pct: number | null;
  avg_alpha_pct: number | null;
  median_alpha_pct?: number | null;
  avg_r_multiple: number | null;
}

export interface CatalystEquityPoint {
  week_end: string;
  trades: number;
  weekly_ret_pct: number;
  weekly_spy_pct: number;
  weekly_alpha_pct: number;
  strategy_index: number;
  spy_index: number;
  excess_index: number;
  drawdown_pct: number;
}

export interface CatalystModelScorecardResponse {
  model_name: string;
  model_id: string;
  generated_at: string | null;
  window: { start_date: string; end_date: string } | null;
  scoring_rules: {
    mode: string;
    benchmark: string;
    stop_atr_mult: number;
    target_atr_mult: number;
    horizon_trading_days: number;
    round_trip_slippage_bps: number;
  } | null;
  regime: CatalystModelRegime;
  scorecard: CatalystTierStats;
  by_liquidity: Record<string, CatalystTierStats>;
  by_year: Record<string, CatalystTierStats>;
  equity_curve_weekly: CatalystEquityPoint[];
  highlights: {
    small_liquid_alpha_pct: number;
    small_liquid_hit_rate_pct: number;
    small_liquid_sharpe: number;
    small_liquid_p_value: number;
    all_tiers_alpha_pct: number;
    all_tiers_sharpe: number;
    all_tiers_p_value: number;
    baseline_beats_alpha_pct: number;
    entry_window_et: string;
    schedule_et: string;
  };
}

export interface CatalystScanCandidate {
  symbol: string;
  announce_date: string;
  rx_date: string;
  timing: string;
  liquidity_tier: string;
  p_hit_target: number;
  p_trade_alpha_pos: number;
  p_alpha_pos: number;
  expected_alpha_10d_pct: number;
  passes_target_top10_cutoff: boolean;
  passes_target_top20_cutoff: boolean;
  conviction: number;
  levels: {
    entry_ref: number;
    stop: number;
    target: number;
    atr14_pre: number;
    atr14_pct: number;
    reward_risk: number;
    horizon_days: number;
  };
  snapshot: {
    eps_surprise_pct: number;
    rev_surprise_pct: number | null;
    both_beat: boolean;
    day0_gap_pct: number;
    day0_return_pct: number;
    rvol: number;
    pre_earnings_ret_60d: number;
    dollar_vol_20d_m: number;
  };
  top_drivers: Array<{
    feature: string;
    value: number;
    z_score: number;
    signed_contribution: number;
    direction: 'bullish' | 'bearish';
  }>;
}

export interface CatalystScanResponse {
  as_of: string;
  window: [string, string];
  raw_calendar_rows: number;
  scored_count: number;
  qualifying_count: number;
  liquidity_focus: string;
  regime: CatalystModelRegime;
  qualifying_candidates: CatalystScanCandidate[];
  candidates: CatalystScanCandidate[];
}

export interface PeadAutoTraderConfig {
  enabled: boolean;
  auto_execute: boolean;
  risk_pct: number;
  max_trade_dollars: number;
  max_open_positions: number;
  liquidity_focus: 'small' | 'small_mid' | 'all';
  require_spy_uptrend: boolean;
  only_top10: boolean;
}

export interface PeadAutoTraderStatusResponse {
  config: PeadAutoTraderConfig;
  job: {
    id: string;
    name: string;
    status: string;
    run_at: string | null;
    recurrence: string | null;
    last_run_at: string | null;
    run_count: number;
    last_error: string | null;
  } | null;
  robinhood: {
    is_connected: boolean;
    account_number: string | null;
    total_value: string | number | null;
    buying_power: string | number | null;
  };
  regime: CatalystModelRegime;
}

export const catalystModelApi = {
  getScorecard: async (): Promise<CatalystModelScorecardResponse> =>
    (await api.get('/catalyst-model/scorecard')).data,
  scan: async (params?: {
    days_back?: number;
    top_n?: number;
    only_beats?: boolean;
    liquidity_focus?: 'small' | 'small_mid' | 'all';
    refresh?: boolean;
  }): Promise<CatalystScanResponse> =>
    (await api.get('/catalyst-model/scan', { params })).data,
  getAutoTrader: async (): Promise<PeadAutoTraderStatusResponse> =>
    (await api.get('/catalyst-model/autotrader')).data,
  updateAutoTrader: async (body: Partial<PeadAutoTraderConfig>): Promise<PeadAutoTraderStatusResponse> =>
    (await api.post('/catalyst-model/autotrader', body)).data,
  runAutoTraderNow: async (): Promise<{ success: boolean; job_id: string; message: string }> =>
    (await api.post('/catalyst-model/autotrader/run-now')).data,
};

// ─────────────────────────────────────────────────────────────────────────────
// Trade Autopsy & Personal Mistake Guard API (Engine 1)
// ─────────────────────────────────────────────────────────────────────────────

export interface TradeAutopsyLeak {
  leak_id: string;
  title: string;
  dollar_cost: number;
  alpha_drag_dollars: number;
  headline: string;
  n: number;
  win_rate_pct: number;
  avg_return_pct: number;
  avg_alpha_pct: number;
  p_value: number | null;
  confidence_level: string;
  confidence_note: string;
  actionable_rule: string;
}

export interface TradeAutopsyEdgeItem {
  edge_id: string;
  title: string;
  headline: string;
  n: number;
  win_rate_pct: number;
  avg_return_pct: number;
  avg_alpha_pct: number;
  total_alpha_dollars: number;
  total_pnl_dollars: number;
  confidence_level: string;
}

export interface TradeAutopsySymbolStat {
  symbol: string;
  n: number;
  win_rate_pct: number;
  total_pnl_dollars: number;
  avg_return_pct: number;
  avg_alpha_pct: number;
  total_alpha_dollars: number;
}

export interface TradeAutopsyResponse {
  connected?: boolean;
  broker?: string | null;
  summary: {
    closed_trade_count: number;
    open_lot_count: number;
    unmatched_sell_count: number;
    unique_symbols_closed: number;
    date_range: [string, string] | null;
    total_realized_pnl_dollars: number;
    total_unrealized_pnl_dollars: number;
    win_rate_pct: number;
    avg_return_pct: number;
    avg_alpha_pct: number;
    total_alpha_dollars: number;
    profit_factor: number | null;
    avg_holding_days: number;
    median_position_size: number;
    p_value_vs_zero?: number | null;
  };
  top_dollar_leaks: TradeAutopsyLeak[];
  personal_edge: {
    best_holding_period: string | null;
    strengths: TradeAutopsyEdgeItem[];
    top_symbols: TradeAutopsySymbolStat[];
    worst_symbols: TradeAutopsySymbolStat[];
  };
  thesis_coverage?: {
    open_symbols: string[];
    open_symbols_missing_thesis: string[];
  };
  markdown_summary?: string;
}

export interface MistakeGuardResponse {
  planned: {
    symbol: string;
    side: 'BUY' | 'SELL';
    amount: number;
    current_day_change_pct?: number;
    rvol?: number;
  };
  autopsy_closed_count: number;
  guard: {
    symbol: string;
    side: string;
    amount: number;
    risk_score: number;
    verdict: 'clear' | 'caution' | 'high_risk' | 'block_recommended';
    warnings: Array<{
      leak_id: string;
      severity: string;
      title: string;
      message: string;
      historical_win_rate_pct: number;
      historical_dollar_drag: number;
      sample_size: number;
      confidence_level: string;
      suggested_adjustment: string;
    }>;
    edge_alignments: Array<{
      edge_id: string;
      title: string;
      message: string;
    }>;
    suggested_position_size: number | null;
    summary: string;
  };
}

export const tradeAutopsyApi = {
  get: async (params?: { limit?: number; source?: 'auto' | 'recent_trades' | 'db'; refresh?: boolean }): Promise<TradeAutopsyResponse> =>
    (await api.get('/trade-autopsy', { params })).data,
  evaluateGuard: async (body: {
    symbol: string;
    side: 'BUY' | 'SELL';
    amount: number;
    current_day_change_pct?: number;
    rvol?: number;
    recent_5d_return_pct?: number;
    intended_hold_days?: number;
  }): Promise<MistakeGuardResponse> =>
    (await api.post('/trade-autopsy/guard', body)).data,
};

// ─────────────────────────────────────────────────────────────────────────────
// Biotech Clinical Trial & FDA Outcome Odds API (Engine 2)
// ─────────────────────────────────────────────────────────────────────────────

export interface BiotechTrialPrediction {
  probability: number;
  ta_phase_base_rate: number | null;
  overall_base_rate: number | null;
  lift_vs_ta_base: number | null;
  champion_model: string;
  top_drivers: Array<{
    feature: string;
    value: number;
    prob_impact: number;
    direction: 'positive' | 'negative';
  }>;
}

export interface BiotechScoredTrial {
  nct_id: string;
  brief_title: string;
  sponsor: string;
  phase: string;
  status: string;
  start_date: string | null;
  primary_completion_date: string | null;
  therapeutic_area: string;
  conditions: string[];
  experimental_drugs: string[];
  primary_target: string;
  primary_probability: number;
  predictions: Record<string, BiotechTrialPrediction>;
  caveats: string[];
  ticker_info?: {
    ticker: string;
    company_name: string | null;
    price: number | null;
    market_cap_b: number | null;
  };
  market_edge?: {
    model_prob: number;
    kalshi_comparison?: {
      market_implied_prob: number;
      prob_edge: number;
      preferred_side: string;
      ev_yes_per_dollar: number;
      roi_yes_pct: number;
      ev_no_per_dollar: number;
      roi_no_pct: number;
      quarter_kelly_fraction: number;
    };
    options_comparison?: {
      ticker: string;
      underlying_price: number;
      expiration_date: string;
      dte: number;
      atm_iv: number | null;
      atm_straddle_pct: number;
      options_implied_move_pct: number;
      risk_neutral_implied_prob: number;
      prob_gap_vs_market: number;
      expected_stock_return_pct: number;
    };
  };
}

export interface BiotechModelOverviewResponse {
  model_name: string;
  dataset_summary: {
    resolved_trials: number;
    active_phase3_trials: number;
    openfda_applications: number;
    drug_cluster_overlap: string;
  };
  highlights: {
    completed_p3_fda_auc: number;
    completed_p3_base_auc: number;
    completed_p3_test_n: number;
    trial_completion_auc: number;
    trial_completion_bss_pct: number;
    trial_completion_ece: number;
    trial_completion_test_n: number;
    novel_p3_program_auc: number;
    phase2_advancement_auc: number;
  };
  featured_trials: BiotechScoredTrial[];
}

export interface BiotechSearchResponse {
  ticker_info?: { ticker: string; company_name: string | null } | null;
  count: number;
  trials: Array<{
    nct_id: string;
    brief_title: string;
    sponsor: string;
    phase: string;
    status: string;
    primary_completion_date: string | null;
    experimental_drugs?: string[];
  }>;
}

export const biotechModelApi = {
  getOverview: async (): Promise<BiotechModelOverviewResponse> =>
    (await api.get('/biotech-model/overview')).data,
  search: async (params: {
    ticker?: string;
    sponsor?: string;
    condition?: string;
    phase?: 'PHASE2' | 'PHASE3';
    limit?: number;
  }): Promise<BiotechSearchResponse> =>
    (await api.get('/biotech-model/search', { params })).data,
  score: async (params: {
    nct_id: string;
    ticker?: string;
    kalshi_yes_price?: number;
    completed?: boolean;
    refresh?: boolean;
  }): Promise<BiotechScoredTrial> =>
    (await api.get('/biotech-model/score', { params })).data,
};

// ─────────────────────────────────────────────────────────────────────────────
// Kalshi Non-Sports Mentions Tracker API (Engine 3 · Model M1)
// ─────────────────────────────────────────────────────────────────────────────

export interface KalshiMentionsScorecardHighlights {
  full_net_roi_pct: number;
  full_trades: number;
  full_events: number;
  full_event_t_stat: number;
  full_sharpe: number;
  oos_net_roi_pct: number;
  oos_plus_1c_roi_pct: number;
  oos_plus_2c_roi_pct: number;
  oos_liquid_5k_roi_pct: number;
  oos_trades: number;
  oos_events: number;
  oos_win_rate_pct: number;
  oos_avg_no_ask_cents: number;
  oos_event_t_stat: number;
  oos_day_t_stat: number;
  oos_sharpe: number;
  oos_avg_clv_drift_cents: number;
  sports_control_roi_pct: number;
  vetoed_words_roi_pct: number | null;
  vetoed_words_n: number;
  positive_months: string;
}

export interface KalshiMentionsOverviewResponse {
  model_name: string;
  strategy_thesis: string;
  scorecard: {
    dataset?: {
      source: string;
      timespan: string;
      execution_rule: string;
      walk_forward: string;
    };
    highlights?: KalshiMentionsScorecardHighlights;
    buckets?: Array<{
      label: string;
      trades: number;
      events: number;
      avg_no_ask_cents: number;
      win_rate_pct: number;
      net_roi_pct: number;
      avg_clv_drift_cents: number;
    }>;
    monthly?: Array<{
      ym: string;
      trades: number;
      events: number;
      win_rate_pct: number;
      net_roi_pct: number;
      avg_clv_drift_cents: number;
    }>;
    calibration?: Array<{
      yes_band: string;
      n_markets: number;
      avg_yes_cents: number;
      actual_yes_pct: number;
      no_edge_pp: number;
      avg_clv_drift_cents: number;
    }>;
  };
  model_summary: {
    global_non_sports_yes_rate_pct: number;
    prior_weight: number;
    structural_word_veto_cutoff_pct: number;
    series_tracked: number;
    words_tracked: number;
  };
  top_series_priors: Array<{
    series: string;
    bucket: string;
    n_markets: number;
    yes_rate_pct: number;
    no_rate_pct: number;
  }>;
  example_vetoed_high_hit_words: Array<{
    word: string;
    n_markets: number;
    yes_rate_pct: number;
  }>;
}

export interface KalshiMentionSignal {
  ticker: string;
  event_ticker: string;
  series: string;
  bucket: string;
  title: string;
  word_label: string;
  word_token: string;
  yes_bid_cents: number;
  no_ask_cents: number;
  spread_cents: number;
  market_no_prob: number;
  prior_no_prob: number;
  blended_no_prob: number;
  fee_cents: number;
  expected_net_roi_pct: number;
  edge_pp: number;
  series_n: number;
  series_yes_rate: number;
  word_n: number;
  word_yes_rate: number | null;
  signal: string;
  skip_reason: string | null;
  quarter_kelly_frac: number;
  suggested_risk_dollars: number;
  suggested_contracts: number;
  event_word_count: number;
  event_cap_applied: boolean;
  volume: number;
  open_interest: number;
  no_ask_depth: number;
  close_time: string | null;
  hours_to_close: number | null;
}

export interface KalshiMentionsScanResponse {
  scanned_at: string;
  total_open_non_sports_mentions: number;
  orderbooks_checked: number;
  actionable_count: number;
  unique_events_actionable: number;
  signals: KalshiMentionSignal[];
  skipped: KalshiMentionSignal[];
}

export interface KalshiMentionPick {
  id: string;
  ticker: string;
  event_ticker: string;
  series: string;
  bucket: string;
  title: string;
  word_label: string;
  side: string;
  entry_no_ask_cents: number;
  entry_yes_bid_cents: number;
  entry_spread_cents: number;
  model_no_prob: number;
  expected_net_roi_pct: number;
  fee_cents: number;
  contracts: number;
  risk_dollars: number;
  event_close_time: string | null;
  clv_snapshot_no_cents: number | null;
  clv_snapshot_at: string | null;
  clv_cents: number | null;
  status: 'open' | 'settled' | 'cancelled';
  result: string | null;
  realized_pnl_dollars: number | null;
  realized_roi_pct: number | null;
  settled_at: string | null;
  created_at: string | null;
  notes: string | null;
}

export interface KalshiMentionPicksSummary {
  open_count: number;
  settled_count: number;
  unique_events_tracked: number;
  open_risk_dollars: number;
  settled_risk_dollars: number;
  realized_pnl_dollars: number;
  realized_roi_pct: number | null;
  win_rate_pct: number | null;
  rolling_clv_count: number;
  avg_clv_cents: number | null;
  positive_clv_pct: number | null;
  kill_switch: {
    status: 'calibrating' | 'healthy' | 'watch' | 'decay_alert';
    label: string;
    message: string;
  };
  open_event_exposure: Array<{
    event_ticker: string;
    series: string;
    bucket: string;
    word_count: number;
    risk_dollars: number;
  }>;
}

export interface KalshiMentionPicksResponse {
  summary: KalshiMentionPicksSummary;
  picks: KalshiMentionPick[];
  updated?: number;
  settled?: number;
}

export const kalshiMentionsApi = {
  getOverview: async (): Promise<KalshiMentionsOverviewResponse> =>
    (await api.get('/kalshi-mentions/overview')).data,
  scan: async (params?: {
    bankroll_dollars?: number;
    max_event_risk_pct?: number;
    min_yes_cents?: number;
    max_yes_cents?: number;
    max_spread_cents?: number;
    min_net_roi_pct?: number;
    include_skips?: boolean;
    refresh?: boolean;
  }): Promise<KalshiMentionsScanResponse> =>
    (await api.get('/kalshi-mentions/scan', { params })).data,
  listPicks: async (limit = 100): Promise<KalshiMentionPicksResponse> =>
    (await api.get('/kalshi-mentions/picks', { params: { limit } })).data,
  logPick: async (body: {
    ticker: string;
    event_ticker?: string;
    bucket?: string;
    title?: string;
    word_label?: string;
    entry_no_ask_cents: number;
    entry_yes_bid_cents?: number;
    entry_spread_cents?: number;
    model_no_prob?: number;
    expected_net_roi_pct?: number;
    contracts?: number;
    event_close_time?: string | null;
    notes?: string;
  }): Promise<KalshiMentionPick> =>
    (await api.post('/kalshi-mentions/picks', body)).data,
  deletePick: async (pickId: string): Promise<{ deleted: boolean; id: string }> =>
    (await api.delete(`/kalshi-mentions/picks/${encodeURIComponent(pickId)}`)).data,
  refreshPicks: async (): Promise<KalshiMentionPicksResponse> =>
    (await api.post('/kalshi-mentions/picks/refresh')).data,
};

// ─────────────────────────────────────────────────────────────────────────────
// Watchlist API
// ─────────────────────────────────────────────────────────────────────────────

export const watchlistApi = {
  getLists: async (userId: string) => {
    const response = await api.get(`/watchlist/${userId}/lists`);
    return response.data;
  },
  createList: async (userId: string, name: string) => {
    const response = await api.post(`/watchlist/${userId}/lists`, { name });
    return response.data;
  },
  renameList: async (userId: string, listId: string, name: string) => {
    const response = await api.patch(`/watchlist/${userId}/lists/${listId}`, { name });
    return response.data;
  },
  deleteList: async (userId: string, listId: string) => {
    const response = await api.delete(`/watchlist/${userId}/lists/${listId}`);
    return response.data;
  },
  getWatchlist: async (userId: string, listId?: string) => {
    const params = listId ? `?list_id=${listId}` : '';
    const response = await api.get(`/watchlist/${userId}${params}`);
    return response.data;
  },
  addSymbol: async (userId: string, symbol: string, listId?: string) => {
    const response = await api.post(`/watchlist/${userId}`, { symbol, list_id: listId });
    return response.data;
  },
  removeSymbol: async (userId: string, symbol: string, listId?: string) => {
    const params = listId ? `?list_id=${listId}` : '';
    const response = await api.delete(`/watchlist/${userId}/${symbol}${params}`);
    return response.data;
  },
  // Pull the user's Robinhood watchlists into a synced "Robinhood" list.
  syncRobinhood: async (userId: string): Promise<{
    success: boolean; added: number; list_id: string | null; list_name: string;
    symbols?: string[]; message?: string;
  }> => {
    const response = await api.post(`/watchlist/${userId}/sync/robinhood`);
    return response.data;
  },
  // Extract tickers from uploaded screenshots and add them to a list.
  importScreenshot: async (userId: string, images: string[], listId?: string): Promise<{
    success: boolean; added: number; symbols: { symbol: string; name?: string }[];
    unresolved: string[]; list_id?: string; message?: string;
  }> => {
    const response = await api.post(`/watchlist/${userId}/sync/screenshot`, { images, list_id: listId });
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Insights API — instant AI intelligence (why-is-it-moving, portfolio digest)
// ─────────────────────────────────────────────────────────────────────────────

export interface MoveExplanation {
  symbol: string;
  name: string;
  price: number | null;
  change: number | null;
  change_pct: number | null;
  explanation: string;
  // Finch's read of the move (backend move_context.FRAMEWORK). Optional so an
  // older backend still renders.
  verdict?: MoveVerdict;
  driver?: MoveDriver;
  headline?: string;
  watch?: string;
  context?: MoveContext;
  sources: { title: string; site: string; url: string; publishedDate: string }[];
  cached: boolean;
}

export type MoveVerdict = 'noise' | 'news' | 'narrative_shift';
export type MoveDriver = 'macro' | 'sector' | 'company';

/** Measured inputs behind a verdict — computed, not model-generated. */
export interface MoveContext {
  typical_move_pct: number | null;
  move_multiple: number | null;
  sector: string | null;
  sector_etf: string | null;
  sector_change_pct: number | null;
  spy_change_pct: number | null;
  idiosyncratic_pct: number | null;
  volume_ratio: number | null;
  earnings: string | null;
}

export const VERDICT_META: Record<MoveVerdict, { label: string; fg: string; bg: string }> = {
  noise: { label: 'Routine', fg: '#57534e', bg: '#f5f5f4' },
  news: { label: 'News · story intact', fg: '#1d4ed8', bg: '#eff6ff' },
  narrative_shift: { label: 'Story change', fg: '#b45309', bg: '#fffbeb' },
};

export const DRIVER_LABEL: Record<MoveDriver, string> = {
  macro: 'Macro-driven',
  sector: 'Sector-driven',
  company: 'Company-specific',
};

export interface DigestMover {
  symbol: string;
  name: string;
  change_pct: number;
  change: number;
  contribution: number;
  value: number;
}

export interface PortfolioDigest {
  success: boolean;
  mode: 'portfolio' | 'watchlist' | 'empty';
  total_value?: number;
  day_change?: number;
  day_change_pct?: number;
  movers?: DigestMover[];
  narrative?: string;
  generated_at?: string;
}

export const insightsApi = {
  whyIsItMoving: async (symbol: string): Promise<MoveExplanation> => {
    const response = await api.get(`/insights/why/${symbol}`);
    return response.data;
  },
  getPortfolioDigest: async (userId: string): Promise<PortfolioDigest> => {
    const response = await api.get(`/insights/portfolio-digest/${userId}`);
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Agent Activity API — the agent's ledger + "while you were gone" recap
// ─────────────────────────────────────────────────────────────────────────────

export interface AgentEvent {
  id: string;
  event_type: 'job_run' | 'alert' | 'trade_proposed' | 'trade_decided' | 'brief' | 'insight';
  source: string | null;
  title: string;
  body: string | null;
  data: Record<string, unknown>;
  value_cents: number | null;
  created_at: string;
}

export interface PendingTradeItem {
  id: string;
  summary: string | null;
  order_params: Record<string, unknown>;
  broker: string;
  expires_at: string | null;
  created_at: string | null;
}

export interface ActivityRecap {
  since: string;
  last_seen_at: string | null;
  headline: string | null;
  counts: Record<string, number>;
  events: AgentEvent[];
  pending_trades: PendingTradeItem[];
  next_run: { name: string; run_at: string | null; system_key: string | null } | null;
  running_now: { name: string; started_at: string | null; chat_id: string | null } | null;
  has_content: boolean;
}

export const activityApi = {
  getRecap: async (): Promise<ActivityRecap> => {
    const response = await api.get('/activity/recap');
    return response.data;
  },
  getFeed: async (limit = 50, before?: string): Promise<{ events: AgentEvent[] }> => {
    const response = await api.get('/activity', { params: { limit, before } });
    return response.data;
  },
  markSeen: async (): Promise<void> => {
    await api.post('/activity/seen');
  },
};

export const pendingTradesApi = {
  list: async (): Promise<{ pending_trades: PendingTradeItem[] }> => {
    const response = await api.get('/trades/pending');
    return response.data;
  },
  approve: async (tradeId: string) => {
    const response = await api.post(`/trades/pending/${tradeId}/approve`);
    return response.data;
  },
  reject: async (tradeId: string) => {
    const response = await api.post(`/trades/pending/${tradeId}/reject`);
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Stock Analysis API
// ─────────────────────────────────────────────────────────────────────────────

export const analysisApi = {
  list: async () => {
    const response = await api.get('/analysis');
    return response.data;
  },
  get: async (symbol: string) => {
    const response = await api.get(`/analysis/${symbol}`);
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Tasks API — the agent's long-running work, one markdown file per task.
// Read-only: the file in the sandbox is the source of truth, so the way to
// change a task is to ask the agent, not to POST here.
// ─────────────────────────────────────────────────────────────────────────────

export type TaskStatus = 'open' | 'blocked' | 'done' | 'dropped';

export interface AgentTask {
  id: string;
  slug: string;
  title: string;
  status: TaskStatus;
  symbols: string[];
  opened_on: string | null;
  review_on: string | null;
  chat_id: string | null;
  /** True when Finch opened this on its own (from an automation run), not from a chat. */
  is_autonomous: boolean;
  updated_at: string | null;
  /** Only present on the detail fetch. */
  body?: string;
}

export interface TaskListResponse {
  tasks: AgentTask[];
  counts: Record<TaskStatus, number>;
}

export const tasksApi = {
  list: async (params?: { status?: TaskStatus; due_by?: string; symbol?: string; origin?: 'automation' | 'chat' }): Promise<TaskListResponse> => {
    const response = await api.get('/tasks', { params });
    return response.data;
  },
  get: async (slug: string): Promise<AgentTask> => {
    const response = await api.get(`/tasks/${slug}`);
    return response.data;
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Widgets API — declarative financial dashboard cards. See docs/widgets/spec.md.
// ─────────────────────────────────────────────────────────────────────────────
import type { Widget, WidgetSummary, WidgetSpec, WidgetData } from '@/components/widgets/types';

export const widgetsApi = {
  list: async (): Promise<WidgetSummary[]> => (await api.get('/widgets')).data,
  gallery: async (params?: { q?: string; sort?: 'recent' | 'popular' }): Promise<WidgetSummary[]> =>
    (await api.get('/widgets/gallery', { params })).data,
  get: async (id: string): Promise<Widget> => (await api.get(`/widgets/${id}`)).data,
  create: async (body: {
    title: string; description?: string; emoji?: string; tags?: string[]; spec: WidgetSpec;
  }): Promise<Widget> => (await api.post('/widgets', body)).data,
  update: async (
    id: string,
    body: { title?: string; description?: string; emoji?: string; tags?: string[]; spec?: WidgetSpec },
  ): Promise<Widget> => (await api.patch(`/widgets/${id}`, body)).data,
  delete: async (id: string) => (await api.delete(`/widgets/${id}`)).data,
  publish: async (id: string, unpublish = false): Promise<Widget> =>
    (await api.post(`/widgets/${id}/publish`, { unpublish })).data,
  clone: async (id: string): Promise<Widget> => (await api.post(`/widgets/${id}/clone`)).data,
  getData: async (id: string, tile?: string): Promise<WidgetData> =>
    (await api.get(`/widgets/${id}/data`, { params: tile ? { tile } : undefined })).data,
  // The user's home board — get-or-create (kind="cockpit").
  getCockpit: async (): Promise<Widget> => (await api.get('/widgets/cockpit')).data,
  // Public (no auth) — used by the share page.
  getShared: async (slug: string) => {
    const res = await fetch(`${API_BASE_URL}/widgets/shared/${encodeURIComponent(slug)}`, { cache: 'no-store' });
    if (!res.ok) return null;
    return res.json();
  },
  getSharedData: async (slug: string): Promise<WidgetData> => {
    const res = await fetch(`${API_BASE_URL}/widgets/shared/${encodeURIComponent(slug)}/data`, { cache: 'no-store' });
    if (!res.ok) return {};
    return res.json();
  },
};

// ─────────────────────────────────────────────────────────────────────────────
// Memory Store & Dreams API (user-scoped, auth via Bearer token)
// ─────────────────────────────────────────────────────────────────────────────

export const storeApi = {
  async listStoreFiles(): Promise<import('./types').StoreFile[]> {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/store/files`, { headers: auth });
    if (!res.ok) return [];
    return res.json();
  },

  async readStoreFile(filename: string): Promise<import('./types').StoreFile | null> {
    const auth = await getAuthHeader();
    const path = filename.startsWith('store/') ? filename.slice(6) : filename;
    const res = await fetch(`${API_BASE_URL}/store/files/${path}`, { headers: auth });
    if (!res.ok) return null;
    return res.json();
  },

  async updateStoreFile(filename: string, content: string): Promise<void> {
    const auth = await getAuthHeader();
    const path = filename.startsWith('store/') ? filename.slice(6) : filename;
    await fetch(`${API_BASE_URL}/store/files/${path}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json', ...auth },
      body: JSON.stringify({ content }),
    });
  },

  async listDreams(limit: number = 20): Promise<import('./types').Dream[]> {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/store/dreams?limit=${limit}`, { headers: auth });
    if (!res.ok) return [];
    return res.json();
  },

  async triggerDream(): Promise<{ dream_id: string }> {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/store/dreams/trigger`, {
      method: 'POST',
      headers: auth,
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || 'Failed to trigger dream');
    }
    return res.json();
  },

  async getDreamTranscript(dreamId: string): Promise<{ transcript: any[] }> {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/store/dreams/${dreamId}/transcript`, { headers: auth });
    if (!res.ok) return { transcript: [] };
    return res.json();
  },

  streamDreamProgress(dreamId: string, handlers: {
    onStarted?: () => void;
    onPhase?: (phase: string) => void;
    onThinking?: (content: string) => void;
    onTool?: (name: string, count: number) => void;
    onFileWrite?: (data: { path: string; is_new?: boolean }) => void;
    onCompleted?: (data: { summary: string; self_score: number | null; files_changed: number }) => void;
    onFailed?: (error: string) => void;
  }): { close: () => void } {
    let controller: AbortController | null = new AbortController();

    (async () => {
      try {
        const auth = await getAuthHeader();
        const res = await fetch(`${API_BASE_URL}/store/dreams/${dreamId}/stream`, {
          headers: { ...auth, Accept: 'text/event-stream' },
          signal: controller?.signal,
        });
        if (!res.ok || !res.body) {
          console.error('Dream stream failed:', res.status);
          handlers.onFailed?.(`Stream failed: ${res.status}`);
          return;
        }
        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';

        while (true) {
          const { done, value } = await reader.read();
          if (done) break;
          buffer += decoder.decode(value, { stream: true });

          let idx;
          while ((idx = buffer.indexOf('\n\n')) !== -1) {
            const block = buffer.slice(0, idx);
            buffer = buffer.slice(idx + 2);

            let eventType = '';
            let eventData = '';
            for (const line of block.split('\n')) {
              if (line.startsWith('event: ')) eventType = line.slice(7);
              else if (line.startsWith('data: ')) eventData = line.slice(6);
            }
            if (!eventType || !eventData) continue;

            try {
              const data = JSON.parse(eventData);
              switch (eventType) {
                case 'dream_started': handlers.onStarted?.(); break;
                case 'dream_phase': handlers.onPhase?.(data.phase); break;
                case 'dream_thinking': handlers.onThinking?.(data.content); break;
                case 'dream_tool': handlers.onTool?.(data.tool_name, data.tool_count); break;
                case 'dream_file_write': handlers.onFileWrite?.(data); break;
                case 'dream_completed': handlers.onCompleted?.(data); break;
                case 'dream_failed': handlers.onFailed?.(data.error); break;
              }
            } catch {}
          }
        }
      } catch (e: any) {
        if (e?.name !== 'AbortError') {
          console.error('Dream stream error:', e);
          handlers.onFailed?.(e?.message || 'Stream error');
        }
      }
    })();

    return {
      close() {
        controller?.abort();
        controller = null;
      },
    };
  },
};

// ---------------------------------------------------------------------------
// CASParser — Indian demat holdings via CDSL OTP
// ---------------------------------------------------------------------------

export interface CASParserStatusResponse {
  is_connected: boolean;
  investor_name?: string;
  pan_last4?: string;
  holdings_fetched_at?: string;
  total_holdings?: number;
}

export interface CASParserHolding {
  isin: string;
  name: string;
  quantity: number;
  face_value?: number;
}

export interface CASParserDematAccount {
  dp_name: string;
  dp_id: string;
  client_id: string;
  holdings: CASParserHolding[];
}

export interface CASParserPortfolioResponse {
  is_connected: boolean;
  investor_name?: string;
  accounts: CASParserDematAccount[];
  holdings_fetched_at?: string;
  total_holdings: number;
}

export const casparserApi = {
  initiateConnect: async (pan: string, bo_id: string, dob: string): Promise<{ session_id: string; message: string }> => {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/casparser/connect/initiate`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...auth },
      body: JSON.stringify({ pan, bo_id, dob }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || 'Failed to initiate OTP');
    }
    return res.json();
  },

  verifyConnect: async (
    session_id: string,
    otp: string,
    pan: string,
    bo_id: string,
    dob: string
  ): Promise<{ is_connected: boolean; investor_name: string; total_holdings: number }> => {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/casparser/connect/verify`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ...auth },
      body: JSON.stringify({ session_id, otp, pan, bo_id, dob }),
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || 'OTP verification failed');
    }
    return res.json();
  },

  getStatus: async (userId: string): Promise<CASParserStatusResponse> => {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/casparser/status/${userId}`, { headers: auth });
    if (!res.ok) return { is_connected: false };
    return res.json();
  },

  getPortfolio: async (userId: string): Promise<CASParserPortfolioResponse> => {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/casparser/portfolio/${userId}`, { headers: auth });
    if (!res.ok) return { is_connected: false, accounts: [], total_holdings: 0 };
    return res.json();
  },

  refreshPortfolio: async (userId: string): Promise<{ session_id: string; message: string }> => {
    const auth = await getAuthHeader();
    const res = await fetch(`${API_BASE_URL}/casparser/portfolio/${userId}/refresh`, {
      method: 'POST',
      headers: auth,
    });
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      throw new Error(data.detail || 'Failed to initiate refresh');
    }
    return res.json();
  },

  disconnect: async (userId: string): Promise<void> => {
    const auth = await getAuthHeader();
    await fetch(`${API_BASE_URL}/casparser/${userId}`, { method: 'DELETE', headers: auth });
  },
};

export default api;

// ── Theses — the user's own story on each stock (backend: services/theses.py,
// stored in the memory store at store/theses/) ─────────────────────────────

export type ThesisStance = 'own' | 'watch' | 'avoid';
export type ThesisStatus = 'intact' | 'weakened' | 'broken';

export interface ThesisLogEntry {
  date: string;
  verdict: MoveVerdict;
  status: ThesisStatus | null;
  note: string;
}

export interface Thesis {
  symbol: string;
  stance: ThesisStance;
  why: string;
  breaks: string;
  written: string | null;
  updated: string | null;
  log: ThesisLogEntry[];
}

export interface ThesisCheck {
  read: MoveExplanation;
  check: { status: ThesisStatus; reason: string } | null;
}

export const THESIS_STATUS_META: Record<ThesisStatus, { label: string; fg: string; bg: string }> = {
  intact: { label: 'Thesis intact', fg: '#047857', bg: '#ecfdf5' },
  weakened: { label: 'Thesis weakened', fg: '#b45309', bg: '#fffbeb' },
  broken: { label: 'Thesis broken', fg: '#b91c1c', bg: '#fef2f2' },
};

export const thesesApi = {
  /** All theses + symbols held per the last brokerage sync (empty if not connected). */
  list: async (): Promise<{ theses: Thesis[]; owned: string[] }> => (await api.get('/theses')).data,
  /** null when the user hasn't written one. */
  get: async (symbol: string): Promise<Thesis | null> =>
    (await api.get(`/theses/${encodeURIComponent(symbol)}`)).data ?? null,
  save: async (symbol: string, body: { why: string; breaks?: string; stance: ThesisStance }): Promise<Thesis> =>
    (await api.put(`/theses/${encodeURIComponent(symbol)}`, body)).data,
  remove: async (symbol: string): Promise<void> => { await api.delete(`/theses/${encodeURIComponent(symbol)}`); },
  check: async (symbol: string): Promise<ThesisCheck> => (await api.get(`/theses/${encodeURIComponent(symbol)}/check`)).data,
};
