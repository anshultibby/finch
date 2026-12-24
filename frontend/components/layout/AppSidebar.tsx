'use client';

import React, { forwardRef, useImperativeHandle, useState, useEffect, useCallback, useRef } from 'react';
import { Home, Briefcase, SlidersHorizontal, Layers, MessageSquare, SquarePen } from 'lucide-react';
import { chatApi } from '@/lib/api';
import ProfileDropdown from '../ProfileDropdown';
import ChatItemMenu from '@/components/chat/ChatItemMenu';
import FinchLogo from '@/components/shared/FinchLogo';
import type { View } from '@/contexts/NavigationContext';
import { useCredits } from '@/contexts/CreditsContext';
import { usePendingTrades } from '@/hooks/usePendingTrades';
import { runTimestamp, exactTime } from '@/lib/utils/time';

// ─────────────────────────────────────────────────────────────────────────────
// Types
// ─────────────────────────────────────────────────────────────────────────────

interface Chat {
  chat_id: string;
  title: string | null;
  icon: string | null;
  created_at: string;
  updated_at: string;
  is_public?: boolean;
  share_token?: string | null;
  // Automation-run chats only.
  job_id?: string;
  job_name?: string;
  run_number?: number;
}

interface AppSidebarProps {
  userId: string;
  currentView: View;
  onNavigate: (view: View) => void;
  currentChatId: string | null;
  onSelectChat: (chatId: string) => void;
  onNewChat: () => void;
  refreshTrigger?: number;
  isCreatingChat?: boolean;
  isStreamingChat?: boolean;
}

export interface AppSidebarRef {
  updateChatTitle: (chatId: string, title: string, icon: string) => void;
}

// ─────────────────────────────────────────────────────────────────────────────
// Nav items config
// ─────────────────────────────────────────────────────────────────────────────

interface NavItem {
  id: string;
  label: string;
  view: View;
  icon: React.ReactNode;
  mobileNav?: boolean;
}

function viewMatch(current: View, target: View): boolean {
  if (current.type === target.type) return true;
  if (target.type === 'portfolio') {
    return current.type === 'watching' || current.type === 'calendar' || current.type === 'trader' || current.type === 'jobs';
  }
  if (target.type === 'workspace') {
    return current.type === 'widgets' || current.type === 'tasks' || current.type === 'memory-store';
  }
  if (target.type === 'chat') {
    return current.type === 'assistant';
  }
  return false;
}

// ─────────────────────────────────────────────────────────────────────────────
// Desktop sidebar
// ─────────────────────────────────────────────────────────────────────────────

