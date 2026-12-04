import React, { useEffect, useId, useState } from "react";
import mermaid from "mermaid";
import { Code2, Copy, Check, RotateCcw, ZoomIn, ZoomOut } from "lucide-react";

mermaid.initialize({
  startOnLoad: false,
  theme: "dark",
  securityLevel: "loose",
  flowchart: {
    htmlLabels: true,
    curve: "basis",
  },
  themeVariables: {
    primaryColor: "#1e293b",
    primaryTextColor: "#f8fafc",
    primaryBorderColor: "#6366f1",
    lineColor: "#64748b",
    secondaryColor: "#0f172a",
    tertiaryColor: "#1e1b4b",
    fontFamily: "Inter, system-ui, sans-serif",
  },
});

export function sanitizeMermaidCode(rawCode) {
  if (!rawCode || typeof rawCode !== "string") {
    return 'graph TD\n    empty["No diagram available"]';
  }
  // Normalize smart quotes/backticks inside bracketed labels and strip markdown fences if any
  let cleaned = rawCode
    .replace(/^```mermaid\s*/i, "")
    .replace(/```$/i, "")
    .trim();

  if (!cleaned.startsWith("graph") && !cleaned.startsWith("flowchart")) {
    cleaned = `graph TD\n${cleaned}`;
  }
  return cleaned;
}

export default function MermaidDiagram({
  code,
  title = "Diagram",
  heightClass = "min-h-[320px]",
}) {
  const reactId = useId().replace(/[^a-zA-Z0-9]/g, "");
  const [svg, setSvg] = useState("");
  const [error, setError] = useState(null);
  const [showRaw, setShowRaw] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [copied, setCopied] = useState(false);

  const normalizedCode = sanitizeMermaidCode(code);

  useEffect(() => {
    let cancelled = false;

    async function renderDiagram() {
      setError(null);
      try {
        const renderId = `mmd_${reactId}_${Date.now()}`;
        const result = await mermaid.render(renderId, normalizedCode);
        if (!cancelled) {
          setSvg(result.svg);
        }
      } catch (err) {
        if (!cancelled) {
          setError(err?.message || "Failed to render Mermaid diagram");
          setSvg("");
        }
      }
    }

    renderDiagram();
    return () => {
      cancelled = true;
    };
  }, [normalizedCode, reactId]);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(normalizedCode);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      // ignore clipboard errors
    }
  };

  return (
    <div className="rounded-xl border border-slate-800 bg-[#0d1526] overflow-hidden">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 py-2.5 border-b border-slate-800 bg-[#111827]/80">
        <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
          {title}
        </span>
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.15).toFixed(2))))}
            title="Zoom out"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-slate-800 transition"
          >
            <ZoomOut className="w-3.5 h-3.5" />
          </button>
          <span className="text-[11px] font-mono text-slate-400 w-10 text-center">
            {Math.round(zoom * 100)}%
          </span>
          <button
            type="button"
            onClick={() => setZoom((z) => Math.min(2.2, Number((z + 0.15).toFixed(2))))}
            title="Zoom in"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-slate-800 transition"
          >
            <ZoomIn className="w-3.5 h-3.5" />
          </button>
          <button
            type="button"
            onClick={() => setZoom(1)}
            title="Reset zoom"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-100 hover:bg-slate-800 transition"
          >
            <RotateCcw className="w-3.5 h-3.5" />
          </button>
          <div className="h-4 w-px bg-slate-800 mx-0.5" />
          <button
            type="button"
            onClick={() => setShowRaw((s) => !s)}
            className={`flex items-center gap-1 px-2 py-1 rounded-lg text-xs transition ${
              showRaw
                ? "bg-indigo-500/20 text-indigo-300 border border-indigo-500/40"
                : "text-slate-400 hover:text-slate-100 hover:bg-slate-800"
            }`}
          >
            <Code2 className="w-3.5 h-3.5" />
            <span>{showRaw ? "Diagram" : "Mermaid"}</span>
          </button>
          <button
            type="button"
            onClick={handleCopy}
            className="flex items-center gap-1 px-2 py-1 rounded-lg text-xs text-slate-400 hover:text-slate-100 hover:bg-slate-800 transition"
          >
            {copied ? (
              <>
                <Check className="w-3.5 h-3.5 text-emerald-400" />
                <span className="text-emerald-400">Copied</span>
              </>
            ) : (
              <>
                <Copy className="w-3.5 h-3.5" />
                <span>Copy</span>
              </>
            )}
          </button>
        </div>
      </div>

      {showRaw || error ? (
        <div className="p-4 space-y-2">
          {error && (
            <div className="text-xs text-amber-300 bg-amber-950/40 border border-amber-800/50 rounded-lg px-3 py-2">
              Showing raw Mermaid source (render fallback: {error})
            </div>
          )}
          <pre className="text-xs font-mono text-cyan-200 bg-[#020617] border border-slate-800 rounded-lg p-3 overflow-x-auto">
            {normalizedCode}
          </pre>
        </div>
      ) : (
        <div className={`p-4 overflow-auto flex items-center justify-center ${heightClass}`}>
          <div
            style={{
              transform: `scale(${zoom})`,
              transformOrigin: "top center",
              transition: "transform 150ms ease",
            }}
            className="w-full flex justify-center"
            dangerouslySetInnerHTML={{ __html: svg }}
          />
        </div>
      )}
    </div>
  );
}
