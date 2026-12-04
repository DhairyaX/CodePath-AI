const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || "http://localhost:8000"
).replace(/\/+$/, "");

async function request(path, options = {}) {
  const url = `${API_BASE_URL}${path}`;
  const response = await fetch(url, {
    headers: {
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
    ...options,
  });

  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }

  if (!response.ok) {
    const message =
      payload?.error?.message ||
      payload?.detail ||
      `Request failed with HTTP ${response.status}`;
    const err = new Error(message);
    err.status = response.status;
    err.code = payload?.error?.code || "request_failed";
    throw err;
  }

  return payload;
}

export const api = {
  baseUrl: API_BASE_URL,

  health: () => request("/api/health"),

  listRepositories: () => request("/api/repositories"),

  ingestRepository: (repositoryUrl) =>
    request("/api/repository/analyze", {
      method: "POST",
      body: JSON.stringify({ repository_url: repositoryUrl }),
    }),

  getRepository: (repoId) => request(`/api/repository/${encodeURIComponent(repoId)}`),

  analyzeCode: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/analyze-code`, {
      method: "POST",
    }),

  getAnalysis: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/analysis`),

  analyzeGraph: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/analyze-graph`, {
      method: "POST",
    }),

  getGraph: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/graph`),

  getGraphStatistics: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/graph/statistics`),

  getGraphCycles: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/graph/cycles`),

  getGraphNode: (repoId, nodeId) =>
    request(
      `/api/repository/${encodeURIComponent(repoId)}/graph/node/${encodeURIComponent(nodeId)}`
    ),

  indexCode: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/index-code`, {
      method: "POST",
    }),

  getIndexStatus: (repoId) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/index-status`),

  searchCode: (repoId, query, topK = 5) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/search`, {
      method: "POST",
      body: JSON.stringify({ query, top_k: topK }),
    }),

  askRepository: (repoId, question, topK = 5) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/ask`, {
      method: "POST",
      body: JSON.stringify({ question, top_k: topK }),
    }),

  explainPath: (repoId, source, target) =>
    request(`/api/repository/${encodeURIComponent(repoId)}/explain-path`, {
      method: "POST",
      body: JSON.stringify({ source, target }),
    }),

  getOnboarding: (repoId, refresh = false) =>
    request(
      `/api/repository/${encodeURIComponent(repoId)}/onboarding${
        refresh ? "?refresh=true" : ""
      }`
    ),
};