const AppSidebar = forwardRef<AppSidebarRef, AppSidebarProps>(({
  userId,
  currentView,
  onNavigate,
  currentChatId,
  onSelectChat,
  onNewChat,
  refreshTrigger,
  isCreatingChat,
  isStreamingChat,
}, ref) => {
  const [chats, setChats] = useState<Chat[]>([]);
  const [isLoading, setIsLoading] = useState(false);
  const [expanded, setExpanded] = useState(true);
  const { trades: pendingTrades } = usePendingTrades(!!userId);
  // Re-render every 30s while a proposal is pending so the countdown stays honest.
  const [, setExpiryTick] = useState(0);
  useEffect(() => {
    if (pendingTrades.length === 0) return;
    const t = setInterval(() => setExpiryTick(n => n + 1), 30_000);
    return () => clearInterval(t);
  }, [pendingTrades.length]);
  const pendingExpiryLabel = (() => {
    const next = pendingTrades
      .map(t => (t.expires_at ? new Date(t.expires_at).getTime() : Infinity))
      .sort((a, b) => a - b)[0];
    if (!next || next === Infinity) return null;
    const mins = Math.max(0, Math.round((next - Date.now()) / 60000));
    return mins < 60 ? `${mins}m left` : `${Math.floor(mins / 60)}h left`;
  })();
  const [chatsCollapsed, setChatsCollapsed] = useState(false);
  // Automation runs are noisy and rarely the thing you came for — collapsed by
  // default, and not fetched at all until the section is opened.
  const [runsCollapsed, setRunsCollapsed] = useState(true);
  const [runs, setRuns] = useState<Chat[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsLoaded, setRunsLoaded] = useState(false);
  const { credits, loading: creditsLoading, openModal: openCreditsModal } = useCredits();
  const [searchQuery, setSearchQuery] = useState('');
  const [hasMore, setHasMore] = useState(false);
  const [isLoadingMore, setIsLoadingMore] = useState(false);
  const chatListRef = useRef<HTMLDivElement>(null);
  const searchTimerRef = useRef<ReturnType<typeof setTimeout>>();
  const PAGE_SIZE = 30;
  // Four clear top-level destinations — no bouncing back to Home to switch tools.
  const navItems: NavItem[] = [
    { id: 'home', label: 'Today', view: { type: 'home' }, icon: <Home className="w-[17px] h-[17px] flex-shrink-0" strokeWidth={1.85} /> },
    { id: 'portfolio', label: 'Portfolio', view: { type: 'portfolio', tab: 'book' }, icon: <Briefcase className="w-[17px] h-[17px] flex-shrink-0" strokeWidth={1.85} /> },
    { id: 'screener', label: 'Screener', view: { type: 'screener' }, icon: <SlidersHorizontal className="w-[17px] h-[17px] flex-shrink-0" strokeWidth={1.85} /> },
    { id: 'workspace', label: 'Workspace', view: { type: 'workspace', tab: 'boards' }, icon: <Layers className="w-[17px] h-[17px] flex-shrink-0" strokeWidth={1.85} /> },
  ];

  const mobileNavItems: NavItem[] = [
    { id: 'home', label: 'Today', view: { type: 'home' }, icon: <Home className="w-[18px] h-[18px]" strokeWidth={1.85} />, mobileNav: true },
    { id: 'portfolio', label: 'Portfolio', view: { type: 'portfolio', tab: 'book' }, icon: <Briefcase className="w-[18px] h-[18px]" strokeWidth={1.85} />, mobileNav: true },
    { id: 'screener', label: 'Screener', view: { type: 'screener' }, icon: <SlidersHorizontal className="w-[18px] h-[18px]" strokeWidth={1.85} />, mobileNav: true },
    { id: 'chat', label: 'Ask', view: { type: 'chat' }, icon: <MessageSquare className="w-[18px] h-[18px]" strokeWidth={1.85} />, mobileNav: true },
  ];

  const loadChats = useCallback(async (search?: string) => {
    if (!userId) return;
    setIsLoading(true);
    try {
      const response = await chatApi.getUserChats(userId, {
        search: search || undefined,
        limit: PAGE_SIZE,
        offset: 0,
      });
      const fetched = response.chats || [];
      setHasMore(!!response.has_more);
      setChats(prev => {
        const localTitles = new Map(
          prev.filter(c => c.title).map(c => [c.chat_id, c])
        );
        return fetched.map(c =>
          !c.title && localTitles.has(c.chat_id)
            ? { ...c, title: localTitles.get(c.chat_id)!.title, icon: localTitles.get(c.chat_id)!.icon }
            : c
        );
      });
    } catch { /* ignore */ } finally { setIsLoading(false); }
  }, [userId]);

  const loadMoreChats = useCallback(async () => {
    if (!userId || isLoadingMore || !hasMore) return;
    setIsLoadingMore(true);
    try {
      const response = await chatApi.getUserChats(userId, {
        search: searchQuery || undefined,
        limit: PAGE_SIZE,
        offset: chats.length,
      });
      const fetched = response.chats || [];
      setHasMore(!!response.has_more);
      setChats(prev => [...prev, ...fetched]);
    } catch { /* ignore */ } finally { setIsLoadingMore(false); }
  }, [userId, isLoadingMore, hasMore, searchQuery, chats.length]);

  const loadRuns = useCallback(async () => {
    if (!userId) return;
    setRunsLoading(true);
    try {
      const response = await chatApi.getUserChats(userId, { limit: PAGE_SIZE, source: 'automation' });
      setRuns(response.chats || []);
      setRunsLoaded(true);
    } catch { /* ignore */ } finally { setRunsLoading(false); }
  }, [userId]);

  const toggleRuns = useCallback(() => {
    setRunsCollapsed(c => {
      if (c && !runsLoaded) loadRuns();   // first open pays for the fetch
      return !c;
    });
  }, [runsLoaded, loadRuns]);

  const updateChatTitle = useCallback((chatId: string, title: string, icon: string) => {
    setChats(prev => {
      const exists = prev.find(c => c.chat_id === chatId);
      if (exists) return prev.map(c => c.chat_id === chatId ? { ...c, title, icon } : c);
      return [{ chat_id: chatId, title, icon, created_at: new Date().toISOString(), updated_at: new Date().toISOString() }, ...prev];
    });
  }, []);

  const handleRenamed = useCallback((chatId: string, title: string) => {
    setChats(prev => prev.map(c => c.chat_id === chatId ? { ...c, title } : c));
  }, []);

  const handleDeleted = useCallback((chatId: string) => {
    setChats(prev => prev.filter(c => c.chat_id !== chatId));
    // If the active chat was deleted, start a fresh chat so the view isn't stale.
    if (chatId === currentChatId) onNewChat();
  }, [currentChatId, onNewChat]);

  const handleShareChange = useCallback((chatId: string, isPublic: boolean, shareToken: string | null) => {
    setChats(prev => prev.map(c => c.chat_id === chatId ? { ...c, is_public: isPublic, share_token: shareToken } : c));
  }, []);

  useImperativeHandle(ref, () => ({ updateChatTitle }), [updateChatTitle]);

  useEffect(() => { loadChats(searchQuery); }, [loadChats, refreshTrigger]);
  // Keep an open run list current; a closed one stays unfetched.
  useEffect(() => { if (!runsCollapsed) loadRuns(); }, [refreshTrigger]);
  useEffect(() => {
    if (currentChatId) {
      const timer = setTimeout(() => loadChats(searchQuery), 100);
      return () => clearTimeout(timer);
    }
  }, [currentChatId, loadChats]);

  const searchMountRef = useRef(true);
  useEffect(() => {
    if (searchMountRef.current) { searchMountRef.current = false; return; }
    if (searchTimerRef.current) clearTimeout(searchTimerRef.current);
    searchTimerRef.current = setTimeout(() => loadChats(searchQuery), 300);
    return () => { if (searchTimerRef.current) clearTimeout(searchTimerRef.current); };
  }, [searchQuery]);

  const handleChatListScroll = useCallback(() => {
    const el = chatListRef.current;
    if (!el || !hasMore || isLoadingMore) return;
    if (el.scrollTop + el.clientHeight >= el.scrollHeight - 40) {
      loadMoreChats();
    }
  }, [hasMore, isLoadingMore, loadMoreChats]);

  return (
    <>
      {/* Desktop obsidian navigation rail */}
      <div className={`hidden md:flex h-full bg-[#0d131f] text-slate-200 border-r border-slate-800/80 flex-col flex-shrink-0 transition-all duration-200 ${expanded ? 'w-56' : 'w-14'}`}>
        {/* Header */}
        <div className={`group/header flex items-center py-3.5 px-3 flex-shrink-0 ${expanded ? 'justify-between' : 'justify-center'}`}>
          {expanded ? (
            <>
              <div className="flex items-center gap-2">
                <FinchLogo size={24} />
                <span className="font-bold text-white tracking-tight text-[15px]">Finch</span>
              </div>
              <div className="flex items-center gap-1.5">
                {!creditsLoading && (
                  <button
                    onClick={openCreditsModal}
                    className="flex items-center gap-1 px-2 py-1 rounded-full bg-amber-400/10 border border-amber-400/20 hover:bg-amber-400/15 transition-colors"
                    title="Credits"
                  >
                    <svg className="w-3.5 h-3.5 text-amber-400" viewBox="0 0 16 16" fill="currentColor">
                      <path d="M6 0L7.2 4.8 12 6 7.2 7.2 6 12 4.8 7.2 0 6 4.8 4.8z" />
                      <path d="M12 9l.7 2.3L15 12l-2.3.7L12 15l-.7-2.3L9 12l2.3-.7z" />
                    </svg>
                    <span className="text-xs font-semibold text-amber-300 tabular-nums">{credits.toLocaleString()}</span>
                  </button>
                )}
                <button onClick={() => setExpanded(false)}
                  className="p-1.5 rounded-lg hover:bg-white/[0.08] text-slate-400 hover:text-white transition-colors"
                  title="Collapse">
                  <svg className="w-[18px] h-[18px]" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                    <rect x="3" y="3" width="18" height="18" rx="2" strokeWidth={1.8} />
                    <path strokeLinecap="round" strokeWidth={1.8} d="M9 3v18" />
                  </svg>
                </button>
              </div>
            </>
          ) : (
            <button onClick={() => setExpanded(true)} className="relative w-[24px] h-[24px] group/logo">
              <span className="absolute inset-0 flex items-center justify-center group-hover/logo:opacity-0 transition-opacity">
                <FinchLogo size={24} />
              </span>
              <span className="absolute inset-0 flex items-center justify-center opacity-0 group-hover/logo:opacity-100 transition-opacity text-slate-300">
                <svg className="w-[18px] h-[18px]" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <rect x="3" y="3" width="18" height="18" rx="2" strokeWidth={1.8} />
                  <path strokeLinecap="round" strokeWidth={1.8} d="M9 3v18" />
                </svg>
              </span>
            </button>
          )}
        </div>

        {/* Main nav */}
        <div className="flex-1 flex flex-col min-h-0">
          <div className="px-2.5 space-y-0.5 flex-shrink-0">
            {/* New Chat */}
            <button
              onClick={onNewChat}
              data-testid="nav-new-chat"
              className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-xl text-[13.5px] transition-all mb-2 ${
                currentView.type === 'chat' && !currentChatId
                  ? 'bg-emerald-400 text-slate-950 shadow-md shadow-emerald-500/20'
                  : 'bg-emerald-500 text-slate-950 hover:bg-emerald-400 shadow-sm shadow-emerald-500/15'
              } ${expanded ? '' : 'justify-center'}`}
              title={!expanded ? 'New chat' : undefined}
            >
              <SquarePen className="w-[16px] h-[16px] flex-shrink-0" strokeWidth={2.2} />
              {expanded && <span className="font-bold">New chat</span>}
            </button>

            {navItems.map(item => {
              const active = viewMatch(currentView, item.view);
              return (
                <button key={item.id} data-testid={`nav-${item.id}`} onClick={() => onNavigate(item.view)}
                  className={`w-full flex items-center gap-2.5 px-2.5 py-2 rounded-xl text-[13.5px] transition-all ${
                    active
                      ? 'bg-white/[0.11] text-white font-semibold ring-1 ring-white/[0.1] shadow-sm'
                      : 'text-slate-400 hover:bg-white/[0.06] hover:text-slate-100 font-medium'
                  } ${expanded ? '' : 'justify-center'}`}
                  title={!expanded ? item.label : undefined}>
                  <span className={active ? 'text-emerald-400' : 'text-slate-500'}>{item.icon}</span>
                  {expanded && <span>{item.label}</span>}
                </button>
              );
            })}

            {/* Pending approvals — a trade waiting on the user outranks nav.
                Visible from any view; lands on Portfolio → Trading where the approval card is. */}
            {pendingTrades.length > 0 && (
              <button
                onClick={() => onNavigate({ type: 'portfolio', tab: 'trading' })}
                className={`w-full flex items-center gap-2 px-2.5 py-2 rounded-xl bg-emerald-500/15 border border-emerald-400/30 hover:bg-emerald-500/25 transition-colors mt-1.5 ${expanded ? '' : 'justify-center'}`}
                title={!expanded ? `${pendingTrades.length} trade${pendingTrades.length > 1 ? 's' : ''} waiting for approval` : undefined}
              >
                <span className="relative flex h-2 w-2 flex-shrink-0">
                  <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
                  <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-400" />
                </span>
                {expanded ? (
                  <>
                    <span className="text-xs font-bold text-emerald-300">
                      {pendingTrades.length} trade{pendingTrades.length > 1 ? 's' : ''} waiting
                    </span>
                    {pendingExpiryLabel && (
                      <span className="ml-auto text-[11px] font-semibold text-emerald-400 tabular-nums">{pendingExpiryLabel}</span>
                    )}
                  </>
                ) : (
                  <span className="text-[11px] font-bold text-emerald-300">{pendingTrades.length}</span>
                )}
              </button>
            )}
          </div>

          {/* Divider */}
          <div className="mx-3 my-2.5 border-t border-white/[0.08] flex-shrink-0" />

          {/* Chats section — scrollable with search */}
          {expanded && (
            <div className="flex flex-col min-h-0 flex-1 pb-2">
              <button onClick={() => setChatsCollapsed(c => !c)}
                className="w-full flex items-center justify-between px-3.5 py-1.5 text-[11.5px] font-bold uppercase tracking-wider text-slate-500 hover:text-slate-300 transition-colors flex-shrink-0">
                <span>Chats</span>
                <svg className={`w-3 h-3 transition-transform ${chatsCollapsed ? '' : 'rotate-90'}`}
                  fill="currentColor" viewBox="0 0 20 20">
                  <path fillRule="evenodd" d="M7.293 4.707a1 1 0 010 1.414L3.414 10l3.879 3.879a1 1 0 01-1.414 1.414l-4.586-4.586a1 1 0 010-1.414l4.586-4.586a1 1 0 011.414 0z" clipRule="evenodd" transform="rotate(180 10 10)" />
                </svg>
              </button>
              {!chatsCollapsed && (
                <>
                  {/* Search input */}
                  <div className="px-2.5 mb-1.5 flex-shrink-0">
                    <div className="relative">
                      <svg className="absolute left-2.5 top-1/2 -translate-y-1/2 w-3.5 h-3.5 text-slate-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
                      </svg>
                      <input
                        type="text"
                        value={searchQuery}
                        onChange={e => setSearchQuery(e.target.value)}
                        placeholder="Search chats..."
                        className="w-full pl-8 pr-7 py-1.5 text-xs rounded-lg border border-white/10 bg-white/[0.05] text-slate-200 focus:outline-none focus:ring-1 focus:ring-emerald-400/40 focus:border-emerald-400/40 placeholder-slate-500"
                      />
                      {searchQuery && (
                        <button
                          onClick={() => setSearchQuery('')}
                          className="absolute right-1.5 top-1/2 -translate-y-1/2 p-0.5 rounded hover:bg-white/10 text-slate-400 hover:text-white"
                        >
                          <svg className="w-3 h-3" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                          </svg>
                        </button>
                      )}
                    </div>
                  </div>
                  {/* Scrollable chat list */}
                  <div
                    ref={chatListRef}
                    onScroll={handleChatListScroll}
                    className="overflow-y-auto min-h-0 flex-1 px-2.5 space-y-0.5"
                  >
                    {isCreatingChat && (
                      <div className="flex items-center gap-2.5 px-2 py-2 rounded-lg bg-emerald-500/10 border border-emerald-400/20">
                        <div className="w-4 h-4 border-2 border-emerald-400/40 border-t-emerald-400 rounded-full animate-spin flex-shrink-0" />
                        <span className="text-xs text-emerald-300">Creating chat...</span>
                      </div>
                    )}
                    {chats.length === 0 && !isCreatingChat && !isLoading && (
                      <div className="px-2 py-2 text-xs text-slate-500">
                        {searchQuery ? 'No matching chats' : 'No chats yet'}
                      </div>
                    )}
                    {chats.map(chat => {
                      const isActive = chat.chat_id === currentChatId && currentView.type === 'chat';
                      const isChatStreaming = chat.chat_id === currentChatId && isStreamingChat;
                      return (
                        <div key={chat.chat_id}
                          className={`group relative flex items-center gap-1 rounded-lg text-[13px] transition-colors ${
                            isActive ? 'bg-white/[0.11] text-white font-medium ring-1 ring-white/10' : 'text-slate-400 hover:bg-white/[0.06] hover:text-slate-100'
                          }`}>
                          <button onClick={() => onSelectChat(chat.chat_id)}
                            className="flex items-center gap-2 pl-2.5 pr-1 py-1.5 flex-1 min-w-0 text-left">
                            {isChatStreaming && (
                              <span className="relative flex-shrink-0 w-2 h-2">
                                <span className="absolute inset-0 rounded-full bg-emerald-400 animate-ping opacity-75" />
                                <span className="relative block w-2 h-2 rounded-full bg-emerald-400" />
                              </span>
                            )}
                            <span className="truncate flex-1">{chat.title || 'New Chat'}</span>
                          </button>
                          <ChatItemMenu
                            chatId={chat.chat_id}
                            title={chat.title}
                            isPublic={chat.is_public}
                            shareToken={chat.share_token}
                            onRenamed={handleRenamed}
                            onDeleted={handleDeleted}
                            onShareChange={handleShareChange}
                            buttonClassName={`mr-1 text-slate-400 hover:text-white ${isActive ? '' : 'opacity-0 group-hover:opacity-100'}`}
                          />
                        </div>
                      );
                    })}
                    {isLoadingMore && (
                      <div className="flex justify-center py-2">
                        <div className="w-4 h-4 border-2 border-slate-700 border-t-emerald-400 rounded-full animate-spin" />
                      </div>
                    )}
                  </div>
                </>
              )}
            </div>
          )}

          {/* Automation runs — one transcript per run, collapsed by default */}
          {expanded && (
            <div className="flex flex-col flex-shrink-0 border-t border-white/[0.08] pt-1.5 pb-2">
              <button onClick={toggleRuns}
                aria-expanded={!runsCollapsed}
                className="w-full flex items-center justify-between px-3.5 py-1.5 text-[11.5px] font-bold uppercase tracking-wider text-slate-500 hover:text-slate-300 transition-colors flex-shrink-0">
                <span>Automation runs</span>
                <svg className={`w-3 h-3 transition-transform ${runsCollapsed ? '' : 'rotate-90'}`}
                  fill="currentColor" viewBox="0 0 20 20">
                  <path fillRule="evenodd" d="M7.293 4.707a1 1 0 010 1.414L3.414 10l3.879 3.879a1 1 0 01-1.414 1.414l-4.586-4.586a1 1 0 010-1.414l4.586-4.586a1 1 0 011.414 0z" clipRule="evenodd" transform="rotate(180 10 10)" />
                </svg>
              </button>
              {!runsCollapsed && (
                <div className="overflow-y-auto max-h-56 px-2.5 space-y-0.5">
                  {runsLoading && runs.length === 0 && (
                    <div className="flex justify-center py-3">
                      <div className="w-4 h-4 border-2 border-slate-700 border-t-emerald-400 rounded-full animate-spin" />
                    </div>
                  )}
                  {!runsLoading && runs.length === 0 && (
                    <div className="px-2 py-2 text-xs text-slate-500">No runs yet</div>
                  )}
                  {runs.map(run => {
                    const isActive = run.chat_id === currentChatId && currentView.type === 'chat';
                    return (
                      <button key={run.chat_id} onClick={() => onSelectChat(run.chat_id)}
                        title={`${run.title || 'Automation'} — ${exactTime(run.updated_at)}`}
                        className={`w-full text-left rounded-lg px-2.5 py-1.5 transition-colors ${
                          isActive ? 'bg-white/[0.11] text-white ring-1 ring-white/10' : 'text-slate-400 hover:bg-white/[0.06] hover:text-slate-100'
                        }`}>
                        <span className="block truncate text-[13px]">{run.title || 'Automation'}</span>
                        <span className="block truncate text-[11px] text-slate-500">
                          {runTimestamp(run.updated_at)}
                        </span>
                      </button>
                    );
                  })}
                </div>
              )}
            </div>
          )}
        </div>

        {/* Profile */}
        <div className={`flex-shrink-0 border-t border-white/[0.08] px-2.5 py-2.5 ${expanded ? '' : 'flex justify-center'}`}>
          <ProfileDropdown collapsed={!expanded} dark />
        </div>
      </div>

      {/* Mobile bottom nav */}
      <div className="md:hidden fixed bottom-0 inset-x-0 z-40 bg-white border-t border-gray-200 safe-area-bottom">
        <div className="flex items-center justify-around px-2 py-1">
          {mobileNavItems.map(item => {
            const active = viewMatch(currentView, item.view);
            const isHome = item.id === 'home';
            return (
              <button key={item.id} onClick={() => item.id === 'chat' ? onNewChat() : onNavigate(item.view)}
                className={`relative flex flex-col items-center gap-0.5 px-3 py-1.5 rounded-lg transition-colors min-w-[56px] ${
                  active ? 'text-emerald-600' : 'text-gray-400'
                }`}>
                {item.icon}
                <span className="text-[10px] font-medium">{item.label}</span>
                {isHome && isStreamingChat && !active && (
                  <span className="absolute top-1 right-2 w-2 h-2">
                    <span className="absolute inset-0 rounded-full bg-emerald-400 animate-ping opacity-75" />
                    <span className="relative block w-2 h-2 rounded-full bg-emerald-500" />
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>
    </>
  );
});

AppSidebar.displayName = 'AppSidebar';
export default AppSidebar;
