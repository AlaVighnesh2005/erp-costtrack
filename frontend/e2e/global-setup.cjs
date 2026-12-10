const { request } = require("@playwright/test");

module.exports = async (config) => {
  const client = await request.newContext({ baseURL: config.projects[0].use.baseURL });
  try {
    const deadline = Date.now() + 240000;
    while (Date.now() < deadline) {
      try {
        const response = await client.get("/api/clerk/config", { timeout: 2000 });
        if (response.ok()) return;
      } catch {}
      await new Promise(resolve => setTimeout(resolve, 1000));
    }
    throw new Error("Disposable QA server is not ready on port 8101. Start scripts/qa_browser_server.py first.");
  } finally { await client.dispose(); }
};
