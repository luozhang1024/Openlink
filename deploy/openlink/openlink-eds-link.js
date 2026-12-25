// Only allowlisted provider fields cross into EDS. No usage scripts or config code.
function buildEdsImport(provider) {
  const query = new URLSearchParams({
    resource: "provider",
    app: provider.app,
    name: provider.name,
    endpoint: provider.endpoint,
    apiKey: provider.apiKey,
  });
  if (provider.model) query.set("model", provider.model);
  if (provider.app === "codex") {
    query.set("transport", provider.transport === "websocket" ? "websocket" : "http");
  }
  const result = `eds://v1/import?${query.toString()}`;
  if (result.length > 16000) throw new Error("EDS import link is too long");
  return result;
}
