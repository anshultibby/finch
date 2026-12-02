'use client';

import React, { useState, KeyboardEvent, useRef, useEffect, DragEvent, useMemo } from 'react';
import {
  TrendingUp, Scale, Feather, FileText, LineChart, Plus, X, Loader2, ArrowUpRight, Sparkles,
} from 'lucide-react';
import type { ModelOption, ImageAttachment, FileAttachment } from '@/lib/types';
import { chatFilesApi, ideasApi, thesesApi, watchlistApi, type TradeIdea } from '@/lib/api';
import { useAuth } from '@/contexts/AuthContext';
import ModelPicker from './ModelPicker';

interface NewChatWelcomeProps {
  onSendMessage: (message: string, images?: ImageAttachment[], skills?: string[], files?: FileAttachment[]) => void;
  disabled?: boolean;
  prefillMessage?: string;
  prefillLabel?: string;
  models?: ModelOption[];
  model?: string;
  onModelChange?: (id: string) => void;
}

const DOCUMENT_TYPES = ['application/pdf', 'text/csv', 'application/vnd.ms-excel',
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'];

export default function NewChatWelcome({ onSendMessage, disabled = false, prefillMessage, prefillLabel, models, model, onModelChange }: NewChatWelcomeProps) {
  const { user } = useAuth();
  const [message, setMessage] = useState('');
  const [images, setImages] = useState<ImageAttachment[]>([]);
  const [files, setFiles] = useState<FileAttachment[]>([]);
  const [uploading, setUploading] = useState(false);
  const [isDragging, setIsDragging] = useState(false);
  const [ideas, setIdeas] = useState<TradeIdea[]>([]);
  const [focusSymbol, setFocusSymbol] = useState<string>('NVDA');
  const [hasHoldings, setHasHoldings] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const draftChatIdRef = useRef<string>(typeof crypto !== 'undefined' ? crypto.randomUUID() : 'draft');

  // Personalize the chat landing around the user's real stocks & open ideas.
  useEffect(() => {
    if (!user) return;
    let alive = true;
    ideasApi.list(10)
      .then(d => alive && setIdeas((d.ideas || []).filter(i => i.status === 'proposed' && i.outcome === 'pending')))
      .catch(() => {});
    Promise.all([
      thesesApi.list().catch(() => ({ theses: [], owned: [] as string[] })),
      watchlistApi.getWatchlist(user.id).catch(() => ({ symbols: [] })),
    ]).then(([t, wl]) => {
      if (!alive) return;
      const owned = t.owned || [];
      setHasHoldings(owned.length > 0);
      const wlRaw = wl?.symbols || wl?.watchlist || [];
      const firstWl = wlRaw[0] ? (typeof wlRaw[0] === 'string' ? wlRaw[0] : wlRaw[0].symbol) : undefined;
      const pick = owned[0] || firstWl;
      if (pick) setFocusSymbol(String(pick).toUpperCase());
    });
    return () => { alive = false; };
  }, [user]);

  useEffect(() => {
    if (prefillMessage) {
      setMessage(prefillMessage);
      setTimeout(() => {
        const t = textareaRef.current;
        if (!t) return;
        t.focus();
        t.style.height = 'auto';
        t.style.height = Math.min(t.scrollHeight, 220) + 'px';
        t.setSelectionRange(t.value.length, t.value.length);
      }, 50);
    }
  }, [prefillMessage]);

  const suggestions = useMemo(() => {
    const s = focusSymbol;
    return [
      {
        icon: TrendingUp,
        title: hasHoldings ? 'What changed in my portfolio this week?' : 'What changed across my watchlist this week?',
        prompt: hasHoldings
          ? 'What changed in my portfolio this week — separate routine noise from real narrative shifts, and tell me what deserves attention.'
          : 'What changed across my watchlist this week — separate routine noise from real narrative shifts.',
      },
      {
        icon: Feather,
        title: `Help me write my thesis on ${s}`,
        prompt: `Help me write my thesis on ${s} — why I own or watch it and a concrete, checkable trigger that would make me wrong.`,
      },
      {
        icon: Scale,
        title: `Bull vs. bear case on ${s} — pick a side`,
        prompt: `Give me the strongest bull case and bear case on ${s}, backed by numbers from the financials — and pick a side.`,
      },
      {
        icon: FileText,
        title: `Read ${s}’s latest 10-K for risks and footnotes`,
        prompt: `Read ${s}'s latest 10-K and tell me what changed vs. last year, the 3 biggest risks, and anything buried in the footnotes.`,
      },
      {
        icon: LineChart,
        title: 'Screen for profitable 20%+ revenue growers',
        prompt: 'Find profitable mid-to-large cap software companies growing revenue over 20% with expanding margins.',
      },
    ];
  }, [focusSymbol, hasHoldings]);

  const processFile = async (file: File) => {
    if (file.type.startsWith('image/')) {
      const reader = new FileReader();
      reader.onload = (e) => {
        const result = e.target?.result as string;
        setImages(prev => [...prev, { data: result.split(',')[1], media_type: file.type }]);
      };
      reader.readAsDataURL(file);
    } else if (DOCUMENT_TYPES.includes(file.type) || file.name.endsWith('.pdf') || file.name.endsWith('.csv')) {
      setUploading(true);
      try {
        const attachment = await chatFilesApi.uploadFile(draftChatIdRef.current, file);
        setFiles(prev => [...prev, attachment]);
      } catch (e) {
        console.error('File upload failed:', e);
      } finally {
        setUploading(false);
      }
    }
  };

  const handleFileSelect = (e: React.ChangeEvent<HTMLInputElement>) => {
    Array.from(e.target.files || []).forEach(f => processFile(f));
    if (fileInputRef.current) fileInputRef.current.value = '';
  };

  const handleDragOver = (e: DragEvent<HTMLDivElement>) => { e.preventDefault(); setIsDragging(true); };
  const handleDragLeave = (e: DragEvent<HTMLDivElement>) => { e.preventDefault(); setIsDragging(false); };
  const handleDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    Array.from(e.dataTransfer.files).forEach(f => processFile(f));
  };

  const handleSubmit = () => {
    if ((message.trim() || images.length > 0 || files.length > 0) && !disabled && !uploading) {
      let fullMessage = message;
      if (files.length > 0) {
        const fileList = files.map(f => f.path).join('\n');
        fullMessage = `[Uploaded files]\n${fileList}\n\n${message}`;
      }
      onSendMessage(
        fullMessage,
        images.length > 0 ? images : undefined,
        undefined,
        files.length > 0 ? files : undefined,
      );
      setMessage('');
      setImages([]);
      setFiles([]);
    }
  };

  const handleKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit();
    }
  };

  const canSend = (message.trim() || images.length > 0 || files.length > 0) && !disabled && !uploading;

  return (
    <div className="flex flex-col h-full overflow-y-auto items-center justify-center px-5 py-10 bg-[#fafaf9]">
      <div className="w-full max-w-2xl">
        <div className="text-center mb-6">
          <h1 className="text-[28px] font-bold text-stone-900 tracking-tight">Ask Finch</h1>
          <p className="text-[13.5px] text-stone-500 mt-1">
            Your research analyst — knows your book, tracks your theses, and takes a stance.
          </p>
        </div>

        <input
          ref={fileInputRef}
          type="file"
          accept="image/*,.pdf,.csv,.xlsx,.xls"
          multiple
          onChange={handleFileSelect}
          className="hidden"
        />

        <div
          className={`rounded-2xl border bg-white shadow-sm transition-all ${
            isDragging ? 'border-emerald-400 bg-emerald-50/20' : 'border-stone-200 focus-within:border-emerald-400 focus-within:shadow-md'
          }`}
          onDragOver={handleDragOver}
          onDragLeave={handleDragLeave}
          onDrop={handleDrop}
        >
          {(images.length > 0 || files.length > 0 || uploading) && (
            <div className="flex flex-wrap gap-2 px-3 pt-3">
              {images.map((img, idx) => (
                <div key={`img-${idx}`} className="relative group">
                  <img
                    src={`data:${img.media_type};base64,${img.data}`}
                    alt={`Attachment ${idx + 1}`}
                    className="h-14 w-14 object-cover rounded-lg border border-stone-200"
                  />
                  <button
                    onClick={() => setImages(prev => prev.filter((_, i) => i !== idx))}
                    className="absolute -top-1.5 -right-1.5 bg-stone-800 text-white rounded-full w-5 h-5 flex items-center justify-center text-xs leading-none hover:bg-stone-900 transition-colors"
                  >
                    ×
                  </button>
                </div>
              ))}
              {files.map((f, idx) => (
                <div key={`file-${idx}`} className="flex items-center gap-1.5 bg-stone-100 rounded-lg px-2.5 py-1.5 text-sm text-stone-700">
                  <FileText className="w-4 h-4 text-red-500 flex-shrink-0" />
                  <span className="truncate max-w-[150px]">{f.name}</span>
                  <button
                    onClick={() => setFiles(prev => prev.filter((_, i) => i !== idx))}
                    className="text-stone-400 hover:text-stone-600 ml-0.5"
                  >
                    <X className="w-3.5 h-3.5" />
                  </button>
                </div>
              ))}
              {uploading && (
                <div className="flex items-center gap-1.5 bg-stone-50 rounded-lg px-2.5 py-1.5 text-sm text-stone-400">
                  <Loader2 className="w-4 h-4 animate-spin" />
                  Uploading...
                </div>
              )}
            </div>
          )}

          <textarea
            ref={textareaRef}
            value={message}
            onChange={(e) => {
              setMessage(e.target.value);
              const t = e.target;
              t.style.height = 'auto';
              t.style.height = Math.min(t.scrollHeight, 200) + 'px';
            }}
            onKeyDown={handleKeyDown}
            placeholder={isDragging ? 'Drop filings, PDFs, or CSVs here...' : 'Ask about a stock, your portfolio, or drop a 10-K...'}
            disabled={disabled}
            rows={2}
            autoFocus
            className="w-full resize-none bg-transparent px-5 py-4 text-stone-900 placeholder-stone-400 focus:outline-none text-[15px] leading-relaxed disabled:cursor-not-allowed"
            style={{ minHeight: '64px', maxHeight: '200px' }}
          />
          <div className="flex items-center justify-between px-3 py-2 gap-2">
            <div className="flex items-center gap-1">
              <button
                onClick={() => fileInputRef.current?.click()}
                disabled={disabled}
                title="Attach PDF, CSV, or image"
                className="flex items-center justify-center w-8 h-8 rounded-lg text-stone-400 hover:text-stone-600 hover:bg-stone-100 disabled:opacity-40 transition-all"
              >
                <Plus className="w-4 h-4" />
              </button>
            </div>
            <div className="flex items-center gap-1.5">
              {models && models.length > 0 && onModelChange && (
                <ModelPicker models={models} value={model} onChange={onModelChange} disabled={disabled} />
              )}
              <button
                onClick={handleSubmit}
                disabled={!canSend}
                className="p-2 bg-emerald-600 hover:bg-emerald-700 disabled:bg-stone-200 disabled:text-stone-400 text-white rounded-full transition-colors"
              >
                <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                  <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2.5} d="M5 12h14M12 5l7 7-7 7" />
                </svg>
              </button>
            </div>
          </div>
        </div>

        {/* Finch's open ideas (only shown when present) */}
        {ideas.length > 0 && (
          <div className="mt-6">
            <div className="text-[12px] font-bold uppercase tracking-wider text-stone-400 mb-2 flex items-center gap-1.5">
              <Sparkles className="w-3.5 h-3.5 text-emerald-600" /> Open ideas from Finch
            </div>
            <div className="bg-white border border-stone-200/80 rounded-2xl overflow-hidden divide-y divide-stone-100">
              {ideas.slice(0, 3).map(i => (
                <button
                  key={i.id}
                  onClick={() => !disabled && onSendMessage(
                    `Walk me through your ${i.direction} idea on ${i.symbol}: "${i.catalyst_summary}". What's the thesis, the bear case, and how would you size it for me?`,
                  )}
                  className="w-full flex items-center gap-3 px-4 py-3 text-left hover:bg-stone-50 transition-colors"
                >
                  <div className="flex-1 min-w-0">
                    <div className="text-[14px] font-bold text-stone-900">
                      <span className={i.direction === 'long' ? 'text-emerald-600' : 'text-rose-500'}>
                        {i.direction === 'long' ? '▲ ' : '▼ '}
                      </span>
                      {i.symbol}
                    </div>
                    <div className="text-[12.5px] text-stone-500 line-clamp-1">{i.catalyst_summary}</div>
                  </div>
                  <ArrowUpRight className="w-4 h-4 text-stone-400 flex-shrink-0" />
                </button>
              ))}
            </div>
          </div>
        )}

        {/* Personalized thesis-first starters */}
        <div className="mt-5">
          <div className="text-[12px] font-bold uppercase tracking-wider text-stone-400 mb-2">Try asking</div>
          <div className="bg-white border border-stone-200/80 rounded-2xl overflow-hidden divide-y divide-stone-100">
            {suggestions.map(({ icon: Icon, title, prompt }) => (
              <button
                key={title}
                onClick={() => !disabled && onSendMessage(prompt)}
                disabled={disabled}
                className="group w-full flex items-center gap-3 text-left px-4 py-3 hover:bg-stone-50 transition-colors disabled:opacity-50"
              >
                <span className="flex-shrink-0 flex items-center justify-center w-7 h-7 rounded-lg bg-emerald-50 text-emerald-600">
                  <Icon className="w-3.5 h-3.5" strokeWidth={2} />
                </span>
                <div className="flex-1 min-w-0">
                  <span className="text-[14px] font-medium text-stone-800 group-hover:text-stone-950 block">{title}</span>
                </div>
                <ArrowUpRight className="w-4 h-4 text-stone-300 group-hover:text-emerald-600 flex-shrink-0 transition-colors" />
              </button>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
