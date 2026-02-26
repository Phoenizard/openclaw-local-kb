import { Type } from "@sinclair/typebox";
import type { KbDatabase } from "./lancedb-client.js";
import type { Embeddings } from "./embeddings.js";

export type KbSearchConfig = {
  db: KbDatabase;
  embeddings: Embeddings;
  defaultLimit: number;
};

function formatResults(results: Awaited<ReturnType<KbDatabase["search"]>>): string {
  if (results.length === 0) {
    return "No relevant documents found in the knowledge base.";
  }

  const sections = results.map((r, i) => {
    const score = (r.score * 100).toFixed(1);
    const header = `[${i + 1}] ${r.doc.project} / ${r.doc.source} (${r.doc.type}, relevance: ${score}%)`;
    return `${header}\n${r.doc.text}`;
  });

  return sections.join("\n\n---\n\n");
}

export function createKbSearchTool(config: KbSearchConfig) {
  const { db, embeddings, defaultLimit } = config;

  return {
    name: "kb_search",
    label: "Knowledge Base Search",
    description: [
      "Search your LOCAL knowledge base containing:",
      "• Research: SIR-SID experiments (HGB, ASGE, FAL, goodness loss, block configs, all 18 exp records),",
      "  WettingDynamic code & prewetting simulation notes,",
      "  SAV/IEQ/EQ numerical methods papers (RelaxSAV, E-SAV, Energy Quadratization),",
      "  Efficient-SAV DL gradient flow implementation, MainPowerGrid reports.",
      "• Projects: MathorCup 2024 (ARIMA/LSTM), Kaggle, TimeSeries, RND (risk-neutral density).",
      "• Personal: Blog posts, study notes.",
      "",
      "WHEN TO CALL: past experiment parameters, paper method details, code function logic,",
      "  'what did I do before', cross-project connections, personal notes lookup.",
      "DO NOT CALL: general knowledge questions that don't require your specific documents.",
    ].join("\n"),

    parameters: Type.Object({
      query: Type.String({
        description: "Natural language search query. Be specific for better results.",
      }),
      domain: Type.Optional(
        Type.Union(
          [
            Type.Literal("research"),
            Type.Literal("projects"),
            Type.Literal("personal"),
          ],
          {
            description:
              "Narrow search to a domain. " +
              "'research' = papers & experiment logs, " +
              "'projects' = competition/kaggle code, " +
              "'personal' = blog & study notes. " +
              "Omit to search all domains.",
          }
        )
      ),
      limit: Type.Optional(
        Type.Number({
          description: `Max results to return (default: ${defaultLimit}).`,
        })
      ),
    }),

    async execute(
      _toolCallId: string,
      params: { query: string; domain?: string; limit?: number }
    ): Promise<{ content: Array<{ type: string; text: string }> }> {
      const { query, domain, limit = defaultLimit } = params;

      if (!query?.trim()) {
        return {
          content: [{ type: "text", text: "Error: query is required." }],
        };
      }

      try {
        // Check if KB exists
        let count: number;
        try {
          count = await db.countDocs(domain);
        } catch (err: unknown) {
          const msg = err instanceof Error ? err.message : String(err);
          return {
            content: [
              {
                type: "text",
                text:
                  `Knowledge base not ready: ${msg}\n\n` +
                  `To build it, run:\n` +
                  `  cd ~/Workplace/BotSpace/openclaw-local-kb\n` +
                  `  python ingest/kb_ingest.py --source ~/Workplace/SIR-SID --domain research`,
              },
            ],
          };
        }

        if (count === 0) {
          return {
            content: [
              {
                type: "text",
                text: `Knowledge base is empty${domain ? ` for domain '${domain}'` : ""}. Run the ingestion script to add documents.`,
              },
            ],
          };
        }

        const vector = await embeddings.embed(query);
        const results = await db.search(vector, Math.min(limit, 10), domain);
        const formatted = formatResults(results);

        return {
          content: [
            {
              type: "text",
              text:
                `KB Search: "${query}"${domain ? ` [domain: ${domain}]` : ""}\n` +
                `Found ${results.length} of ${count} indexed chunks.\n\n` +
                formatted,
            },
          ],
        };
      } catch (err: unknown) {
        const msg = err instanceof Error ? err.message : String(err);
        return {
          content: [{ type: "text", text: `KB search error: ${msg}` }],
        };
      }
    },
  };
}
