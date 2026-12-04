import React, { useEffect, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Bot, FileCode, Loader2, Send, Sparkles, User } from "lucide-react";
import { api } from "../api/client";
import MermaidDiagram from "./MermaidDiagram";

const DEMO_PROMPTS = [
  "Explain the overall architecture and core components",
  "Trace how requests or main execution flows through the codebase",
  "Which modules and functions are the most critical hubs?",
];

export default function AiChatTab({ repoId }) {
  const [messages, setMessages] = useState([]);
  const [question, setQuestion] = useState("");
  const [topK, setTopK] = useState(5);
  const [asking, setAsking] = useState(false);
  const [selectedCitationIdx, setSelectedCitationIdx] = useState(0);

  useEffect(() => {
    setMessages([]);
    setQuestion("");
    setSelectedCitationIdx(0);
  }, [repoId]);

  const latestAssistantMsg = [...messages]
    .reverse()
    .find((m) => m.role === "assistant" && !m.error);

  const submitQuestion = async (textToAsk) => {
    const cleaned = textToAsk.trim();
    if (!cleaned || asking || !repoId) return;

    setAsking(true);
    setQuestion("");
    setMessages((prev) => [...prev, { role: "user", content: cleaned }]);

    try {
      const res = await api.askRepository(repoId, cleaned, topK);
      setSelectedCitationIdx(0);
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          content: res.answer,
          citations: res.citations || [],
          structural_context: res.structural_context,
          mermaid_diagram: res.mermaid_diagram,
        },
      ]);
    } catch (err) {
      setMessages((prev) => [
        ...prev,
        {
          role: "assistant",
          error: true,
          content: err.message || "Failed to generate answer",
        },
      ]);
    } finally {
      setAsking(false);
    }
  };

  const handleSubmit = (e) => {
    e.preventDefault();
    submitQuestion(question);
  };

  return (
    <div className="grid grid-cols-1 xl:grid-cols-12 gap-6">
      {/* Left/Main: Conversational AI Q&A */}
      <div className="xl:col-span-7 rounded-xl border border-slate-800 bg-[#111827] flex flex-col h-[700px] overflow-hidden">
        <div className="px-5 py-3.5 border-b border-slate-800 bg-[#0d1526] flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Sparkles className="w-4 h-4 text-indigo-400" />
            <h2 className="text-sm font-semibold text-slate-100">
              Dependency-Aware AI Chat (Graph-Grounded RAG)
            </h2>
          </div>
          <div className="flex items-center gap-1.5 text-xs text-slate-400">
            <span>Top-K:</span>
            <select
              value={topK}
              onChange={(e) => setTopK(Number(e.target.value))}
              className="rounded-lg border border-slate-700 bg-[#0B1120] px-2 py-1 text-xs text-slate-200"
            >
              {[3, 5, 8, 10].map((k) => (
                <option key={k} value={k}>
                  {k}
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* One-Click Demo Prompt Chips */}
        <div className="px-4 py-2.5 border-b border-slate-800/80 bg-[#0B1120]/60 flex flex-wrap gap-1.5">
          {DEMO_PROMPTS.map((prompt) => (
            <button
              key={prompt}
              type="button"
              disabled={asking}
              onClick={() => submitQuestion(prompt)}
              className="text-[11px] px-2.5 py-1 rounded-full border border-slate-700/80 bg-slate-800/60 text-slate-300 hover:text-cyan-300 hover:border-cyan-500/40 transition disabled:opacity-40"
            >
              {prompt}
            </button>
          ))}
        </div>

        {/* Messages Feed */}
        <div className="flex-1 overflow-y-auto p-5 space-y-5">
          {messages.length === 0 && (
            <div className="h-full flex flex-col items-center justify-center text-center max-w-md mx-auto space-y-2">
              <Bot className="w-10 h-10 text-indigo-400/80" />
              <h3 className="text-sm font-semibold text-slate-200">
                Ask anything about this repository
              </h3>
              <p className="text-xs text-slate-400 leading-relaxed">
                Every answer retrieves semantically matching Python code from MongoDB Atlas Vector
                Search, expands callers/callees via NetworkX BFS, and grounds Gemini 2.5 Flash in
                exact line citations.
              </p>
            </div>
          )}

          {messages.map((msg, idx) => (
            <div
              key={idx}
              className={`flex gap-3 ${msg.role === "user" ? "justify-end" : "justify-start"}`}
            >
              {msg.role === "assistant" && (
                <div className="w-8 h-8 rounded-lg bg-indigo-500/20 border border-indigo-500/40 flex items-center justify-center shrink-0 mt-0.5">
                  <Bot className="w-4 h-4 text-indigo-300" />
                </div>
              )}

              <div
                className={`max-w-[88%] rounded-xl px-4 py-3 text-sm ${
                  msg.role === "user"
                    ? "bg-indigo-500 text-slate-950 font-medium"
                    : msg.error
                    ? "bg-rose-950/50 border border-rose-800/60 text-rose-200"
                    : "bg-[#0B1120] border border-slate-800 text-slate-200"
                }`}
              >
                {msg.role === "user" ? (
                  <span>{msg.content}</span>
                ) : (
                  <div className="markdown-body text-xs sm:text-sm">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>
                      {msg.content}
                    </ReactMarkdown>
                  </div>
                )}
              </div>

              {msg.role === "user" && (
                <div className="w-8 h-8 rounded-lg bg-slate-800 border border-slate-700 flex items-center justify-center shrink-0 mt-0.5">
                  <User className="w-4 h-4 text-slate-300" />
                </div>
              )}
            </div>
          ))}

          {asking && (
            <div className="flex items-center gap-3 text-xs text-slate-400">
              <Loader2 className="w-4 h-4 animate-spin text-indigo-400" />
              <span>Searching vector index, expanding NetworkX BFS context, and querying Gemini 2.5 Flash...</span>
            </div>
          )}
        </div>

        {/* Input Bar */}
        <form onSubmit={handleSubmit} className="p-3.5 border-t border-slate-800 bg-[#0d1526] flex gap-2">
          <input
            type="text"
            value={question}
            onChange={(e) => setQuestion(e.target.value)}
            disabled={asking}
            placeholder="Ask about architecture, functions, classes, or data flow..."
            className="flex-1 rounded-xl border border-slate-700 bg-[#0B1120] px-3.5 py-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />
          <button
            type="submit"
            disabled={asking || !question.trim()}
            className="inline-flex items-center gap-1.5 px-4 py-2.5 rounded-xl bg-indigo-500 hover:bg-indigo-400 disabled:opacity-40 text-slate-950 font-semibold text-sm transition"
          >
            <Send className="w-4 h-4" />
            <span>Ask</span>
          </button>
        </form>
      </div>

      {/* Right: Live Subgraph Diagram + Grounded Citations */}
      <div className="xl:col-span-5 space-y-5">
        <MermaidDiagram
          code={
            latestAssistantMsg?.mermaid_diagram ||
            'graph TD\n    wait["Ask a question to visualize its BFS execution subgraph"]'
          }
          title="Live Execution Subgraph (BFS Depth 1–2)"
          heightClass="min-h-[260px] max-h-[340px]"
        />

        <div className="rounded-xl border border-slate-800 bg-[#111827] overflow-hidden">
          <div className="px-4 py-3 border-b border-slate-800 bg-[#0d1526] flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-slate-300">
              Grounded Source Code Citations ({latestAssistantMsg?.citations?.length || 0})
            </span>
          </div>

          {!latestAssistantMsg?.citations?.length ? (
            <div className="p-4 text-xs text-slate-400">
              Retrieved vector chunks and line-level code citations will appear here after you ask a question.
            </div>
          ) : (
            <div className="p-3 space-y-3 max-h-[320px] overflow-y-auto">
              {latestAssistantMsg.citations.map((cit, idx) => {
                const isSelected = selectedCitationIdx === idx;
                return (
                  <div
                    key={cit.chunk_id}
                    onClick={() => setSelectedCitationIdx(idx)}
                    className={`rounded-xl border p-3 cursor-pointer transition ${
                      isSelected
                        ? "border-indigo-500/60 bg-[#0d1526]"
                        : "border-slate-800 bg-[#0B1120] hover:border-slate-700"
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5 min-w-0">
                        <FileCode className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                        <span className="text-xs font-mono text-cyan-300 truncate">
                          {cit.file_path}:{cit.start_line}-{cit.end_line}
                        </span>
                      </div>
                      <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-300 border border-emerald-500/30 shrink-0">
                        {(cit.similarity_score * 100).toFixed(1)}%
                      </span>
                    </div>
                    <div className="text-xs font-medium text-slate-200 mt-1">
                      [{cit.chunk_type}] {cit.qualified_name}
                    </div>
                    {isSelected && (
                      <pre className="mt-2.5 text-[11px] font-mono text-slate-200 bg-[#020617] border border-slate-800 rounded-lg p-2.5 overflow-x-auto max-h-48">
                        {cit.code}
                      </pre>
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
