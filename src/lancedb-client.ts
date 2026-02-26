import { homedir } from "node:os";
import { join } from "node:path";

export const TABLE_NAME = "kb_docs";

export type KbDoc = {
  id: string;
  text: string;
  vector: number[];
  source: string;      // relative file path, e.g. "SIR-SID/PROGRESS.md"
  project: string;     // e.g. "SIR-SID", "WettingDynamic"
  domain: string;      // "research" | "projects" | "personal"
  type: string;        // "paper" | "code" | "note" | "blog" | "experiment"
  chunk_id: string;    // descriptive id, e.g. "func:compute_gamma"
  created_at: number;  // unix timestamp ms
};

export type KbSearchResult = {
  doc: KbDoc;
  score: number;
};

let lanceImport: Promise<typeof import("@lancedb/lancedb")> | null = null;

function getLanceDB() {
  if (!lanceImport) {
    lanceImport = import("@lancedb/lancedb");
  }
  return lanceImport;
}

export function resolvePath(p: string): string {
  if (p.startsWith("~")) {
    return join(homedir(), p.slice(1));
  }
  return p;
}

export class KbDatabase {
  private dbPath: string;
  private db: import("@lancedb/lancedb").Connection | null = null;
  private table: import("@lancedb/lancedb").Table | null = null;

  constructor(dbPath: string = "~/.openclaw/kb/lancedb") {
    this.dbPath = resolvePath(dbPath);
  }

  private async connect(): Promise<import("@lancedb/lancedb").Connection> {
    if (this.db) return this.db;
    const lancedb = await getLanceDB();
    this.db = await lancedb.connect(this.dbPath);
    return this.db;
  }

  async getTable(): Promise<import("@lancedb/lancedb").Table> {
    if (this.table) return this.table;
    const db = await this.connect();
    const tableNames = await db.tableNames();
    if (!tableNames.includes(TABLE_NAME)) {
      throw new Error(
        `Knowledge base table '${TABLE_NAME}' not found at ${this.dbPath}. ` +
        `Run the ingestion script first: python ingest/kb_ingest.py --help`
      );
    }
    this.table = await db.openTable(TABLE_NAME);
    return this.table;
  }

  async search(
    vector: number[],
    limit: number = 4,
    domain?: string,
  ): Promise<KbSearchResult[]> {
    const table = await this.getTable();
    let query = table.vectorSearch(vector).limit(limit).distanceType("cosine");

    if (domain) {
      query = query.where(`domain = '${domain}'`);
    }

    const rows = await query.toArray();
    return rows.map((row) => ({
      doc: {
        id: row.id as string,
        text: row.text as string,
        vector: [],  // skip returning vector to save tokens
        source: row.source as string,
        project: row.project as string,
        domain: row.domain as string,
        type: row.type as string,
        chunk_id: row.chunk_id as string,
        created_at: row.created_at as number,
      },
      score: 1 - (row._distance as number), // cosine similarity
    }));
  }

  async countDocs(domain?: string): Promise<number> {
    const table = await this.getTable();
    const filter = domain ? `domain = '${domain}'` : undefined;
    return filter
      ? (await table.query().where(filter).toArray()).length
      : (await table.countRows());
  }
}
