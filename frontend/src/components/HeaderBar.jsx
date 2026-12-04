import React from "react";
import { GitBranch, Plus, RefreshCw, Database } from "lucide-react";

export default function HeaderBar({
  repositories,
  selectedRepoId,
  onSelectRepo,
  onOpenIngest,
  onRefreshRepos,
  loadingRepos,
}) {
  const selected = repositories.find((r) => r.repository_id === selectedRepoId);

  return (
    <header className="sticky top-0 z-30 border-b border-slate-800/90 bg-[#0B1120]/95 backdrop-blur-md">
      <div className="max-w-[1440px] mx-auto px-4 sm:px-6 py-3.5 flex flex-wrap items-center justify-between gap-4">
        {/* Brand */}
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 rounded-xl bg-gradient-to-br from-indigo-500 to-cyan-400 flex items-center justify-center shadow-lg shadow-indigo-500/20">
            <GitBranch className="w-5 h-5 text-slate-950 stroke-[2.4]" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-lg font-bold tracking-tight text-slate-50">
                CodePath AI
              </h1>
              <span className="px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider rounded-full bg-indigo-500/15 text-indigo-300 border border-indigo-500/30">
                AST + Graph + RAG
              </span>
            </div>
            <p className="text-xs text-slate-400">
              Dependency-Aware Codebase Understanding &amp; Developer Onboarding
            </p>
          </div>
        </div>

        {/* Repository Switcher & Action */}
        <div className="flex flex-wrap items-center gap-2.5">
          <div className="flex items-center gap-2 bg-[#111827] border border-slate-800 rounded-xl px-3 py-1.5">
            <Database className="w-4 h-4 text-cyan-400 shrink-0" />
            <select
              aria-label="Select Repository"
              value={selectedRepoId || ""}
              onChange={(e) => onSelectRepo(e.target.value)}
              className="bg-transparent text-sm text-slate-100 focus:outline-none min-w-[230px] max-w-[340px] cursor-pointer"
            >
              {repositories.length === 0 && (
                <option value="" className="bg-[#111827]">
                  No repositories ingested yet
                </option>
              )}
              {repositories.map((repo) => (
                <option
                  key={repo.repository_id}
                  value={repo.repository_id}
                  className="bg-[#111827] text-slate-100"
                >
                  {repo.owner}/{repo.repo_name} ({repo.total_python_files} .py)
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={onRefreshRepos}
              disabled={loadingRepos}
              title="Refresh repositories"
              className="p-1 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-slate-800 transition"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loadingRepos ? "animate-spin" : ""}`} />
            </button>
          </div>

          {selected && (
            <a
              href={selected.github_url}
              target="_blank"
              rel="noreferrer"
              className="hidden md:inline-flex items-center gap-1.5 px-3 py-2 rounded-xl border border-slate-800 bg-[#111827] text-xs font-mono text-slate-300 hover:border-slate-700 hover:text-cyan-300 transition"
            >
              {selected.owner}/{selected.repo_name}
            </a>
          )}

          <button
            type="button"
            onClick={onOpenIngest}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-indigo-500 hover:bg-indigo-400 text-slate-950 font-semibold text-sm shadow-lg shadow-indigo-500/20 transition"
          >
            <Plus className="w-4 h-4 stroke-[2.5]" />
            <span>Ingest GitHub Repository</span>
          </button>
        </div>
      </div>
    </header>
  );
}
