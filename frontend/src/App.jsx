import React, { useCallback, useEffect, useState } from "react";
import {
  Bot,
  Code2,
  GitBranch,
  LayoutDashboard,
  Loader2,
  Network,
  Plus,
  Search,
} from "lucide-react";
import { api } from "./api/client";
import HeaderBar from "./components/HeaderBar";
import IngestModal from "./components/IngestModal";
import OverviewTab from "./components/OverviewTab";
import GraphExplorerTab from "./components/GraphExplorerTab";
import AiChatTab from "./components/AiChatTab";
import AstExplorerTab from "./components/AstExplorerTab";
import SemanticSearchTab from "./components/SemanticSearchTab";

const TABS = [
  { id: "overview", label: "Architecture & Onboarding", icon: LayoutDashboard },
  { id: "graph", label: "Dependency & Call Graph", icon: Network },
  { id: "chat", label: "Dependency-Aware AI Chat", icon: Bot },
  { id: "ast", label: "AST Code Structure", icon: Code2 },
  { id: "search", label: "Semantic Vector Search", icon: Search },
];

export default function App() {
  const [repositories, setRepositories] = useState([]);
  const [selectedRepoId, setSelectedRepoId] = useState("");
  const [loadingRepos, setLoadingRepos] = useState(false);
  const [activeTab, setActiveTab] = useState("overview");
  const [ingestOpen, setIngestOpen] = useState(false);

  // Loaded artifacts for selected repository
  const [loadingRepoData, setLoadingRepoData] = useState(false);
  const [inventory, setInventory] = useState(null);
  const [analysis, setAnalysis] = useState(null);
  const [graphData, setGraphData] = useState(null);
  const [graphStats, setGraphStats] = useState(null);
  const [cycles, setCycles] = useState(null);

  const fetchRepositories = useCallback(async (preferRepoId = null) => {
    setLoadingRepos(true);
    try {
      const res = await api.listRepositories();
      const list = res.repositories || [];
      setRepositories(list);
      if (preferRepoId && list.some((r) => r.repository_id === preferRepoId)) {
        setSelectedRepoId(preferRepoId);
      } else if (list.length > 0) {
        setSelectedRepoId((curr) =>
          curr && list.some((r) => r.repository_id === curr)
            ? curr
            : list[0].repository_id
        );
      }
    } catch {
      // Backend might be starting up
    } finally {
      setLoadingRepos(false);
    }
  }, []);

  useEffect(() => {
    fetchRepositories();
  }, [fetchRepositories]);

  useEffect(() => {
    if (!selectedRepoId) {
      setInventory(null);
      setAnalysis(null);
      setGraphData(null);
      setGraphStats(null);
      setCycles(null);
      return;
    }

    let cancelled = false;
    async function loadAllArtifacts() {
      setLoadingRepoData(true);
      const [invRes, astRes, graphRes, statsRes, cyclesRes] = await Promise.allSettled([
        api.getRepository(selectedRepoId),
        api.getAnalysis(selectedRepoId),
        api.getGraph(selectedRepoId),
        api.getGraphStatistics(selectedRepoId),
        api.getGraphCycles(selectedRepoId),
      ]);

      if (cancelled) return;
      setInventory(invRes.status === "fulfilled" ? invRes.value : null);
      setAnalysis(astRes.status === "fulfilled" ? astRes.value : null);
      setGraphData(graphRes.status === "fulfilled" ? graphRes.value : null);
      setGraphStats(statsRes.status === "fulfilled" ? statsRes.value : null);
      setCycles(cyclesRes.status === "fulfilled" ? cyclesRes.value : null);
      setLoadingRepoData(false);
    }

    loadAllArtifacts();
    return () => {
      cancelled = true;
    };
  }, [selectedRepoId]);

  const handlePipelineCompleted = async (newRepoId) => {
    await fetchRepositories(newRepoId);
    setSelectedRepoId(newRepoId);
  };

  return (
    <div className="min-h-screen bg-[#0B1120] text-slate-100 flex flex-col">
      <HeaderBar
        repositories={repositories}
        selectedRepoId={selectedRepoId}
        onSelectRepo={setSelectedRepoId}
        onOpenIngest={() => setIngestOpen(true)}
        onRefreshRepos={() => fetchRepositories()}
        loadingRepos={loadingRepos}
      />

      {/* Tab Navigation Bar */}
      <div className="border-b border-slate-800 bg-[#0d1526]/70">
        <div className="max-w-[1440px] mx-auto px-4 sm:px-6 flex items-center gap-1 overflow-x-auto">
          {TABS.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                type="button"
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-2 px-4 py-3 text-xs sm:text-sm font-medium border-b-2 whitespace-nowrap transition ${
                  active
                    ? "border-indigo-400 text-indigo-300 bg-indigo-500/5"
                    : "border-transparent text-slate-400 hover:text-slate-200 hover:bg-slate-800/30"
                }`}
              >
                <Icon className="w-4 h-4" />
                <span>{tab.label}</span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Main Content */}
      <main className="flex-1 max-w-[1440px] w-full mx-auto px-4 sm:px-6 py-6">
        {!selectedRepoId ? (
          <div className="rounded-2xl border border-slate-800 bg-[#111827] p-12 text-center max-w-xl mx-auto mt-10 space-y-4">
            <div className="w-12 h-12 rounded-2xl bg-indigo-500/15 border border-indigo-500/30 flex items-center justify-center mx-auto">
              <GitBranch className="w-6 h-6 text-indigo-400" />
            </div>
            <h2 className="text-lg font-semibold text-slate-100">
              No Repository Selected
            </h2>
            <p className="text-sm text-slate-400">
              Ingest any public Python GitHub repository to run AST parsing, NetworkX dependency
              graph construction, MongoDB Atlas vector indexing, and dependency-aware AI onboarding.
            </p>
            <button
              type="button"
              onClick={() => setIngestOpen(true)}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-indigo-500 hover:bg-indigo-400 text-slate-950 font-semibold text-sm transition"
            >
              <Plus className="w-4 h-4" />
              <span>Ingest GitHub Repository</span>
            </button>
          </div>
        ) : loadingRepoData ? (
          <div className="flex items-center justify-center gap-3 py-24 text-slate-400 text-sm">
            <Loader2 className="w-5 h-5 animate-spin text-indigo-400" />
            <span>Loading repository inventory, AST report, and NetworkX graphs...</span>
          </div>
        ) : (
          <>
            {activeTab === "overview" && (
              <OverviewTab
                repoId={selectedRepoId}
                inventory={inventory}
                analysis={analysis}
                graphStats={graphStats}
                cycles={cycles}
              />
            )}
            {activeTab === "graph" && (
              <GraphExplorerTab
                repoId={selectedRepoId}
                graphData={graphData}
                cycles={cycles}
              />
            )}
            {activeTab === "chat" && <AiChatTab repoId={selectedRepoId} />}
            {activeTab === "ast" && <AstExplorerTab analysis={analysis} />}
            {activeTab === "search" && <SemanticSearchTab repoId={selectedRepoId} />}
          </>
        )}
      </main>

      <IngestModal
        isOpen={ingestOpen}
        onClose={() => setIngestOpen(false)}
        onCompleted={handlePipelineCompleted}
      />
    </div>
  );
}
