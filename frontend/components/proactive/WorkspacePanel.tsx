'use client';

import React, { useEffect, useState } from 'react';
import { LayoutGrid, ListChecks, Brain } from 'lucide-react';
import type { WorkspaceTab } from '@/contexts/NavigationContext';
import WidgetsPanel from '@/components/widgets/WidgetsPanel';
import TasksPanel from '@/components/tasks/TasksPanel';
import MemoryStorePanel from '@/components/memory/MemoryStorePanel';

const TABS: { key: WorkspaceTab; label: string; icon: React.ElementType; desc: string }[] = [
  { key: 'boards', label: 'Boards', icon: LayoutGrid, desc: 'Live dashboards Finch built for you' },
  { key: 'tasks', label: 'Tasks', icon: ListChecks, desc: 'Ongoing research work' },
  { key: 'memory', label: 'Memory', icon: Brain, desc: 'Your theses, notes, and context Finch remembers' },
];

export default function WorkspacePanel({
  initialTab = 'boards',
  widgetId,
}: {
  initialTab?: WorkspaceTab;
  widgetId?: string;
}) {
  const [tab, setTab] = useState<WorkspaceTab>(initialTab);
  useEffect(() => { setTab(initialTab); }, [initialTab]);

  const current = TABS.find(t => t.key === tab) || TABS[0];

  return (
    <div className="h-full flex flex-col bg-[#fafaf9] overflow-hidden">
      <div className="shrink-0 bg-white border-b border-stone-200/80 px-5 sm:px-6 pt-5">
        <div className="max-w-5xl mx-auto">
          <div className="mb-4">
            <h1 className="text-[22px] font-bold text-stone-900 tracking-tight">Workspace</h1>
            <p className="text-[13px] text-stone-500 mt-0.5">{current.desc}</p>
          </div>
          <nav className="flex gap-1 -mb-px overflow-x-auto [scrollbar-width:none] [&::-webkit-scrollbar]:hidden">
            {TABS.map(({ key, label, icon: Icon }) => {
              const active = tab === key;
              return (
                <button
                  key={key}
                  data-testid={`workspace-tab-${key}`}
                  onClick={() => setTab(key)}
                  className={`flex items-center gap-1.5 whitespace-nowrap px-3.5 py-2.5 text-[13.5px] font-semibold border-b-2 transition-colors ${
                    active
                      ? 'border-stone-900 text-stone-900'
                      : 'border-transparent text-stone-500 hover:text-stone-800'
                  }`}
                >
                  <Icon className={`w-3.5 h-3.5 ${active ? 'text-emerald-600' : 'text-stone-400'}`} />
                  <span>{label}</span>
                </button>
              );
            })}
          </nav>
        </div>
      </div>

      <div className="flex-1 min-h-0 overflow-hidden">
        {tab === 'boards' && <WidgetsPanel widgetId={widgetId} />}
        {tab === 'tasks' && <TasksPanel />}
        {tab === 'memory' && <MemoryStorePanel />}
      </div>
    </div>
  );
}
