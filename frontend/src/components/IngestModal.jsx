import React, { useState } from "react";
import {
  CheckCircle2,
  Circle,
  Loader2,
  X,
  XCircle,
  Rocket,
  AlertTriangle,
} from "lucide-react";
import { api } from "../api/client";

const INITIAL_STEPS = [
  { key: "ingest", label: "1. GitHub Fetch", detail: "Download & inventory Python files", status: "pending" },
  { key: "ast", label: "2. AST Parse", detail: "Extract modules, classes, functions & calls", status: "pending" },
  { key: "graph", label: "3. NetworkX Graph", detail: "Build imports, call & inheritance graphs", status: "pending" },
  { key: "index", label: "4. Vector Index", detail: "Embed chunks & upsert to MongoDB Atlas", status: "pending" },
];

const EXAMPLE_REPOS = [
  "https://github.com/pallets/markupsafe",
  "https://github.com/psf/requests",
  "https://github.com/pallets/itsdangerous",
];

export default function IngestModal({ isOpen, onClose, onCompleted }) {
  const [url, setUrl] = useState("https://github.com/pallets/markupsafe");
  const [steps, setSteps] = useState(INITIAL_STEPS);
  const [running, setRunning] = useState(false);
  const [errorMsg, setErrorMsg] = useState("");
  const [warningMsg, setWarningMsg] = useState("");
  const [completedRepoId, setCompletedRepoId] = useState(null);

  if (!isOpen) return null;

  const updateStep = (key, status, detailOverride) => {
    setSteps((prev) =>
      prev.map((s) =>
        s.key === key
          ? { ...s, status, detail: detailOverride || s.detail }
          : s
      )
    );
  };

  const handleRunPipeline = async (e) => {
    e.preventDefault();
    if (!url.trim() || running) return;

    setRunning(true);
    setErrorMsg("");
    setWarningMsg("");
    setCompletedRepoId(null);
    setSteps(INITIAL_STEPS);

    let repoId = null;
    try {
      // Phase 1
      updateStep("ingest", "running");
      const p1 = await api.ingestRepository(url.trim());
      repoId = p1.repository.id;
      updateStep(
        "ingest",
        "done",
        `Ingested ${p1.statistics.python_files} Python files (${repoId})`
      );

      // Phase 2
      updateStep("ast", "running");
      const p2 = await api.analyzeCode(repoId);
      updateStep(
        "ast",
        "done",
        `Analyzed ${p2.analysis.analyzed_files} modules (${p2.statistics.total_classes} classes, ${p2.statistics.total_functions} functions)`
      );

      // Phase 3
      updateStep("graph", "running");
      const p3 = await api.analyzeGraph(repoId);
      updateStep(
        "graph",
        "done",
        `Constructed ${p3.node_count} nodes and ${p3.edge_count} edges`
      );

      // Phase 4
      updateStep("index", "running");
      try {
        const p4 = await api.indexCode(repoId);
        updateStep(
          "index",
          "done",
          `Indexed ${p4.total_chunks_generated} chunks (${p4.chunks_embedded} embedded)`
        );
      } catch (indexErr) {
        updateStep("index", "error", indexErr.message);
        setWarningMsg(
          `Phases 1–3 succeeded (${repoId}), but Phase 4 indexing stopped: ${indexErr.message}. You can still explore AST & Graph tabs or retry indexing later.`
        );
      }

      setCompletedRepoId(repoId);
      await onCompleted(repoId);
    } catch (err) {
      setSteps((prev) =>
        prev.map((s) => (s.status === "running" ? { ...s, status: "error", detail: err.message } : s))
      );
      setErrorMsg(err.message || "Pipeline failed");
      if (repoId) {
        await onCompleted(repoId);
      }
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 backdrop-blur-sm p-4">
      <div className="w-full max-w-xl rounded-2xl border border-slate-800 bg-[#111827] shadow-2xl overflow-hidden">
        <div className="flex items-center justify-between px-6 py-4 border-b border-slate-800">
          <div>
            <h2 className="text-base font-semibold text-slate-50">
              1-Click Full Repository Pipeline
            </h2>
            <p className="text-xs text-slate-400">
              Runs GitHub Fetch → AST Parse → NetworkX Graph → Vector Indexing
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            disabled={running}
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-slate-800 disabled:opacity-40"
          >
            <X className="w-4 h-4" />
          </button>
        </div>

        <form onSubmit={handleRunPipeline} className="p-6 space-y-5">
          <div>
            <label className="block text-xs font-medium text-slate-300 mb-1.5">
              Public GitHub Repository URL
            </label>
            <input
              type="url"
              required
              value={url}
              onChange={(e) => setUrl(e.target.value)}
              disabled={running}
              placeholder="https://github.com/owner/repository"
              className="w-full rounded-xl border border-slate-700 bg-[#0B1120] px-3.5 py-2.5 text-sm font-mono text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
            <div className="flex flex-wrap items-center gap-1.5 mt-2">
              <span className="text-[11px] text-slate-500">Quick fill:</span>
              {EXAMPLE_REPOS.map((ex) => (
                <button
                  key={ex}
                  type="button"
                  disabled={running}
                  onClick={() => setUrl(ex)}
                  className="text-[11px] font-mono px-2 py-0.5 rounded-md bg-slate-800/80 text-cyan-300 hover:bg-slate-800 border border-slate-700/70 transition"
                >
                  {ex.replace("https://github.com/", "")}
                </button>
              ))}
            </div>
          </div>

          {/* 4-Step Progress Stepper */}
          <div className="space-y-2.5 bg-[#0B1120] border border-slate-800 rounded-xl p-4">
            {steps.map((step) => (
              <div key={step.key} className="flex items-start gap-3">
                <div className="mt-0.5 shrink-0">
                  {step.status === "done" && (
                    <CheckCircle2 className="w-4 h-4 text-emerald-400" />
                  )}
                  {step.status === "running" && (
                    <Loader2 className="w-4 h-4 text-indigo-400 animate-spin" />
                  )}
                  {step.status === "error" && (
                    <XCircle className="w-4 h-4 text-rose-400" />
                  )}
                  {step.status === "pending" && (
                    <Circle className="w-4 h-4 text-slate-600" />
                  )}
                </div>
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium text-slate-200">{step.label}</div>
                  <div className="text-xs text-slate-400 break-words">{step.detail}</div>
                </div>
              </div>
            ))}
          </div>

          {errorMsg && (
            <div className="rounded-xl border border-rose-800/60 bg-rose-950/40 px-3.5 py-2.5 text-xs text-rose-200">
              {errorMsg}
            </div>
          )}

          {warningMsg && (
            <div className="flex items-start gap-2 rounded-xl border border-amber-800/60 bg-amber-950/40 px-3.5 py-2.5 text-xs text-amber-200">
              <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-400" />
              <span>{warningMsg}</span>
            </div>
          )}

          <div className="flex items-center justify-end gap-2.5 pt-1">
            {completedRepoId && !running && (
              <button
                type="button"
                onClick={onClose}
                className="px-4 py-2 rounded-xl bg-emerald-500 hover:bg-emerald-400 text-slate-950 font-semibold text-sm transition"
              >
                Explore Repository
              </button>
            )}
            <button
              type="submit"
              disabled={running}
              className="inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-indigo-500 hover:bg-indigo-400 disabled:opacity-50 text-slate-950 font-semibold text-sm transition"
            >
              {running ? (
                <>
                  <Loader2 className="w-4 h-4 animate-spin" />
                  <span>Running Pipeline...</span>
                </>
              ) : (
                <>
                  <Rocket className="w-4 h-4" />
                  <span>Run Full Analysis</span>
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
