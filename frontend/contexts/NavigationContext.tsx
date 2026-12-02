'use client';

import React, { createContext, useContext, useState, useCallback, ReactNode } from 'react';

// ─────────────────────────────────────────────────────────────────────────────
// View types
// ─────────────────────────────────────────────────────────────────────────────

// Primary destinations:
//   - `home`: Today — Finch's brief + live scannable holdings/theses + upcoming earnings
//   - `portfolio`: Book & Theses, Earnings, Checks & Briefs, Trading (opt-in)
//   - `screener`: Plain-English + filter stock discovery
//   - `workspace`: Boards, Tasks, Memory
//   - `chat`: Unified Ask Finch workspace
//   - `stock`: Thesis-first stock detail
//   - `markets`: Quiet market overview reached from the Today index strip
// Legacy view names (`watching`, `calendar`, `trader`, `jobs`, `widgets`,
// `tasks`, `memory-store`, `assistant`, `research`) remain valid and map cleanly
// inside AppLayout so no deep link or callback breaks.
export type PortfolioTab = 'book' | 'earnings' | 'checks' | 'trading';
export type WorkspaceTab = 'boards' | 'tasks' | 'memory';

export type View =
  | { type: 'home' }
  | { type: 'portfolio'; tab?: PortfolioTab }
  | { type: 'workspace'; tab?: WorkspaceTab; widgetId?: string }
  | { type: 'assistant' }
  | { type: 'screener' }
  | { type: 'trader' }
  | { type: 'research' }
  | { type: 'calendar' }
  | { type: 'watching' }
  | { type: 'markets' }
  | { type: 'stock'; symbol: string; tab?: string }
  | { type: 'chat' }
  | { type: 'widgets'; widgetId?: string }
  | { type: 'memory-store' }
  | { type: 'tasks' }
  | { type: 'jobs' };

// ─────────────────────────────────────────────────────────────────────────────
// Context
// ─────────────────────────────────────────────────────────────────────────────

export type Market = 'us' | 'india';
export type HomeTab = 'markets' | 'earnings' | 'watchlist' | 'portfolio' | 'agent';

interface NavigationContextType {
  currentView: View;
  navigateTo: (view: View) => void;
  goBack: () => void;
  canGoBack: boolean;

  // Home page state (persisted across view changes)
  market: Market;
  setMarket: (m: Market) => void;
  homeTab: HomeTab;
  setHomeTab: (t: HomeTab) => void;

  // Chat drawer (for contextual chats anchored to a stock page)
  chatDrawerOpen: boolean;
  setChatDrawerOpen: (open: boolean) => void;
  chatContext?: { symbol?: string; prefill?: string; prefillLabel?: string; pageContext?: Record<string, any> };
  openChatAbout: (symbol: string, prefill?: string, pageContext?: Record<string, any>) => void;
  // Open the chat drawer to edit a widget — pageContext carries the widget id + spec.
  openWidgetChat: (prefill: string, pageContext: Record<string, any>) => void;

  // Chat page (full-page AI workspace)
  currentChatId: string | null;
  setCurrentChatId: (id: string | null) => void;
  startNewChat: () => void;
  openChatWithPrompt: (prompt: string, label?: string) => void;
  loadChat: (chatId: string) => void;

  // Helpers
  openStock: (symbol: string, tab?: string) => void;
}

const NavigationContext = createContext<NavigationContextType | undefined>(undefined);

export function NavigationProvider({ children }: { children: ReactNode }) {
  const [history, setHistory] = useState<View[]>([{ type: 'home' }]);
  const [market, setMarket] = useState<Market>('us');
  const [homeTab, setHomeTab] = useState<HomeTab>('markets');
  const [chatDrawerOpen, setChatDrawerOpen] = useState(false);
  const [chatContext, setChatContext] = useState<{ symbol?: string; prefill?: string; prefillLabel?: string; pageContext?: Record<string, any> }>();
  const [currentChatId, setCurrentChatId] = useState<string | null>(null);

  const currentView = history[history.length - 1];

  const navigateTo = useCallback((view: View) => {
    setHistory(prev => {
      const next = [...prev, view];
      return next.length > 50 ? next.slice(-50) : next;
    });
  }, []);

  const goBack = useCallback(() => {
    setHistory(prev => prev.length > 1 ? prev.slice(0, -1) : prev);
  }, []);

  const openStock = useCallback((symbol: string, tab?: string) => {
    navigateTo({ type: 'stock', symbol: symbol.toUpperCase(), tab });
  }, [navigateTo]);

  const openChatAbout = useCallback((symbol: string, prefill?: string, pageContext?: Record<string, any>) => {
    setChatContext({ symbol: symbol.toUpperCase(), prefill: prefill || `What do you think about ${symbol.toUpperCase()}?`, pageContext });
    setChatDrawerOpen(true);
  }, []);

  const openWidgetChat = useCallback((prefill: string, pageContext: Record<string, any>) => {
    setChatContext({ prefill, pageContext });
    setChatDrawerOpen(true);
  }, []);

  const startNewChat = useCallback(() => {
    setCurrentChatId(null);
    setChatContext(undefined);
    navigateTo({ type: 'chat' });
  }, [navigateTo]);

  const openChatWithPrompt = useCallback((prompt: string, label?: string) => {
    setCurrentChatId(null);
    setChatContext({ prefill: prompt, prefillLabel: label });
    navigateTo({ type: 'chat' });
  }, [navigateTo]);

  const loadChat = useCallback((chatId: string) => {
    setCurrentChatId(chatId);
    setChatContext(undefined);
    navigateTo({ type: 'chat' });
  }, [navigateTo]);

  return (
    <NavigationContext.Provider value={{
      currentView,
      navigateTo,
      goBack,
      canGoBack: history.length > 1,
      market,
      setMarket,
      homeTab,
      setHomeTab,
      chatDrawerOpen,
      setChatDrawerOpen,
      chatContext,
      openChatAbout,
      openWidgetChat,
      currentChatId,
      setCurrentChatId,
      startNewChat,
      openChatWithPrompt,
      loadChat,
      openStock,
    }}>
      {children}
    </NavigationContext.Provider>
  );
}

export function useNavigation() {
  const context = useContext(NavigationContext);
  if (context === undefined) {
    throw new Error('useNavigation must be used within a NavigationProvider');
  }
  return context;
}
