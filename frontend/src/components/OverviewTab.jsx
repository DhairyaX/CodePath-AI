import React, { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertTriangle,
  Boxes,
  Check,
  Copy,
  FileCode2,
  GitFork,
  Loader2,
  Network,
  RefreshCw,
  Sparkles,
  Workflow,
} from "lucide-react";
import { api } from "../api/client";
import MermaidDiagram from "./MermaidDiagram";

function MetricCard({ icon: Icon, label, value, accent = "text-indigo-400" }) {
  return (
    <div className="rounded-xl border border-slate-800 bg-[#111827] p-4 flex items-center gap-3.5">
      <div className="w-10 h-10 rounded-xl bg-slate-800/80 border border-slate-700/60 flex items-center justify-center shrink-0">
        <Icon className={`w-5 h-5 ${accent}`} />
      </div>
      <div>
        <div className="text-xl font-bold text-slate-50 leading-tight">{value ?? "—"}</div>
        <div className="text-xs text-slate-400 mt-0.5">{label}</div>
      </div>
    </div>
  );
}

export default function OverviewTab({ repoId, inventory, analysis, graphStats, cycles }) {
  const [onboarding, setOnboarding] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);

  const loadOnboarding = async (refresh = false) => {
    if (!repoId) return;
    setLoading(true);
    setError("");
    try {
      const data = await api.getOnboarding(repoId, refresh);
      setOnboarding(data);
    } catch (err) {
      setError(err.message || "Failed to generate onboarding guide");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    setOnboarding(null);
    setError("");
    if (repoId && analysis && graphStats) {
      loadOnboarding(false);
    }
  }, [repoId, Boolean(analysis), Boolean(graphStats)]);

  const handleCopyGuide = async () => {
    if (!onboarding?.guide_markdown) return;
    try {
      await navigator.clipboard.writeText(onboarding.guide_markdown);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore
    }
  };

  const fnAndMethodCount =
    analysis?.statistics != null
      ? analysis.statistics.total_functions + analysis.statistics.total_methods
      : null;

  return (
    <div className="space-y-6">
      {/* Top KPI Metric Strip */}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3.5">
        <MetricCard
          icon={FileCode2}
          label="Python Files"
          value={inventory?.statistics?.python_files}
          accent="text-cyan-400"
        />
        <MetricCard
          icon={Boxes}
          label="Classes"
          value={analysis?.statistics?.total_classes}
          accent="text-indigo-400"
        />
        <MetricCard
          icon={Workflow}
          label="Functions & Methods"
          value={fnAndMethodCount}
          accent="text-violet-400"
        />
        <MetricCard
          icon={Network}
          label="Graph Nodes"
          value={graphStats?.statistics?.total_nodes}
          accent="text-emerald-400"
        />
        <MetricCard
          icon={GitFork}
          label="Resolved Call Edges"
          value={graphStats?.statistics?.call_edges}
          accent="text-sky-400"
        />
        <MetricCard
          icon={AlertTriangle}
          label="Circular Dependencies"
          value={cycles?.cycle_count}
          accent={cycles?.has_cycles ? "text-amber-400" : "text-emerald-400"}
        />
      </div>

      {/* Missing Prerequisites Notice */}
      {(!analysis || !graphStats) && (
        <div className="rounded-xl border border-amber-800/50 bg-amber-950/30 p-4 text-sm text-amber-200">
          AST analysis or dependency graph has not been run for this repository yet. Use{" "}
          <strong>Ingest GitHub Repository</strong> or run Phases 2 &amp; 3 to unlock the
          Architecture Diagram and AI Onboarding Guide.
        </div>
      )}

      {/* Architecture Mermaid + Core Hub Modules */}
      {onboarding && (
        <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
          <div className="xl:col-span-2">
            <MermaidDiagram
              code={onboarding.mermaid_diagram}
              title="System Architecture Diagram (Module Imports)"
              heightClass="min-h-[360px] max-h-[520px]"
            />
          </div>

          <div className="rounded-xl border border-slate-800 bg-[#111827] overflow-hidden flex flex-col">
            <div className="px-4 py-3 border-b border-slate-800 flex items-center justify-between">
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                Core Hub Modules
              </span>
              <span className="text-[11px] font-mono text-slate-500">
                in / out imports
              </span>
            </div>
            <div className="divide-y divide-slate-800/80 overflow-y-auto max-h-[470px]">
              {onboarding.key_modules.length === 0 ? (
                <div className="p-4 text-xs text-slate-400">No internal module hubs detected.</div>
              ) : (
                onboarding.key_modules.map((mod) => (
                  <div key={mod.file_path} className="p-3.5 hover:bg-slate-800/40 transition">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-mono text-cyan-300 truncate">
                        {mod.file_path}
                      </span>
                      <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-slate-800 text-slate-300 shrink-0">
                        {mod.incoming_imports} in / {mod.outgoing_imports} out
                      </span>
                    </div>
                    {mod.docstring && (
                      <p className="text-xs text-slate-400 mt-1 line-clamp-2">
                        {mod.docstring}
                      </p>
                    )}
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}

      {/* AI Developer Onboarding Guide */}
      <div className="rounded-xl border border-slate-800 bg-[#111827] overflow-hidden">
        <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3.5 border-b border-slate-800 bg-[#0d1526]">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-indigo-400" />
            <h2 className="text-sm font-semibold text-slate-100">
              AI Developer Onboarding Guide
            </h2>
          </div>

          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleCopyGuide}
              disabled={!onboarding?.guide_markdown}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-700 text-xs text-slate-300 hover:bg-slate-800 disabled:opacity-40 transition"
            >
              {copied ? (
                <>
                  <Check className="w-3.5 h-3.5 text-emerald-400" />
                  <span className="text-emerald-400">Copied</span>
                </>
              ) : (
                <>
                  <Copy className="w-3.5 h-3.5" />
                  <span>Copy Guide</span>
                </>
              )}
            </button>

            <button
              type="button"
              onClick={() => loadOnboarding(true)}
              disabled={loading || !analysis || !graphStats}
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-indigo-500/20 border border-indigo-500/40 text-xs font-medium text-indigo-300 hover:bg-indigo-500/30 disabled:opacity-40 transition"
            >
              {loading ? (
                <Loader2 className="w-3.5 h-3.5 animate-spin" />
              ) : (
                <RefreshCw className="w-3.5 h-3.5" />
              )}
              <span>{onboarding ? "Regenerate" : "Generate Guide"}</span>
            </button>
          </div>
        </div>

        <div className="p-6">
          {loading && !onboarding && (
            <div className="flex items-center gap-3 text-sm text-slate-400 py-8 justify-center">
              <Loader2 className="w-5 h-5 animate-spin text-indigo-400" />
              <span>Synthesizing AST &amp; Graph-grounded onboarding guide with Gemini 2.5 Flash...</span>
            </div>
          )}

          {error && (
            <div className="rounded-xl border border-rose-800/60 bg-rose-950/40 p-4 text-sm text-rose-200">
              {error}
            </div>
          )}

          {onboarding && (
            <div className="markdown-body text-sm">
              <ReactMarkdown remarkPlugins={[remarkGfm]}>
                {onboarding.guide_markdown}
              </ReactMarkdown>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
