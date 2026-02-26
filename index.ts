import type { OpenClawPluginApi } from "openclaw/plugin-sdk";
import { Embeddings, type EmbeddingModel } from "./src/embeddings.js";
import { KbDatabase } from "./src/lancedb-client.js";
import { createKbSearchTool } from "./src/kb-search.js";

type PluginConfig = {
  openaiApiKey?: string;
  dbPath?: string;
  embeddingModel?: EmbeddingModel;
  defaultLimit?: number;
};

const plugin = {
  id: "local-kb",
  name: "Local Knowledge Base",
  description:
    "Search local research papers, code, and experiment records via vector similarity search.",

  configSchema: {
    jsonSchema: {
      type: "object",
      additionalProperties: false,
      properties: {
        openaiApiKey: {
          type: "string",
          description: "OpenAI API key for embeddings (or use ${OPENAI_API_KEY})",
        },
        dbPath: {
          type: "string",
          description: "LanceDB path (default: ~/.openclaw/kb/lancedb)",
        },
        embeddingModel: {
          type: "string",
          enum: ["text-embedding-3-small", "text-embedding-3-large"],
          description: "Embedding model (default: text-embedding-3-small)",
        },
        defaultLimit: {
          type: "number",
          description: "Default number of results per search (default: 4)",
        },
      },
    },
  },

  register(api: OpenClawPluginApi) {
    const cfg = (api.pluginConfig ?? {}) as PluginConfig;

    const apiKey =
      cfg.openaiApiKey ??
      process.env.OPENAI_API_KEY ??
      "";

    if (!apiKey) {
      api.logger.warn(
        "[local-kb] No OpenAI API key found. " +
        "Set OPENAI_API_KEY env var or configure 'openaiApiKey' in plugin config."
      );
    }

    const model: EmbeddingModel = cfg.embeddingModel ?? "text-embedding-3-small";
    const dbPath = cfg.dbPath ?? "~/.openclaw/kb/lancedb";
    const defaultLimit = cfg.defaultLimit ?? 4;

    const embeddings = new Embeddings(apiKey, model);
    const db = new KbDatabase(dbPath);

    api.registerTool(
      createKbSearchTool({ db, embeddings, defaultLimit }),
      { name: "kb_search" }
    );

    api.logger.info(
      `[local-kb] Loaded. model=${model}, dbPath=${dbPath}, defaultLimit=${defaultLimit}`
    );
  },
};

export default plugin;
