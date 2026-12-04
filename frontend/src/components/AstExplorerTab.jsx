import React, { useEffect, useMemo, useState } from "react";
import { Boxes, FileCode2, Search, Workflow } from "lucide-react";

function formatSignature(params) {
  if (!params) return "()";
  const parts = [];
  for (const p of params.positional_only || []) {
    parts.push(`${p.name}${p.annotation ? `: ${p.annotation}` : ""}${p.default ? ` = ${p.default}` : ""}`);
  }
  if ((params.positional_only || []).length > 0) parts.push("/");
  for (const p of params.positional || []) {
    parts.push(`${p.name}${p.annotation ? `: ${p.annotation}` : ""}${p.default ? ` = ${p.default}` : ""}`);
  }
  if (params.var_positional) {
    parts.push(`*${params.var_positional.name}`);
  }
  for (const p of params.keyword_only || []) {
    parts.push(`${p.name}${p.annotation ? `: ${p.annotation}` : ""}${p.default ? ` = ${p.default}` : ""}`);
  }
  if (params.var_keyword) {
    parts.push(`**${params.var_keyword.name}`);
  }
  return `(${parts.join(", ")})`;
}

export default function AstExplorerTab({ analysis }) {
  const [query, setQuery] = useState("");
  const [filterKind, setFilterKind] = useState("all");
  const [selectedPath, setSelectedPath] = useState("");

  const modules = analysis?.modules || [];

  const filteredModules = useMemo(() => {
    const q = query.trim().toLowerCase();
    return modules.filter((mod) => {
      if (filterKind === "classes" && mod.classes.length === 0) return false;
      if (filterKind === "functions" && mod.functions.length === 0) return false;
      if (!q) return true;
      if (mod.file_path.toLowerCase().includes(q) || mod.module_name.toLowerCase().includes(q)) {
        return true;
      }
      if (mod.classes.some((c) => c.name.toLowerCase().includes(q))) return true;
      if (mod.functions.some((f) => f.name.toLowerCase().includes(q))) return true;
      return false;
    });
  }, [modules, query, filterKind]);

  useEffect(() => {
    if (filteredModules.length > 0 && !filteredModules.some((m) => m.file_path === selectedPath)) {
      setSelectedPath(filteredModules[0].file_path);
    }
  }, [filteredModules, selectedPath]);

  const activeModule = modules.find((m) => m.file_path === selectedPath);

  if (!analysis) {
    return (
      <div className="rounded-xl border border-slate-800 bg-[#111827] p-6 text-sm text-slate-400">
        No AST analysis available yet for this repository.
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Search + Filter */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          {[
            { id: "all", label: `All Modules (${modules.length})` },
            { id: "classes", label: "With Classes" },
            { id: "functions", label: "With Functions" },
          ].map((pill) => (
            <button
              key={pill.id}
              type="button"
              onClick={() => setFilterKind(pill.id)}
              className={`px-3 py-1.5 rounded-xl text-xs font-medium border transition ${
                filterKind === pill.id
                  ? "bg-indigo-500/20 text-indigo-300 border-indigo-500/50"
                  : "bg-[#111827] text-slate-400 border-slate-800 hover:text-slate-200"
              }`}
            >
              {pill.label}
            </button>
          ))}
        </div>

        <div className="relative w-full sm:w-80">
          <Search className="w-4 h-4 text-slate-500 absolute left-3 top-2.5" />
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search module, class, or function..."
            className="w-full rounded-xl border border-slate-800 bg-[#111827] pl-9 pr-3 py-2 text-xs text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
          />
        </div>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
        {/* Left: Module List */}
        <div className="lg:col-span-4 rounded-xl border border-slate-800 bg-[#111827] overflow-hidden max-h-[640px] flex flex-col">
          <div className="px-4 py-3 border-b border-slate-800 bg-[#0d1526] text-xs font-semibold uppercase tracking-wider text-slate-300">
            Python Modules ({filteredModules.length})
          </div>
          <div className="overflow-y-auto divide-y divide-slate-800/70">
            {filteredModules.map((mod) => {
              const active = mod.file_path === selectedPath;
              return (
                <button
                  key={mod.file_path}
                  type="button"
                  onClick={() => setSelectedPath(mod.file_path)}
                  className={`w-full text-left px-4 py-3 transition ${
                    active ? "bg-indigo-500/15 border-l-2 border-indigo-400" : "hover:bg-slate-800/40"
                  }`}
                >
                  <div className="flex items-center gap-2">
                    <FileCode2 className="w-3.5 h-3.5 text-cyan-400 shrink-0" />
                    <span className="text-xs font-mono text-slate-100 truncate">
                      {mod.file_path}
                    </span>
                  </div>
                  <div className="flex items-center gap-3 mt-1 text-[11px] text-slate-400">
                    <span>{mod.total_classes} cls</span>
                    <span>{mod.total_functions} fn</span>
                    <span>{mod.total_methods} mth</span>
                    <span>{mod.total_lines} lines</span>
                  </div>
                </button>
              );
            })}
          </div>
        </div>

        {/* Right: AST Details */}
        <div className="lg:col-span-8 rounded-xl border border-slate-800 bg-[#111827] overflow-hidden max-h-[640px] flex flex-col">
          {!activeModule ? (
            <div className="p-6 text-xs text-slate-400">Select a module to inspect AST details.</div>
          ) : (
            <div className="p-5 overflow-y-auto space-y-5">
              <div className="border-b border-slate-800 pb-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h3 className="text-base font-semibold font-mono text-cyan-300">
                    {activeModule.file_path}
                  </h3>
                  <span className="text-xs font-mono px-2.5 py-0.5 rounded bg-slate-800 text-slate-300">
                    module: {activeModule.module_name}
                  </span>
                </div>
                {activeModule.docstring && (
                  <p className="text-xs text-slate-300 mt-2 bg-[#0B1120] border border-slate-800 rounded-lg p-3">
                    {activeModule.docstring}
                  </p>
                )}
              </div>

              {/* Imports */}
              {activeModule.imports.length > 0 && (
                <div>
                  <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">
                    Imports ({activeModule.imports.length})
                  </h4>
                  <div className="flex flex-wrap gap-1.5">
                    {activeModule.imports.map((imp, idx) => {
                      const names = imp.names.map((n) => (n.alias ? `${n.name} as ${n.alias}` : n.name)).join(", ");
                      const label =
                        imp.type === "import"
                          ? `import ${names}`
                          : `from ${".".repeat(imp.level)}${imp.module || ""} import ${names}`;
                      return (
                        <span
                          key={idx}
                          className="text-[11px] font-mono px-2 py-1 rounded bg-[#0B1120] border border-slate-800 text-slate-300"
                        >
                          {label}
                        </span>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Classes */}
              {activeModule.classes.length > 0 && (
                <div className="space-y-3">
                  <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 flex items-center gap-1.5">
                    <Boxes className="w-3.5 h-3.5 text-indigo-400" />
                    <span>Classes ({activeModule.classes.length})</span>
                  </h4>
                  {activeModule.classes.map((cls) => (
                    <div
                      key={cls.qualified_name}
                      className="rounded-xl border border-slate-800 bg-[#0B1120] p-4 space-y-2.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="font-mono text-sm font-semibold text-indigo-300">
                          class {cls.name}
                          {cls.base_classes.length > 0 && (
                            <span className="text-slate-400">
                              ({cls.base_classes.join(", ")})
                            </span>
                          )}
                        </div>
                        <span className="text-[11px] font-mono text-slate-500">
                          L{cls.start_line}-{cls.end_line}
                        </span>
                      </div>

                      {cls.decorators.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {cls.decorators.map((d, i) => (
                            <span
                              key={i}
                              className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-300 border border-violet-500/30"
                            >
                              @{d}
                            </span>
                          ))}
                        </div>
                      )}

                      {cls.docstring && (
                        <p className="text-xs text-slate-400">{cls.docstring}</p>
                      )}

                      {cls.methods.length > 0 && (
                        <div className="space-y-1.5 pt-1">
                          {cls.methods.map((m) => (
                            <div
                              key={m.qualified_name}
                              className="rounded-lg border border-slate-800/80 bg-[#111827] px-3 py-2 text-xs font-mono"
                            >
                              <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="text-cyan-200 break-all">
                                  {m.is_async ? "async def " : "def "}
                                  {m.name}
                                  {formatSignature(m.parameters)}
                                  {m.return_annotation ? ` -> ${m.return_annotation}` : ""}
                                </span>
                                <div className="flex items-center gap-1.5 shrink-0">
                                  <span className="text-[10px] px-1.5 py-0.5 rounded bg-slate-800 text-slate-300">
                                    {m.method_type}
                                  </span>
                                  <span className="text-[10px] text-slate-500">
                                    L{m.start_line}-{m.end_line}
                                  </span>
                                </div>
                              </div>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}

              {/* Functions */}
              {activeModule.functions.length > 0 && (
                <div className="space-y-2.5">
                  <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 flex items-center gap-1.5">
                    <Workflow className="w-3.5 h-3.5 text-cyan-400" />
                    <span>Functions ({activeModule.functions.length})</span>
                  </h4>
                  {activeModule.functions.map((fn) => (
                    <div
                      key={fn.qualified_name}
                      className="rounded-xl border border-slate-800 bg-[#0B1120] p-3.5 space-y-1.5"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 font-mono text-xs">
                        <span className="text-cyan-300 break-all">
                          {fn.function_type === "async" ? "async def " : "def "}
                          {fn.name}
                          {formatSignature(fn.parameters)}
                          {fn.return_annotation ? ` -> ${fn.return_annotation}` : ""}
                        </span>
                        <span className="text-[11px] text-slate-500 shrink-0">
                          L{fn.start_line}-{fn.end_line}
                        </span>
                      </div>
                      {fn.decorators.length > 0 && (
                        <div className="flex flex-wrap gap-1">
                          {fn.decorators.map((d, i) => (
                            <span
                              key={i}
                              className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-300 border border-violet-500/30"
                            >
                              @{d}
                            </span>
                          ))}
                        </div>
                      )}
                      {fn.docstring && (
                        <p className="text-xs text-slate-400">{fn.docstring}</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
