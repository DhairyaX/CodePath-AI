import React, { useEffect, useState } from "react";
import { FileCode, Loader2, Search } from "lucide-react";
import { api } from "../api/client";

export default function SemanticSearchTab({ repoId }) {
  const [query, setQuery] = useState("");
  const [topK, setTopK] = useState(5);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [response, setResponse] = useState(null);

  useEffect(() => {
    setResponse(null);
    setError("");
    setQuery("");
  }, [repoId]);

  const handleSearch = async (e) => {
    e.preventDefault();
    if (!query.trim() || loading || !repoId) return;
    setLoading(true);
    setError("");
    try {
      const data = await api.searchCode(repoId, query.trim(), topK);
      setResponse(data);
    } catch (err) {
      setError(err.message || "Semantic search failed");
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* Search Bar */}
      <form
        onSubmit={handleSearch}
        className="rounded-xl border border-slate-800 bg-[#111827] p-4 flex flex-wrap gap-3 items-center"
      >
        <div className="relative flex-1 min-w-[240px]">
          <Search className="w-4 h-4 text-slate-500 absolute left-3.5 top-3" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Describe functionality in natural language (e.g., How are HTML characters escaped?)..."
            className="w-full rounded-xl border border-slate-700 bg-[#0B1120] pl-10 pr-4 py-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-cyan-400 focus:outline-none"
          />
        </div>

        <select
          value={topK}
          onChange={(e) => setTopK(Number(e.target.value))}
          className="rounded-xl border border-slate-700 bg-[#0B1120] px-3 py-2.5 text-sm text-slate-200 focus:outline-none"
        >
          {[5, 10, 15].map((k) => (
            <option key={k} value={k}>
              Top {k}
            </option>
          ))}
        </select>

        <button
          type="submit"
          disabled={loading || !query.trim()}
          className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-cyan-400 hover:bg-cyan-300 disabled:opacity-40 text-slate-950 font-semibold text-sm transition"
        >
          {loading ? <Loader2 className="w-4 h-4 animate-spin" /> : <Search className="w-4 h-4" />}
          <span>Search Vector Index</span>
        </button>
      </form>

      {error && (
        <div className="rounded-xl border border-rose-800/60 bg-rose-950/40 p-4 text-sm text-rose-200">
          {error}
        </div>
      )}

      {response && response.total_results === 0 && (
        <div className="rounded-xl border border-slate-800 bg-[#111827] p-6 text-sm text-slate-400">
          {response.message || "No matching code chunks found."}
        </div>
      )}

      {response && response.results.length > 0 && (
        <div className="space-y-4">
          <div className="text-xs text-slate-400">
            Showing <strong className="text-slate-200">{response.total_results}</strong> ranked
            chunk(s) from MongoDB Atlas Vector Search for{" "}
            <span className="font-mono text-cyan-300">"{response.query}"</span>
          </div>

          {response.results.map((item) => {
            const pct = Math.min(100, Math.max(0, Math.round(item.similarity_score * 100)));
            return (
              <div
                key={item.chunk_id}
                className="rounded-xl border border-slate-800 bg-[#111827] overflow-hidden"
              >
                <div className="px-4 py-3 border-b border-slate-800 bg-[#0d1526] flex flex-wrap items-center justify-between gap-3">
                  <div className="flex items-center gap-2.5 min-w-0">
                    <FileCode className="w-4 h-4 text-cyan-400 shrink-0" />
                    <span className="text-xs font-mono text-cyan-300 truncate">
                      {item.file_path}:{item.start_line}-{item.end_line}
                    </span>
                    <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-indigo-500/20 text-indigo-300">
                      {item.chunk_type}
                    </span>
                    <span className="text-xs font-semibold text-slate-100">
                      {item.qualified_name}
                    </span>
                  </div>

                  <div className="flex items-center gap-2.5 shrink-0">
                    <div className="w-24 h-2 rounded-full bg-slate-800 overflow-hidden">
                      <div
                        className="h-full bg-gradient-to-r from-indigo-500 to-cyan-400"
                        style={{ width: `${pct}%` }}
                      />
                    </div>
                    <span className="text-xs font-mono text-emerald-300">
                      {item.similarity_score.toFixed(4)}
                    </span>
                  </div>
                </div>

                <div className="p-4 space-y-2.5">
                  {item.docstring && (
                    <p className="text-xs text-slate-300">{item.docstring}</p>
                  )}
                  <pre className="text-xs font-mono text-slate-200 bg-[#020617] border border-slate-800 rounded-lg p-3.5 overflow-x-auto max-h-72">
                    {item.code}
                  </pre>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
