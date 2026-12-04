import React, { useEffect, useMemo, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Loader2,
  Play,
  Search,
} from "lucide-react";
import { api } from "../api/client";
import MermaidDiagram from "./MermaidDiagram";

function sanitizeLabel(text) {
  return String(text || "")
    .replace(/"/g, "'")
    .replace(/`/g, "'")
    .replace(/</g, "(")
    .replace(/>/g, ")")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 44);
}

function buildViewMermaid(graphData, mode, filterText) {
  if (!graphData) return 'graph TD\n    empty["No graph loaded"]';

  if (mode === "cycles") {
    return 'graph TD\n    info["Select a module cycle below or switch graph mode"]';
  }

  const edgeTypeMap = {
    imports: "imports",
    calls: "calls",
    inherits: "inherits",
  };
  const targetType = edgeTypeMap[mode] || "imports";
  const nodesById = new Map((graphData.nodes || []).map((n) => [n.id, n]));
  const query = filterText.trim().toLowerCase();

  let edges = (graphData.edges || []).filter((e) => e.edge_type === targetType);
  if (query) {
    edges = edges.filter(
      (e) =>
        e.source.toLowerCase().includes(query) ||
        e.target.toLowerCase().includes(query)
    );
  }
  edges = edges.slice(0, 32);

  if (edges.length === 0) {
    return `graph TD\n    empty["No ${targetType} edges match the current filter"]`;
  }

  const usedIds = [];
  const seen = new Set();
  for (const e of edges) {
    if (!seen.has(e.source)) {
      seen.add(e.source);
      usedIds.push(e.source);
    }
    if (!seen.has(e.target)) {
      seen.add(e.target);
      usedIds.push(e.target);
    }
  }

  const idMap = new Map(usedIds.map((id, idx) => [id, `g${idx}`]));
  const lines = ["graph TD"];
  for (const id of usedIds) {
    const node = nodesById.get(id);
    const shortFile = node?.file_path?.split("/").pop() || "";
    const label = node
      ? node.node_type === "module"
        ? node.file_path
        : `${node.name} (${shortFile})`
      : id;
    lines.push(`    ${idMap.get(id)}["${sanitizeLabel(label)}"]`);
  }

  for (const e of edges) {
    lines.push(
      `    ${idMap.get(e.source)} -->|"${targetType}"| ${idMap.get(e.target)}`
    );
  }
  return lines.join("\n");
}

export default function GraphExplorerTab({ repoId, graphData, cycles }) {
  const [mode, setMode] = useState("imports");
  const [nodeFilter, setNodeFilter] = useState("");
  const [selectedNodeId, setSelectedNodeId] = useState("");
  const [nodeDetails, setNodeDetails] = useState(null);
  const [loadingNode, setLoadingNode] = useState(false);

  // Path tracer state
  const [sourceNode, setSourceNode] = useState("");
  const [targetNode, setTargetNode] = useState("");
  const [pathResult, setPathResult] = useState(null);
  const [tracing, setTracing] = useState(false);
  const [traceError, setTraceError] = useState("");

  const callableNodes = useMemo(() => {
    if (!graphData?.nodes) return [];
    return graphData.nodes.filter(
      (n) => n.node_type === "function" || n.node_type === "method"
    );
  }, [graphData]);

  const filteredNodes = useMemo(() => {
    if (!graphData?.nodes) return [];
    const q = nodeFilter.trim().toLowerCase();
    return graphData.nodes
      .filter((n) => {
        if (!q) return true;
        return (
          n.id.toLowerCase().includes(q) ||
          n.name.toLowerCase().includes(q) ||
          n.file_path.toLowerCase().includes(q)
        );
      })
      .slice(0, 80);
  }, [graphData, nodeFilter]);

  useEffect(() => {
    setSelectedNodeId("");
    setNodeDetails(null);
    setPathResult(null);
    setTraceError("");
    if (callableNodes.length >= 2) {
      setSourceNode(callableNodes[0].id);
      setTargetNode(callableNodes[1].id);
    } else if (callableNodes.length === 1) {
      setSourceNode(callableNodes[0].id);
      setTargetNode(callableNodes[0].id);
    }
  }, [repoId, callableNodes.length]);

  useEffect(() => {
    if (!repoId || !selectedNodeId) return;
    let cancelled = false;
    setLoadingNode(true);
    api
      .getGraphNode(repoId, selectedNodeId)
      .then((res) => {
        if (!cancelled) setNodeDetails(res);
      })
      .catch(() => {
        if (!cancelled) setNodeDetails(null);
      })
      .finally(() => {
        if (!cancelled) setLoadingNode(false);
      });
    return () => {
      cancelled = true;
    };
  }, [repoId, selectedNodeId]);

  const mermaidCode = useMemo(
    () => buildViewMermaid(graphData, mode, nodeFilter),
    [graphData, mode, nodeFilter]
  );

  const handleTracePath = async (e) => {
    e.preventDefault();
    if (!sourceNode || !targetNode || tracing) return;
    setTracing(true);
    setTraceError("");
    try {
      const res = await api.explainPath(repoId, sourceNode, targetNode);
      setPathResult(res);
    } catch (err) {
      setTraceError(err.message || "Failed to trace execution path");
    } finally {
      setTracing(false);
    }
  };

  if (!graphData) {
    return (
      <div className="rounded-xl border border-slate-800 bg-[#111827] p-6 text-sm text-slate-400">
        No dependency graph generated yet for this repository.
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Mode Selector Pills & Filter */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {[
            { id: "imports", label: `Module Imports (${graphData.statistics.import_edges})` },
            { id: "calls", label: `Function Call Graph (${graphData.statistics.call_edges})` },
            { id: "inherits", label: `Class Inheritance (${graphData.statistics.inheritance_edges})` },
            {
              id: "cycles",
              label: `Circular Dependencies (${cycles?.cycle_count ?? 0})`,
            },
          ].map((pill) => (
            <button
              key={pill.id}
              type="button"
              onClick={() => setMode(pill.id)}
              className={`px-3.5 py-2 rounded-xl text-xs font-medium border transition ${
                mode === pill.id
                  ? "bg-indigo-500/20 text-indigo-300 border-indigo-500/50"
                  : "bg-[#111827] text-slate-400 border-slate-800 hover:text-slate-200 hover:border-slate-700"
              }`}
            >
              {pill.label}
            </button>
          ))}
        </div>

        <div className="relative w-full sm:w-72">
          <Search className="w-4 h-4 text-slate-500 absolute left-3 top-2.5" />
          <input
            type="text"
            value={nodeFilter}
            onChange={(e) => setNodeFilter(e.target.value)}
            placeholder="Filter nodes or paths..."
            className="w-full rounded-xl border border-slate-800 bg-[#111827] pl-9 pr-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />
        </div>
      </div>

      {/* Main Graph / Cycles Panel + Node Inspector */}
      <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
        <div className="xl:col-span-2 space-y-4">
          {mode === "cycles" ? (
            <div className="rounded-xl border border-slate-800 bg-[#111827] p-5 space-y-4">
              <div className="flex items-center gap-2.5">
                {cycles?.has_cycles ? (
                  <>
                    <AlertTriangle className="w-5 h-5 text-amber-400" />
                    <div>
                      <h3 className="text-sm font-semibold text-amber-200">
                        {cycles.cycle_count} Circular Import Cycle(s) Detected
                      </h3>
                      <p className="text-xs text-slate-400">
                        Directed cycles in the module import graph.
                      </p>
                    </div>
                  </>
                ) : (
                  <>
                    <CheckCircle2 className="w-5 h-5 text-emerald-400" />
                    <div>
                      <h3 className="text-sm font-semibold text-emerald-300">
                        Module Dependency Graph is Acyclic (DAG)
                      </h3>
                      <p className="text-xs text-slate-400">
                        No circular module imports were detected.
                      </p>
                    </div>
                  </>
                )}
              </div>

              {cycles?.cycles?.length > 0 && (
                <div className="space-y-2 max-h-[380px] overflow-y-auto pr-1">
                  {cycles.cycles.slice(0, 40).map((cycle, idx) => (
                    <div
                      key={idx}
                      className="rounded-lg border border-slate-800 bg-[#0B1120] px-3.5 py-2.5 text-xs font-mono text-amber-200 flex flex-wrap items-center gap-1.5"
                    >
                      <span className="text-slate-500 mr-1">#{idx + 1}</span>
                      {cycle.modules.map((m, mIdx) => (
                        <React.Fragment key={m}>
                          <button
                            type="button"
                            onClick={() => setSelectedNodeId(m)}
                            className="hover:text-cyan-300 underline decoration-slate-700"
                          >
                            {m.replace("module:", "")}
                          </button>
                          <ArrowRight className="w-3 h-3 text-slate-600" />
                        </React.Fragment>
                      ))}
                      <span className="text-amber-400">
                        {cycle.modules[0].replace("module:", "")}
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          ) : (
            <MermaidDiagram
              code={mermaidCode}
              title={`Graph View: ${mode.toUpperCase()} (up to 32 filtered edges)`}
              heightClass="min-h-[380px] max-h-[540px]"
            />
          )}
        </div>

        {/* Node Selector + Node Inspector Drawer */}
        <div className="rounded-xl border border-slate-800 bg-[#111827] flex flex-col overflow-hidden max-h-[540px]">
          <div className="px-4 py-3 border-b border-slate-800 bg-[#0d1526]">
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Node Inspector
            </h3>
          </div>

          <div className="p-3 border-b border-slate-800">
            <select
              value={selectedNodeId}
              onChange={(e) => setSelectedNodeId(e.target.value)}
              className="w-full rounded-lg border border-slate-700 bg-[#0B1120] px-2.5 py-2 text-xs font-mono text-slate-200 focus:border-indigo-500 focus:outline-none"
            >
              <option value="">Select a node ({filteredNodes.length} shown)...</option>
              {filteredNodes.map((n) => (
                <option key={n.id} value={n.id}>
                  [{n.node_type}] {n.qualified_name} ({n.file_path})
                </option>
              ))}
            </select>
          </div>

          <div className="p-4 overflow-y-auto flex-1 space-y-4 text-xs">
            {loadingNode && (
              <div className="flex items-center gap-2 text-slate-400">
                <Loader2 className="w-4 h-4 animate-spin text-indigo-400" />
                <span>Loading node relationships...</span>
              </div>
            )}

            {!loadingNode && !nodeDetails && (
              <p className="text-slate-400">
                Select any module, class, function, or method above to inspect its docstring,
                incoming callers/importers, and outgoing dependencies.
              </p>
            )}

            {!loadingNode && nodeDetails && (
              <>
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <span className="px-2 py-0.5 rounded bg-indigo-500/20 text-indigo-300 font-mono text-[11px]">
                      {nodeDetails.node.node_type}
                    </span>
                    <span className="font-semibold text-slate-100 text-sm">
                      {nodeDetails.node.name}
                    </span>
                  </div>
                  <div className="font-mono text-[11px] text-cyan-300 break-all">
                    {nodeDetails.node.file_path}
                    {nodeDetails.node.start_line
                      ? `:${nodeDetails.node.start_line}-${nodeDetails.node.end_line}`
                      : ""}
                  </div>
                  {nodeDetails.node.docstring && (
                    <p className="text-slate-300 bg-[#0B1120] border border-slate-800 rounded-lg p-2.5 mt-2">
                      {nodeDetails.node.docstring}
                    </p>
                  )}
                </div>

                <div>
                  <div className="font-semibold text-slate-300 mb-1.5">
                    Incoming ({nodeDetails.incoming_edges.length})
                  </div>
                  <div className="space-y-1 max-h-32 overflow-y-auto">
                    {nodeDetails.incoming_edges.length === 0 ? (
                      <div className="text-slate-500">None</div>
                    ) : (
                      nodeDetails.incoming_edges.map((e, i) => (
                        <button
                          key={i}
                          type="button"
                          onClick={() => setSelectedNodeId(e.source)}
                          className="w-full text-left font-mono text-[11px] px-2 py-1 rounded bg-[#0B1120] hover:bg-slate-800 text-slate-300 flex items-center justify-between gap-2"
                        >
                          <span className="truncate">{e.source}</span>
                          <span className="text-indigo-400 shrink-0">{e.edge_type}</span>
                        </button>
                      ))
                    )}
                  </div>
                </div>

                <div>
                  <div className="font-semibold text-slate-300 mb-1.5">
                    Outgoing ({nodeDetails.outgoing_edges.length})
                  </div>
                  <div className="space-y-1 max-h-32 overflow-y-auto">
                    {nodeDetails.outgoing_edges.length === 0 ? (
                      <div className="text-slate-500">None</div>
                    ) : (
                      nodeDetails.outgoing_edges.map((e, i) => (
                        <button
                          key={i}
                          type="button"
                          onClick={() => setSelectedNodeId(e.target)}
                          className="w-full text-left font-mono text-[11px] px-2 py-1 rounded bg-[#0B1120] hover:bg-slate-800 text-slate-300 flex items-center justify-between gap-2"
                        >
                          <span className="truncate">{e.target}</span>
                          <span className="text-cyan-400 shrink-0">{e.edge_type}</span>
                        </button>
                      ))
                    )}
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      </div>

      {/* Execution Path Tracer Panel */}
      <div className="rounded-xl border border-slate-800 bg-[#111827] overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-800 bg-[#0d1526]">
          <h3 className="text-sm font-semibold text-slate-100">
            Execution Path Tracer (NetworkX Shortest Call Path + Gemini Trace)
          </h3>
          <p className="text-xs text-slate-400">
            Select two callable nodes to compute the shortest structural call path and trace control flow.
          </p>
        </div>

        <div className="p-5 space-y-5">
          <form onSubmit={handleTracePath} className="grid grid-cols-1 md:grid-cols-5 gap-3 items-end">
            <div className="md:col-span-2">
              <label className="block text-xs text-slate-400 mb-1">Source Function / Method</label>
              <select
                value={sourceNode}
                onChange={(e) => setSourceNode(e.target.value)}
                className="w-full rounded-xl border border-slate-700 bg-[#0B1120] px-3 py-2 text-xs font-mono text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                {callableNodes.map((n) => (
                  <option key={n.id} value={n.id}>
                    {n.qualified_name} ({n.file_path})
                  </option>
                ))}
              </select>
            </div>

            <div className="md:col-span-2">
              <label className="block text-xs text-slate-400 mb-1">Target Function / Method</label>
              <select
                value={targetNode}
                onChange={(e) => setTargetNode(e.target.value)}
                className="w-full rounded-xl border border-slate-700 bg-[#0B1120] px-3 py-2 text-xs font-mono text-slate-100 focus:border-indigo-500 focus:outline-none"
              >
                {callableNodes.map((n) => (
                  <option key={n.id} value={n.id}>
                    {n.qualified_name} ({n.file_path})
                  </option>
                ))}
              </select>
            </div>

            <button
              type="submit"
              disabled={tracing || !sourceNode || !targetNode}
              className="inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl bg-cyan-400 hover:bg-cyan-300 disabled:opacity-40 text-slate-950 font-semibold text-sm transition"
            >
              {tracing ? (
                <Loader2 className="w-4 h-4 animate-spin" />
              ) : (
                <Play className="w-4 h-4 fill-current" />
              )}
              <span>Trace Execution Path</span>
            </button>
          </form>

          {traceError && (
            <div className="rounded-xl border border-rose-800/60 bg-rose-950/40 p-3 text-xs text-rose-200">
              {traceError}
            </div>
          )}

          {pathResult && (
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-5">
              <MermaidDiagram
                code={pathResult.mermaid_diagram}
                title={
                  pathResult.path_exists
                    ? `Call Path (${pathResult.length} hops)`
                    : "No Structural Call Path"
                }
                heightClass="min-h-[260px]"
              />

              <div className="rounded-xl border border-slate-800 bg-[#0B1120] p-4 space-y-3 overflow-y-auto max-h-[420px]">
                <div className="markdown-body text-xs sm:text-sm">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>
                    {pathResult.explanation}
                  </ReactMarkdown>
                </div>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
