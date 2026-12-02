'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { widgetsApi } from '@/lib/api';
import { useNavigation } from '@/contexts/NavigationContext';
import WidgetCanvas from './WidgetCanvas';
import type { Widget, WidgetSummary, WidgetData } from './types';

export default function WidgetsPanel({ widgetId }: { widgetId?: string }) {
  return widgetId ? <WidgetDetail widgetId={widgetId} /> : <WidgetList />;
}

// ── list ────────────────────────────────────────────────────────────────────
function WidgetList() {
  const { navigateTo, openChatWithPrompt } = useNavigation();
  const [widgets, setWidgets] = useState<WidgetSummary[] | null>(null);

  useEffect(() => {
    widgetsApi.list().then(setWidgets).catch(() => setWidgets([]));
  }, []);

  if (widgets === null) {
    return <div className="h-full overflow-y-auto p-6 grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3 auto-rows-min">
      {[0, 1, 2].map((i) => <div key={i} className="h-28 rounded-xl bg-gray-100 animate-pulse" />)}
    </div>;
  }

  if (widgets.length === 0) {
    return (
      <div className="h-full flex flex-col items-center justify-center py-20 text-center px-6">
        <div className="text-4xl mb-3">📊</div>
        <div className="text-lg font-bold text-stone-900">No boards yet</div>
        <p className="text-sm text-stone-500 mt-1 max-w-md">
          Ask Finch to build a live dashboard for your holdings, a sector, or a macro theme — it refreshes automatically with sourced data.
        </p>
        <div className="flex flex-wrap items-center justify-center gap-2 mt-5">
          <button
            onClick={() => openChatWithPrompt('Build me a live board tracking my holdings and watchlist: daily performance, valuation multiples, and upcoming earnings.', 'Build portfolio board')}
            className="px-4 py-2 rounded-xl bg-emerald-600 hover:bg-emerald-700 text-white text-[13px] font-bold transition-colors"
          >
            Build my portfolio board
          </button>
          <button
            onClick={() => openChatWithPrompt('Build me a live macro & rates monitor board tracking S&P 500, 10Y Treasury yield, VIX, oil, and gold.', 'Build macro board')}
            className="px-4 py-2 rounded-xl bg-white border border-stone-200 hover:border-stone-300 text-stone-700 text-[13px] font-semibold transition-colors"
          >
            Build a macro &amp; rates monitor
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6">
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-3">
        {widgets.map((w, i) => (
          <button
            key={w.id}
            onClick={() => navigateTo({ type: 'widgets', widgetId: w.id })}
            className="text-left p-4 rounded-xl border border-gray-200 shadow-sm bg-white hover:border-emerald-200 hover-lift transition-colors"
            style={{ animationDelay: `${i * 40}ms` }}
          >
            <div className="flex items-start gap-3">
              <div className="text-2xl shrink-0">{w.emoji || '📊'}</div>
              <div className="min-w-0 flex-1">
                <div className="font-semibold text-gray-900 truncate">{w.title}</div>
                {w.description && <div className="text-xs text-gray-500 line-clamp-2 mt-0.5">{w.description}</div>}
                <div className="flex items-center gap-2 mt-2">
                  {w.visibility === 'public' && (
                    <span className="text-[10px] px-1.5 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">Public</span>
                  )}
                  {(w.tags || []).slice(0, 2).map((t) => (
                    <span key={t} className="text-[10px] px-1.5 py-0.5 rounded bg-gray-50 text-gray-500 border border-gray-200">{t}</span>
                  ))}
                </div>
              </div>
            </div>
          </button>
        ))}
      </div>
    </div>
  );
}

// ── detail (with view-driven polling) ────────────────────────────────────────
function WidgetDetail({ widgetId }: { widgetId: string }) {
  const { goBack, openWidgetChat, chatDrawerOpen } = useNavigation();
  const [widget, setWidget] = useState<Widget | null>(null);
  const [data, setData] = useState<WidgetData | undefined>();
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const reloadWidget = useCallback(() => {
    widgetsApi.get(widgetId).then(setWidget).catch(() => {});
  }, [widgetId]);

  useEffect(() => {
    widgetsApi.get(widgetId).then(setWidget).catch(() => setWidget(null));
  }, [widgetId]);

  // While the edit chat is open, poll the widget spec so agent edits appear
  // live; refetch once more when the chat closes to catch the final state.
  useEffect(() => {
    if (!chatDrawerOpen) { reloadWidget(); return; }
    const t = setInterval(reloadWidget, 5000);
    return () => clearInterval(t);
  }, [chatDrawerOpen, reloadWidget]);

  const editWithAI = () => {
    if (!widget) return;
    openWidgetChat(
      `I'm looking at my "${widget.title}" widget and want to change it: `,
      { widget_id: widget.id, widget_title: widget.title, widget_spec: widget.spec },
    );
  };

  const refresh = useCallback(() => {
    if (document.visibilityState !== 'visible') return;
    widgetsApi.getData(widgetId).then(setData).catch(() => {});
  }, [widgetId]);

  // Poll on the widget's interval, only while the tab is visible.
  useEffect(() => {
    if (!widget) return;
    refresh();
    const intervalMs = Math.max(60, widget.spec?.refresh?.interval_seconds || 60) * 1000;
    const start = () => {
      if (timerRef.current) return;
      timerRef.current = setInterval(refresh, intervalMs);
    };
    const stop = () => {
      if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null; }
    };
    const onVis = () => { if (document.visibilityState === 'visible') { refresh(); start(); } else stop(); };
    start();
    document.addEventListener('visibilitychange', onVis);
    return () => { stop(); document.removeEventListener('visibilitychange', onVis); };
  }, [widget, refresh]);

  const doPublish = async () => {
    if (!widget) return;
    setBusy(true);
    try {
      const updated = await widgetsApi.publish(widget.id, widget.visibility === 'public');
      setWidget(updated);
      if (updated.visibility === 'public' && updated.slug) {
        const url = `${window.location.origin}/share/widget/${updated.slug}`;
        await navigator.clipboard.writeText(url).catch(() => {});
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      }
    } finally { setBusy(false); }
  };

  const doDelete = async () => {
    if (!widget || !window.confirm('Delete this widget?')) return;
    await widgetsApi.delete(widget.id);
    goBack();
  };

  if (!widget) return <div className="p-6"><div className="h-8 w-48 bg-gray-100 rounded animate-pulse" /></div>;

  return (
    <div className="h-full overflow-y-auto p-4 sm:p-6 max-w-6xl mx-auto">
      <div className="flex items-start justify-between gap-4 mb-5">
        <div className="flex items-center gap-3 min-w-0">
          <button onClick={goBack} className="text-gray-400 hover:text-gray-600 shrink-0" aria-label="Back">
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M15 18l-6-6 6-6" /></svg>
          </button>
          <div className="text-2xl shrink-0">{widget.emoji || '📊'}</div>
          <div className="min-w-0">
            <h1 className="text-lg font-semibold text-gray-900 truncate">{widget.title}</h1>
            {widget.description && <p className="text-xs text-gray-500 line-clamp-1">{widget.description}</p>}
          </div>
        </div>
        {widget.is_owner && (
          <div className="flex items-center gap-2 shrink-0">
            <button
              onClick={editWithAI}
              className="px-3 py-1.5 text-xs font-medium rounded-lg border border-gray-200 text-gray-700 hover:border-emerald-300 hover:text-emerald-600 flex items-center gap-1.5"
            >
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M12 3l1.9 5.8L20 11l-6.1 2.2L12 19l-1.9-5.8L4 11l6.1-2.2z"/></svg>
              Edit with AI
            </button>
            <button
              onClick={doPublish}
              disabled={busy}
              className="px-3 py-1.5 text-xs font-medium rounded-lg bg-emerald-600 text-white hover:bg-emerald-500 disabled:opacity-50"
            >
              {copied ? 'Link copied!' : widget.visibility === 'public' ? 'Unpublish' : 'Share'}
            </button>
            <button onClick={doDelete} className="px-2 py-1.5 text-xs text-gray-400 hover:text-red-500" aria-label="Delete">
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"><path d="M3 6h18M8 6V4a2 2 0 012-2h4a2 2 0 012 2v2m3 0v14a2 2 0 01-2 2H7a2 2 0 01-2-2V6" /></svg>
            </button>
          </div>
        )}
      </div>

      {widget.visibility === 'public' && widget.slug && (
        <div className="mb-4 text-xs text-gray-500">
          Public at{' '}
          <a href={`/share/widget/${widget.slug}`} target="_blank" rel="noreferrer" className="text-emerald-600 hover:underline">
            /share/widget/{widget.slug}
          </a>
          {' · '}{widget.view_count} views · {widget.clone_count} clones
        </div>
      )}

      <WidgetCanvas spec={widget.spec} data={data} meta={{ title: widget.title, emoji: widget.emoji, slug: widget.slug }} />
    </div>
  );
}
